"""The data of the Constellation View: the gateway routes that answer a constellation's places
over a span of simulation time, every one of them from the engine's own mathematics (ADR-0015,
"in the twin"; Q21).

A view that placed a satellite anywhere but where :mod:`wsim.engine_ref.orbits` places it would
disagree with a run made from it, so the route is held to the engine's answer place by place.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_gateway_and_cli.support import lenient_plugins, make_access_token, make_user

from presets_examples.constellations import (
    BUILTIN_CONSTELLATION_IDS,
    build_builtin_constellations,
    build_leo_1200_constellation,
    build_starlink_gen1_constellation,
)
from wsim.contracts.constellation import PARK_LATITUDE_DEG, PARK_LONGITUDE_DEG
from wsim.engine_ref.orbits import (
    EARTH_RADIUS_M,
    earth_rotation_angle_rad,
    ground_position_m,
    satellite_state,
)
from wsim.gateway import GatewayService, create_gateway_app
from wsim.gateway.constellation_view import (
    MAX_POSITIONS,
    ConstellationViewCache,
    constellation_view,
    constellation_view_cache_clear,
    constellation_view_cache_info,
)
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

LIST = "/api/v1/constellations"
LEO_1200_REF = "leo-1200@1.0.0"
VIEW = f"/api/v1/constellations/{LEO_1200_REF}/view"

#: A position is answered to the metre, which is finer than any view of the Earth can show.
TO_THE_METRE = 0.5


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteArtifactStore]:
    """An authoritative store with one ordinary user and nothing else."""
    with SqliteArtifactStore(tmp_path / "store") as opened:
        yield opened


@pytest.fixture
def client(store: SqliteArtifactStore) -> Iterator[TestClient]:
    """A client of the gateway over ``store``, presenting an ordinary signed-in user's token."""
    user = make_user(store)
    service = GatewayService(store, executor=RunExecutor(plugins=lenient_plugins()))
    app: FastAPI = create_gateway_app(service=service)
    with TestClient(
        app, headers={"Authorization": f"Bearer {make_access_token(store, user)}"}
    ) as opened:
        yield opened
    service.close()


def ref_of(constellation_id: str) -> str:
    """How a run — and these routes — name one of the shipped constellations."""
    shipped = {preset.constellation_id: preset.ref for preset in build_builtin_constellations()}
    return shipped[constellation_id]


def test_the_list_names_the_constellations_the_platform_ships_as_a_run_names_each(
    client: TestClient,
) -> None:
    answer = client.get(LIST)

    assert answer.status_code == 200, answer.text
    listed = answer.json()["constellations"]
    assert [entry["ref"] for entry in listed] == [ref_of(id_) for id_ in BUILTIN_CONSTELLATION_IDS]
    leo = next(entry for entry in listed if entry["ref"] == LEO_1200_REF)
    assert leo["name"] == build_leo_1200_constellation().name
    assert leo["satellite_count"] == 72
    assert [shell["shell_id"] for shell in leo["shells"]] == ["shell-1"]
    assert leo["shells"][0]["altitude_km"] == 1200.0
    # The period is the engine's, for a view to choose a span of time by: Kepler's third law for
    # a circle of the Earth's radius plus 1,200 km, about 109 minutes.
    radius = EARTH_RADIUS_M + 1_200_000.0
    period = 2 * math.pi * math.sqrt(radius**3 / 398_600_441_800_000.0)
    assert leo["shells"][0]["orbit_period_s"] == pytest.approx(period, rel=1e-6)
    assert leo["shells"][0]["orbit_period_s"] == pytest.approx(6556.0, abs=1.0)
    assert leo["feeder_stations"][0]["station_id"] == "feeder-park"


