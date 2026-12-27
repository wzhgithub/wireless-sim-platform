"""The instant estimate of a live edit, coverage fields and their calibration (seam S3).

The physics these are checked against is the arithmetic of a link: a wave loses more over a longer
path, loses again behind a body, and is harder to hear next to another transmitter on its band.
"""

from __future__ import annotations

import math
import sys
from time import perf_counter
from typing import Any

import numpy as np
import pytest
from test_engine_ref_twin.test_geometry_propagation import FakeSionnaRt, install
from test_gateway_and_cli.support import model

from presets_examples.venues import build_builtin_catalog
from wsim.contracts import (
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    JammerSpec,
    LogicalLinkSpec,
    NodeProfile,
    NodeRole,
    RadioInterfaceSpec,
    ScenarioSpec,
    TimelineAction,
    TrafficFlowSpec,
    TwinSceneBundle,
    TwinVenue,
    TwinVenueRef,
    VenueKind,
    VenueObstacle,
    VenueRoute,
    sha256_canonical,
)
from wsim.contracts.enums import ConfidenceLevel
from wsim.contracts.errors import SchemaValidationError
from wsim.contracts.twin import CoverageGridSpec
from wsim.store import SqliteArtifactStore
from wsim.store.twin_store import TwinStore, seed_builtin_twin_catalog
from wsim.twin.coverage import CoverageService, MeasuredPoint, grid_points
from wsim.twin.estimator import (
    PROVENANCE,
    LiveEditOverrides,
    LiveEstimator,
    nodes_in_service,
    route_waypoints,
)

CATALOG = build_builtin_catalog()
VENUES = {venue.venue_id: venue for venue in CATALOG.venues}
SCENES = {bundle.bundle_id: bundle for bundle in CATALOG.bundles}


def node(role: NodeRole, *, tx_power_dbm: float = 30.0, band: float = 2.4e9) -> NodeProfile:
    return NodeProfile(
        profile_id=role.value,
        role=role,
        mobility=model("mob.static.v1"),
        interfaces=(
            RadioInterfaceSpec(
                interface_id="rf0",
                band_center_hz=band,
                bandwidth_hz=20e6,
                tx_power_dbm=tx_power_dbm,
                antenna=model("ant.isotropic.v1"),
                protocol_stack=model("mac.tdma.v1"),
            ),
        ),
    )


def scene_of(
    *,
    nodes: dict[str, tuple[NodeRole, tuple[float, float, float]]],
    links: tuple[tuple[str, str], ...] = (),
    flows: tuple[tuple[str, str, float], ...] = (),
    jammers: dict[str, tuple[str, float, float | None]] | None = None,
    actions: tuple[TimelineAction, ...] = (),
    exponent: float = 3.0,
) -> TwinSceneBundle:
    """A scene of one profile per role, on the band every test here uses."""
    profiles = {role.value: node(role) for role in {item[0] for item in nodes.values()}}
    return TwinSceneBundle(
        bundle_id="estimate-scene",
        name="estimate scene",
        venue=TwinVenueRef(venue_id="estimate-venue", version="1", sha256="0" * 64),
        scenario=ScenarioSpec(
            scenario_id="estimate-scene",
            duration_s=10.0,
            environment=EnvironmentSpec(
                propagation=model("prop.log_distance.v1", exponent=exponent)
            ),
            node_profiles=profiles,
            nodes={
                node_id: HeterogeneousNodeSpec(
                    node_id=node_id, profile_id=role.value, position_m=where
                )
                for node_id, (role, where) in nodes.items()
            },
            logical_links={
                f"{source}>{target}": LogicalLinkSpec(
                    link_id=f"{source}>{target}",
                    src_node_id=source,
                    src_interface_id="rf0",
                    dst_node_id=target,
                    dst_interface_id="rf0",
                )
                for source, target in links
            },
            traffic_flows={
                f"{source}>{target}": TrafficFlowSpec(
                    flow_id=f"{source}>{target}",
                    src_node_id=source,
                    dst_node_id=target,
                    model=model("traffic.cbr.v1", rate_pps=rate),
                    start_s=0.0,
                    stop_s=10.0,
                    packet_size_bytes=256,
                )
                for source, target, rate in flows
            },
            jammers={
                jammer_id: JammerSpec(
                    jammer_id=jammer_id,
                    node_id=on,
                    interface_id="rf0",
                    waveform=model("jammer.barrage.v1"),
                    start_s=start,
                    stop_s=stop,
                )
                for jammer_id, (on, start, stop) in (jammers or {}).items()
            },
        ),
        timeline_actions=actions,
    )