def test_a_request_that_names_no_user_is_refused_before_anything_else_is_looked_at(
    store: SqliteArtifactStore,
) -> None:
    service = GatewayService(store, executor=RunExecutor(plugins=lenient_plugins()))
    with TestClient(create_gateway_app(service=service)) as anonymous:
        for path in (LIST, VIEW):
            refused = anonymous.get(path)

            assert refused.status_code == 401, refused.text
            assert refused.json()["error_code"] == "UNAUTHENTICATED"
    service.close()


def test_the_view_answers_every_satellite_at_every_instant_where_the_engine_places_it(
    client: TestClient,
) -> None:
    answer = client.get(VIEW, params={"from_s": 0, "to_s": 60, "step_s": 20})

    assert answer.status_code == 200, answer.text
    view = answer.json()
    assert view["constellation_ref"] == LEO_1200_REF
    assert view["times_s"] == [0.0, 20.0, 40.0, 60.0]
    assert view["earth_radius_m"] == EARTH_RADIUS_M
    shell = build_leo_1200_constellation().shells[0]
    assert len(view["satellites"]) == shell.satellite_count
    ids = [satellite["satellite_id"] for satellite in view["satellites"]]
    assert len(set(ids)) == len(ids)
    for satellite in view["satellites"]:
        assert len(satellite["positions_m"]) == len(view["times_s"])
        assert satellite["shell_id"] == shell.shell_id
        for instant, position in zip(view["times_s"], satellite["positions_m"], strict=True):
            placed = satellite_state(
                shell, satellite["plane_index"], satellite["satellite_index"], instant
            ).position_m
            for answered, engine in zip(position, placed, strict=True):
                assert abs(answered - engine) < TO_THE_METRE


def test_the_view_draws_every_orbital_plane_of_every_shell_as_a_line(client: TestClient) -> None:
    answer = client.get(f"/api/v1/constellations/{ref_of('starlink-gen1')}/view")

    assert answer.status_code == 200, answer.text
    view = answer.json()
    lines_by_shell: dict[str, list[dict[str, Any]]] = {}
    for line in view["orbits"]:
        lines_by_shell.setdefault(str(line["shell_id"]), []).append(line)
    starlink = build_starlink_gen1_constellation()
    for shell in starlink.shells:
        lines = lines_by_shell[shell.shell_id]
        assert [line["plane_index"] for line in lines] == list(range(shell.plane_count))
        radius = EARTH_RADIUS_M + shell.altitude_km * 1000.0
        for line in lines:
            points = line["points_m"]
            assert len(points) >= 90
            for point in points:
                assert math.hypot(math.hypot(point[0], point[1]), point[2]) == pytest.approx(
                    radius, abs=1.0
                )
                # A line of a shell inclined at ``i`` rises no further from the equatorial plane
                # than a point of its orbit can.
                assert abs(point[2]) <= radius * math.sin(math.radians(shell.inclination_deg)) + 1.0


def test_the_view_places_the_park_and_the_feeder_stations_on_the_ground(client: TestClient) -> None:
    view = client.get(VIEW).json()

    park = view["park"]
    assert park["latitude_deg"] == PARK_LATITUDE_DEG
    assert park["longitude_deg"] == PARK_LONGITUDE_DEG
    assert park["assumed"] is True
    for answered, engine in zip(
        park["position_m"], ground_position_m(PARK_LATITUDE_DEG, PARK_LONGITUDE_DEG), strict=True
    ):
        assert abs(answered - engine) < TO_THE_METRE
    stations = view["feeder_stations"]
    assert [station["place_id"] for station in stations] == ["feeder-park"]
    assert stations[0]["name"] == build_leo_1200_constellation().feeder_stations[0].name
    station = stations[0]["position_m"]
    assert math.hypot(math.hypot(station[0], station[1]), station[2]) == pytest.approx(
        EARTH_RADIUS_M, abs=TO_THE_METRE
    )