def empty_venue(*obstacles: VenueObstacle) -> TwinVenue:
    return TwinVenue(
        venue_id="estimate-venue",
        version="1",
        name="Estimate venue",
        kind=VenueKind.INDOOR_LAB,
        bounds_m=(0.0, 400.0, 0.0, 400.0, 0.0, 20.0),
        obstacles=obstacles,
    )


ONE_STATION = {"bs": (NodeRole.GATEWAY, (0.0, 0.0, 10.0))}
TWO_STATIONS = {**ONE_STATION, "bs-2": (NodeRole.GATEWAY, (300.0, 0.0, 10.0))}


def wall_between() -> VenueObstacle:
    """A concrete wall on the path from the station at the origin to a terminal at 100 m."""
    return VenueObstacle(
        obstacle_id="wall",
        name="wall",
        shape="box",
        position_m=(50.0, 0.0, 5.0),
        size_m=(1.0, 40.0, 10.0),
        attenuation_db=40.0,
    )


def rsrp_of(estimate: dict[str, Any], node_id: str) -> float:
    value = next(item["rsrp_dbm"] for item in estimate["terminals"] if item["node_id"] == node_id)
    return float(value)


# --------------------------------------------------------------------------
# The estimate
# --------------------------------------------------------------------------


def test_an_estimate_says_of_itself_that_it_is_one_and_repeats_itself_exactly() -> None:
    scene = SCENES["lab-studio-patrol-marked-walks"]
    venue = VENUES["lab-studio"]
    estimator = LiveEstimator()

    first = estimator.estimate(scene, venue.obstacles)
    second = estimator.estimate(scene, venue.obstacles)

    assert first["is_estimate"] is True
    assert first["provenance"] == PROVENANCE and "Simulation Engine" in first["provenance"]
    assert {k: v for k, v in first.items() if k != "elapsed_ms"} == {
        k: v for k, v in second.items() if k != "elapsed_ms"
    }
    for terminal in first["terminals"]:
        for name in ("rsrp_dbm", "sinr_db", "effective_throughput_mbps"):
            assert terminal[name] is None or math.isfinite(terminal[name])
        assert terminal["prb_used"] >= 0 and terminal["effective_throughput_mbps"] >= 0.0


@pytest.mark.parametrize("bundle_id", ["lab-studio-patrol-marked-walks", "campus-small-walk"])
def test_an_estimate_answers_well_inside_fifty_milliseconds(bundle_id: str) -> None:
    """On a venue the size of a laboratory or a small campus the estimate is made at once."""
    scene = SCENES[bundle_id]
    started = perf_counter()
    estimate = LiveEstimator().estimate(scene, VENUES[scene.venue.venue_id].obstacles)
    elapsed_ms = (perf_counter() - started) * 1000.0

    assert estimate["elapsed_ms"] < 50.0
    assert elapsed_ms < 50.0


def test_an_edit_on_the_largest_venue_is_estimated_at_once_once_its_paths_are_traced() -> None:
    """The first estimate of the 312-building campus traces a path for every terminal and station;
    an edit that follows retraces none, and answers inside fifty milliseconds."""
    scene = SCENES["campus-binjiang-uplink-grant"]
    obstacles = VENUES["campus-binjiang"].obstacles
    estimator = LiveEstimator()
    estimator.estimate(scene, obstacles)
    traced = len(estimator.cache)
    assert traced > 0

    # The quickest of three answers. What an edit costs is what the estimator does for it, and a
    # process that has run for minutes — or a machine others share — can stall one call for
    # reasons of its own; the quickest call is not held up by them.
    switched = LiveEditOverrides(enabled={"bs-2": False})
    elapsed_ms = math.inf
    for _ in range(3):
        started = perf_counter()
        estimate = estimator.estimate(scene, obstacles, overrides=switched)
        elapsed_ms = min(elapsed_ms, (perf_counter() - started) * 1000.0)

    assert estimate["elapsed_ms"] < 50.0 and elapsed_ms < 50.0
    assert len(estimator.cache) == traced
    assert next(s for s in estimate["stations"] if s["node_id"] == "bs-2") == {
        "node_id": "bs-2",
        "online": False,
        "attached_terminals": 0,
        "prb_utilization": 0.0,
    }


def test_a_terminal_hears_less_the_FARTHER_IT_STANDS_AND_LESS_BEHIND_A_WALL() -> None:
    scene = scene_of(
        nodes={
            **ONE_STATION,
            "near": (NodeRole.TERMINAL, (20.0, 0.0, 1.5)),
            "far": (NodeRole.TERMINAL, (200.0, 0.0, 1.5)),
        },
        links=(("near", "bs"), ("far", "bs")),
    )
    open_field = LiveEstimator().estimate(scene, ())
    walled = LiveEstimator().estimate(scene, (wall_between(),))

    # Ten times the path: the station stands 8.5 m above the terminals, so the paths are 21.7 m
    # and 200.2 m, and thirty decibels per decade of distance gives 28.9 dB between them.
    assert rsrp_of(open_field, "near") - rsrp_of(open_field, "far") == pytest.approx(
        28.93, abs=0.05
    )
    # The wall stands 50 m from the station: the near terminal, at 20 m, is not behind it and
    # hears exactly what it heard; the far one, at 200 m, has the wall on its path, loses what
    # crossing it costs, and is told so.
    assert rsrp_of(walled, "near") == rsrp_of(open_field, "near")
    assert rsrp_of(walled, "far") < rsrp_of(open_field, "far") - 6.0
    near = next(t for t in walled["terminals"] if t["node_id"] == "near")
    far = next(t for t in walled["terminals"] if t["node_id"] == "far")
    assert near["occluded"] is False and far["occluded"] is True
    assert far["occluding_obstacle_ids"] == ["wall"]


def test_a_station_switched_off_no_longer_serves_anyone() -> None:
    scene = scene_of(
        nodes={**TWO_STATIONS, "ue": (NodeRole.TERMINAL, (40.0, 0.0, 1.5))},
        links=(("ue", "bs"), ("ue", "bs-2")),
    )
    before = LiveEstimator().estimate(scene, ())
    after = LiveEstimator().estimate(scene, (), overrides=LiveEditOverrides(enabled={"bs": False}))

    def served(estimate: dict[str, Any]) -> Any:
        return estimate["terminals"][0]["serving_node_id"]

    assert served(before) == "bs" and served(after) == "bs-2"
    assert rsrp_of(after, "ue") < rsrp_of(before, "ue") - 20.0
    assert [s["online"] for s in after["stations"]] == [False, True]


def placed(
    scene: TwinSceneBundle, **added: tuple[NodeRole, tuple[float, float, float]]
) -> dict[str, tuple[NodeRole, tuple[float, float, float]]]:
    """The nodes of ``scene`` as a scene is built from them, with ``added`` beside them."""
    nodes = {
        node_id: (
            NodeRole(node.profile_id),
            (float(node.position_m[0]), float(node.position_m[1]), float(node.position_m[2])),
        )
        for node_id, node in scene.scenario.nodes.items()
    }
    return {**nodes, **added}