def test_the_view_tells_how_far_the_earth_has_turned_at_each_instant(client: TestClient) -> None:
    view = client.get(VIEW, params={"from_s": 30, "to_s": 90, "step_s": 30}).json()

    assert view["times_s"] == [30.0, 60.0, 90.0]
    for instant, turned in zip(view["times_s"], view["earth_rotation_rad"], strict=True):
        assert turned == earth_rotation_angle_rad(instant)


def test_the_view_names_the_beams_of_each_shell_and_says_that_their_width_is_assumed(
    client: TestClient,
) -> None:
    view = client.get(VIEW).json()

    assert [pattern["shell_id"] for pattern in view["beams"]] == ["shell-1"]
    pattern = view["beams"][0]
    # Nineteen beams to a satellite, as in the evaluation of TR 38.821 the owner chose.
    assert pattern["beam_count"] == 19
    assert len(pattern["axes"]) == 19
    for axis in pattern["axes"]:
        assert math.hypot(math.hypot(axis[0], axis[1]), axis[2]) == pytest.approx(1.0)
    # The first beam looks straight down; its axes are given towards the ground, along the
    # satellite's motion and across it.
    assert pattern["axes"][0] == pytest.approx([1.0, 0.0, 0.0])
    assert pattern["half_angle_deg"] > 0.0
    assert pattern["basis"] == "assumed_from_altitude"
    assert pattern["min_elevation_deg"] == 10.0

    # The higher the shell, the narrower a beam is seen from the satellite: the reach a shell's
    # altitude gives.
    starlink = client.get(f"/api/v1/constellations/{ref_of('starlink-gen1')}/view").json()
    lowest = starlink["beams"][0]
    assert lowest["shell_id"] == "shell-550-53"
    assert lowest["half_angle_deg"] > pattern["half_angle_deg"]


def test_the_beams_of_a_satellite_together_reach_as_far_as_its_reach(client: TestClient) -> None:
    # A satellite's reach is every place that sees it at the pattern's least elevation. Drawn as
    # one outline it is a cone three beams wide about the nadir; drawn beam by beam it is nineteen
    # cones. The outermost of them ends where the outline does, or the two drawings disagree
    # wherever the view changes from one to the other. A coarse step is asked for: the pattern is
    # the shell's, whatever the span.
    for ref in (LEO_1200_REF, ref_of("starlink-gen1"), ref_of("geo")):
        view = client.get(f"/api/v1/constellations/{ref}/view", params={"step_s": 300}).json()

        for pattern in view["beams"]:
            half = pattern["half_angle_deg"]
            from_nadir = [math.degrees(math.acos(axis[0])) for axis in pattern["axes"]]
            assert max(from_nadir) + half == pytest.approx(3 * half, abs=0.1)
            # And no beam reaches beyond the reach.
            assert all(angle + half <= 3 * half + 0.1 for angle in from_nadir)
            # The centre looks straight down, a ring of six stands one beam's width from it and a
            # ring of twelve two widths from it, each at its angular distance from the nadir.
            rings = [round(angle / half) for angle in from_nadir]
            assert sorted(rings) == [0] + [1] * 6 + [2] * 12


def test_a_constellation_nobody_ships_is_not_found(client: TestClient) -> None:
    answer = client.get("/api/v1/constellations/nobody@1.0.0/view")

    assert answer.status_code == 404
    assert answer.json()["error_code"] == "RESOURCE_NOT_FOUND"
    # The route itself refused it, naming what it looked for — not the gateway's rule for a path
    # that names no route at all.
    assert "nobody@1.0.0" in answer.json()["message"]
    assert answer.json()["details"]["constellation_ref"] == "nobody@1.0.0"