def test_another_station_on_the_same_band_and_a_jammer_LOWER_WHAT_A_TERMINAL_CAN_HEAR() -> None:
    quiet = scene_of(
        nodes={**ONE_STATION, "ue": (NodeRole.TERMINAL, (20.0, 0.0, 1.5))}, links=(("ue", "bs"),)
    )
    # A second station on the same band, 80 m from the terminal: too far to serve it in place of
    # the one 20 m away, near enough to be heard on top of what that one sends.
    busy = scene_of(
        nodes=placed(quiet, **{"bs-2": (NodeRole.GATEWAY, (100.0, 0.0, 10.0))}),
        links=(("ue", "bs"), ("ue", "bs-2")),
    )
    jammer_at = {"jam": (NodeRole.JAMMER, (100.0, 20.0, 1.5))}
    jammed = scene_of(
        nodes=placed(quiet, **jammer_at),
        links=(("ue", "bs"),),
        jammers={"barrage": ("jam", 0.0, None)},
    )

    def sinr(scene: TwinSceneBundle, at_s: float = 0.0) -> float:
        heard = LiveEstimator().estimate(scene, (), at_s=at_s)["terminals"][0]["sinr_db"]
        return float(heard)

    assert sinr(busy) < sinr(quiet) - 10.0
    assert sinr(jammed) < sinr(quiet) - 10.0
    # A jammer that has stopped emitting no longer lowers what the terminal hears.
    silent = scene_of(
        nodes=placed(quiet, **jammer_at),
        links=(("ue", "bs"),),
        jammers={"barrage": ("jam", 0.0, 2.0)},
    )
    assert sinr(silent, at_s=3.0) > sinr(jammed, at_s=3.0) + 10.0


def test_a_route_is_bound_as_offsets_from_the_node_and_not_FROM_THE_VENUE_ORIGIN() -> None:
    route = VenueRoute(
        route_id="r",
        waypoints_m=((3.0, 1.0, 0.0), (8.3, 1.0, 0.0)),
        closed_loop=False,
        default_speed_mps=1.2,
    )

    bound = route_waypoints(route, (3.0, 1.0, 0.5))

    assert bound == {
        "waypoints_m": [[0.0, 0.0, -0.5], [pytest.approx(5.3), 0.0, -0.5]],
        "speed_mps": 1.2,
        "closed_loop": False,
    }
    # Given back to the engine, the node reaches the corners where the venue put them.
    from wsim.engine_ref.primitives import build_mobility

    mobility = build_mobility(model("mob.waypoints.v1", **bound))
    arrival = mobility.position_m(np.array([3.0, 1.0, 0.5]), 10.0)
    assert tuple(arrival) == pytest.approx((8.3, 1.0, 0.0))


def test_a_node_is_out_of_service_while_a_timeline_action_keeps_it_switched_off() -> None:
    off = TimelineAction(
        action_id="a1", kind="station_switch", at_s=5.0, target_id="bs", params={"on": False}
    )
    on = TimelineAction(
        action_id="a2", kind="station_switch", at_s=8.0, target_id="bs", params={"on": True}
    )
    scene = scene_of(nodes=ONE_STATION, actions=(off, on))

    assert nodes_in_service(scene, 0.0)["bs"] is True
    assert nodes_in_service(scene, 6.0)["bs"] is False
    assert nodes_in_service(scene, 9.0)["bs"] is True


# --------------------------------------------------------------------------
# Coverage fields
# --------------------------------------------------------------------------


GRID = CoverageGridSpec(bounds_m=(0.0, 300.0, -50.0, 50.0), step_m=10.0)
STATIONS = {**TWO_STATIONS, "ue": (NodeRole.TERMINAL, (150.0, 0.0, 1.5))}
LINKS = (("ue", "bs"), ("ue", "bs-2"))


def test_a_coverage_field_gives_the_strongest_signal_at_every_point_of_the_grid() -> None:
    scene = scene_of(nodes=STATIONS, links=LINKS)

    field = CoverageService().field(empty_venue(), GRID, scene.scenario)

    points, xs, ys = grid_points(GRID)
    assert (len(xs), len(ys)) == (31, 11)
    assert len(field.values) == 11 and all(len(row) == 31 for row in field.values)
    assert (field.source, field.metric, field.unit) == ("builtin_ray_caster", "rsrp_dbm", "dBm")
    assert field.confidence_level is ConfidenceLevel.MODEL_ASSUMPTION
    assert field.artifact_sha256 == sha256_canonical(
        {"values": field.values, "grid": GRID.model_dump(mode="json")}
    )
    flat = np.asarray(field.values)
    # Right under a station the signal is strongest, and it fades with the square of distance
    # in decibels: ten times as far is thirty decibels less on an exponent of three.
    # The point under the station is 8.5 m below it: the loss at one metre, then three decibels
    # of exponent for every time that distance is tenfold.
    one_metre = 20 * math.log10(4 * math.pi * 1.0 * 2.4e9 / 299_792_458.0)
    assert flat[5, 0] == pytest.approx(30.0 - one_metre - 30.0 * math.log10(8.5), abs=0.05)
    assert flat[5, 10] < flat[5, 0] - 20.0
    # The same scene and the same grid give the same field.
    again = CoverageService().field(empty_venue(), GRID, scene.scenario)
    assert (again.field_id, again.values) == (field.field_id, field.values)


def test_a_wall_leaves_a_shadow_in_the_field() -> None:
    scene = scene_of(nodes=ONE_STATION, links=(("ue", "bs"),))
    open_field = CoverageService().field(empty_venue(), GRID, scene.scenario)

    shadow = CoverageService().field(empty_venue(wall_between()), GRID, scene.scenario).values

    # Ten metres on from the wall, on the line through it: the wave goes over the wall's top
    # edge, which costs less than going through it, and still costs.
    assert shadow[5][7] < open_field.values[5][7] - 6.0
    # A point far to the side of the wall is reached without crossing it.
    assert shadow[10][7] == pytest.approx(open_field.values[10][7])