@pytest.mark.parametrize(
    ("query", "reason"),
    [
        ({"from_s": 60, "to_s": 60}, "empty_span"),
        ({"from_s": 90, "to_s": 60}, "empty_span"),
        ({"from_s": -1, "to_s": 60}, "time_before_the_start"),
        ({"step_s": 0}, "step_not_positive"),
        ({"step_s": -5}, "step_not_positive"),
    ],
)
def test_a_span_that_holds_no_instant_is_refused_and_says_why(
    client: TestClient, query: dict[str, float], reason: str
) -> None:
    answer = client.get(VIEW, params=query)

    assert answer.status_code == 400, answer.text
    assert answer.json()["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert answer.json()["details"]["reason"] == reason


@pytest.mark.parametrize("name", ["from_s", "to_s", "step_s"])
@pytest.mark.parametrize("written", ["nan", "inf", "-inf"])
def test_a_bound_or_step_that_is_not_a_finite_number_is_refused_and_names_it(
    client: TestClient, name: str, written: str
) -> None:
    # ``nan``, ``inf`` and ``-inf`` are read as numbers of the parameter's type, and no comparison
    # with ``nan`` is true: the view has to look for them before it compares anything, or they
    # reach the arithmetic and the gateway answers 500. They cannot be written into an answer
    # either, so the refusal names the parameter and the text that was sent.
    answer = client.get(VIEW, params={name: written})

    assert answer.status_code == 400, answer.text
    assert answer.json()["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert answer.json()["details"] == {
        "reason": "value_not_finite",
        "parameter": name,
        "value": written,
    }


def test_a_step_that_is_not_a_number_is_refused_as_a_malformed_request(client: TestClient) -> None:
    # The gateway's rule for a parameter that is not of its type, as for a body that is not the
    # request model: the envelope of a schema validation error, with the status 400.
    answer = client.get(VIEW, params={"step_s": "soon"})

    assert answer.status_code == 400
    assert answer.json()["error_code"] == "SCHEMA_VALIDATION_ERROR"


def test_an_answer_that_would_hold_too_many_places_is_refused_and_says_which_step_fits(
    client: TestClient,
) -> None:
    starlink = f"/api/v1/constellations/{ref_of('starlink-gen1')}/view"
    satellites = build_starlink_gen1_constellation().satellite_count

    refused = client.get(starlink, params={"from_s": 0, "to_s": 600, "step_s": 0.1})

    assert refused.status_code == 422, refused.text
    body = refused.json()
    assert body["error_code"] == "SEMANTIC_VALIDATION_ERROR"
    details = body["details"]
    assert details["reason"] == "answer_too_large"
    assert details["positions"] == satellites * 6001
    assert details["max_positions"] < satellites * 6001
    # The smallest step, of the steps the view asks by, whose answer fits.
    least = float(details["least_step_s"])
    assert least > 0.1
    samples = math.floor(600 / least) + 1
    assert satellites * samples <= details["max_positions"]

    accepted = client.get(starlink, params={"from_s": 0, "to_s": 600, "step_s": least})

    assert accepted.status_code == 200, accepted.text


def test_a_step_too_small_to_sample_the_span_is_refused_before_any_instant_is_built(
    client: TestClient,
) -> None:
    starlink = f"/api/v1/constellations/{ref_of('starlink-gen1')}/view"
    satellites = build_starlink_gen1_constellation().satellite_count

    # A microsecond, over ten minutes: six hundred million instants, too many for any answer. The
    # refusal says how many were asked for, and the least step that fits the span.
    refused = client.get(starlink, params={"from_s": 0, "to_s": 600, "step_s": 1e-6})

    assert refused.status_code == 422, refused.text
    details = refused.json()["details"]
    assert details["reason"] == "answer_too_large"
    assert details["instants"] == 600_000_001
    assert details["positions"] == satellites * 600_000_001
    assert details["least_step_s"] == 10.0

    # A step so small that its instants could not be built at all: the size of the answer is
    # found by arithmetic, before the first instant exists, so the refusal is the same.
    absurd = client.get(starlink, params={"from_s": 0, "to_s": 600, "step_s": 1e-300})

    assert absurd.status_code == 422, absurd.text
    asked = absurd.json()["details"]
    assert asked["reason"] == "answer_too_large"
    assert asked["instants"] > 10**300
    assert asked["positions"] == satellites * asked["instants"]


def test_the_view_of_a_constellation_is_the_same_whenever_it_is_asked(client: TestClient) -> None:
    # A view built once is kept by the gateway and answered again. A second ask that finds it kept
    # proves nothing about the view: it is handed the very object the first ask built. The cache is
    # let go before each ask, so that each answer is built again, from the constellation and the
    # span alone — and the cache's own account says so: a miss each time, never a hit.
    span = {"from_s": 100, "to_s": 160, "step_s": 10}
    constellation_view_cache_clear()
    first = client.get(VIEW, params=span).json()
    constellation_view_cache_clear()

    again = client.get(VIEW, params=span).json()

    assert again == first
    # Both were answers of the view, and not one refusal twice.
    assert first["times_s"] == [100.0, 110.0, 120.0, 130.0, 140.0, 150.0, 160.0]
    assert len(first["satellites"]) == 72
    # The second answer was built again: nothing was kept when it was asked for, and what is kept
    # now is the one view that ask built, of seven instants and 72 satellites.
    kept = constellation_view_cache_info()
    assert (kept.hits, kept.misses, kept.currsize) == (0, 1, 1)
    assert kept.positions == 7 * 72


def test_the_route_answers_a_view_asked_for_again_from_a_cache_bounded_by_what_it_holds(
    client: TestClient,
) -> None:
    constellation_view_cache_clear()

    first = client.get(VIEW, params={"from_s": 0, "to_s": 60, "step_s": 20}).json()
    again = client.get(VIEW, params={"from_s": 0, "to_s": 60, "step_s": 20}).json()

    assert again == first
    kept = constellation_view_cache_info()
    # The second answer was the first, kept: one view, of four instants and 72 satellites.
    assert (kept.hits, kept.misses, kept.currsize) == (1, 1, 1)
    assert kept.positions == 4 * 72
    # What the cache may hold in all is no more positions than one answer may.
    assert kept.budget == MAX_POSITIONS
    assert kept.positions <= kept.budget


def test_the_cache_gives_up_the_view_asked_for_longest_ago_once_it_holds_more_than_it_may() -> None:
    # A view of the first generation of Starlink retains 39 MB, and one near the bound of an
    # answer about twice that. A cache that counted views and not their size could be made to
    # hold sixteen of them, more than a gigabyte for good, by whoever asked for sixteen spans.
    # The cache holds no more positions in all than it is given room for, and when a view would
    # take it past that, gives up the view asked for longest ago first.
    leo = build_leo_1200_constellation()
    views = [constellation_view(leo, 60.0 * start, 60.0 * (start + 1), 10.0) for start in range(3)]
    positions = len(views[0].times_s) * len(views[0].satellites)
    cache = ConstellationViewCache(budget=2 * positions)

    cache.keep("a", views[0])
    cache.keep("b", views[1])
    assert cache.info().currsize == 2
    assert cache.info().positions == 2 * positions

    # Asking for a view is asking for it: ``a`` was asked for more recently than ``b``.
    assert cache.get("a") is views[0]
    cache.keep("c", views[2])
    assert cache.info().positions <= cache.info().budget
    assert cache.get("b") is None
    assert cache.get("a") is views[0]
    assert cache.get("c") is views[2]

    # A view larger than all the room is not kept at all, and nothing else is kept beside it.
    cache.keep("vast", constellation_view(build_starlink_gen1_constellation(), 0.0, 600.0, 300.0))
    assert cache.get("vast") is None
    assert cache.info().currsize == 0


def test_an_ordinary_user_reads_the_constellations_and_needs_no_right_beyond_being_signed_in(
    store: SqliteArtifactStore, client: TestClient
) -> None:
    user: UserRecord | None = store.get_user_by_username("researcher")

    assert user is not None and not user.is_admin
    assert client.get(LIST).status_code == 200
    assert client.get(VIEW).status_code == 200