def test_a_field_asked_of_sionna_rt_is_labelled_by_who_really_traced_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The label follows what traced the field, whatever this host has installed."""
    scene = scene_of(nodes=ONE_STATION, links=(("ue", "bs"),))
    service = CoverageService()
    asked_of_sionna = GRID.model_copy(update={"method": "sionna_rt"})

    # Where Sionna RT is not installed, the built-in ray caster answers and the field says so.
    monkeypatch.setitem(sys.modules, "sionna", None)
    monkeypatch.setitem(sys.modules, "sionna.rt", None)
    field = service.field(empty_venue(), asked_of_sionna, scene.scenario)
    built_in = service.field(empty_venue(), GRID, scene.scenario)

    assert field.source == "builtin_ray_caster"
    assert np.asarray(field.values) == pytest.approx(np.asarray(built_in.values), abs=0.5)

    # Where it is, it answers, and the field says that too.
    install(monkeypatch, FakeSionnaRt())
    field = service.field(empty_venue(), asked_of_sionna, scene.scenario)

    assert field.source == "sionna_rt"
    assert not np.allclose(np.asarray(field.values), np.asarray(built_in.values), atol=0.5)


def test_a_grid_too_fine_to_compute_is_refused() -> None:
    scene = scene_of(nodes=ONE_STATION, links=(("ue", "bs"),))

    with pytest.raises(SchemaValidationError) as refused:
        CoverageService().field(
            empty_venue(),
            CoverageGridSpec(bounds_m=(0.0, 300.0, -50.0, 50.0), step_m=0.01),
            scene.scenario,
        )

    assert refused.value.details["reason"] == "grid_too_large"


def test_a_delta_is_the_field_minus_its_baseline_point_BY_POINT() -> None:
    service = CoverageService()
    all_on = service.field(empty_venue(), GRID, scene_of(nodes=STATIONS, links=LINKS).scenario)
    one_off = service.field(empty_venue(), GRID, scene_of(nodes=ONE_STATION, links=LINKS).scenario)

    delta = service.delta(one_off, all_on)

    difference = np.asarray(one_off.values) - np.asarray(all_on.values)
    assert np.asarray(delta.delta_db) == pytest.approx(difference)
    assert delta.mean_delta_db == pytest.approx(float(difference.mean()))
    assert delta.min_delta_db == pytest.approx(float(difference.min()))
    assert delta.min_delta_db <= 0.0
    assert delta.max_delta_db == pytest.approx(float(difference.max()))
    assert delta.max_delta_db == 0.0
    assert (delta.baseline_field_id, delta.field_id) == (all_on.field_id, one_off.field_id)
    assert delta.confidence_level is ConfidenceLevel.MODEL_ASSUMPTION
    with pytest.raises(SchemaValidationError):
        service.delta(
            one_off,
            service.field(
                empty_venue(),
                GRID.model_copy(update={"step_m": 20.0}),
                scene_of(nodes=STATIONS, links=LINKS).scenario,
            ),
        )


def test_a_walk_is_fitted_by_a_line_that_the_field_IS_CORRECTED_BY() -> None:
    scene = scene_of(nodes=ONE_STATION, links=(("ue", "bs"),))
    service = CoverageService()
    field = service.field(empty_venue(), GRID, scene.scenario)
    walk = [
        MeasuredPoint((x, 0.0, 1.5), 1.5 * field.values[5][column] - 7.0 + 0.1 * ((column % 3) - 1))
        for column, x in ((column, column * 10.0) for column in range(0, 31, 2))
    ]

    fit = service.fit_measured_bias(field, walk)

    assert fit.slope == pytest.approx(1.5, abs=0.01) and fit.intercept_db == pytest.approx(
        -7.0, abs=0.2
    )
    assert fit.r_squared == pytest.approx(1.0, abs=1e-3) and fit.sample_count == 16
    assert fit.mae_db == pytest.approx(0.067, abs=0.02) and fit.rmse_db < 0.1
    assert fit.confidence_level is ConfidenceLevel.HYBRID_CALIBRATED
    corrected = service.field_of(fit.corrected_field_id or "")
    assert corrected is not None
    assert corrected.source == "measured_calibrated"
    assert corrected.confidence_level is ConfidenceLevel.HYBRID_CALIBRATED
    assert corrected.values[5][10] == pytest.approx(1.5 * field.values[5][10] - 7.0, abs=0.2)


def test_a_walk_measured_in_the_laboratory_bring_its_field_closer_to_what_was_measured(
    store: SqliteArtifactStore,
) -> None:
    """The laboratory ships three walks of synthetic reference data. Fitting a field of the venue
    to one of them leaves less error between the field and the walk than the field had
    uncorrected."""
    with TwinStore(store) as twin_store:
        seed_builtin_twin_catalog(twin_store)
    lab = VENUES["lab-studio"]
    read = lambda uri, digest: store.verify_file_sha256(uri, digest).read_bytes()  # noqa: E731
    service = CoverageService()
    grid = CoverageGridSpec(bounds_m=lab.bounds_m[:4], step_m=1.0)
    field = service.field(lab, grid, SCENES["lab-studio-patrol-marked-walks"].scenario)
    walk = service.measured_walk_of(lab, "walk-test-1", read)
    assert walk and len(walk.points) > 20

    fit = service.fit_measured_bias(field, walk)

    assert fit.confidence_level is ConfidenceLevel.HYBRID_CALIBRATED
    assert fit.sample_count >= 20
    # On the readings held out of the fit, the calibrated field is closer to the walk than the
    # field was before any calibration; the walk says it is not a measurement.
    assert fit.measurement_kind == "synthetic_reference"
    assert fit.held_out_mae_db is not None and fit.uncalibrated_mae_db is not None
    assert fit.held_out_mae_db < fit.uncalibrated_mae_db
