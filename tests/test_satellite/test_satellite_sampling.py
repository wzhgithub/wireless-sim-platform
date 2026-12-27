"""The rule for which satellites a terminal observes, held by a count.

A scenario may declare a whole shell of satellites as nodes, and the park has 200 terminals. The
engine observes, for a terminal, the satellites it is linked to and the ones visible from it; it
finds the visible ones by scanning the sky once per cell of a grid over the ground and once per
sampling instant, not once per terminal. Two counters say what the rule cost: the satellite
elevations the scans computed, and the (terminal, satellite) pairs observed exactly.

The count is checked against the physics: every satellite visible from the park is among the
candidates of every terminal there, found by the mathematics of orbits and not by the engine's
rule.
"""

from __future__ import annotations

from typing import Any

from test_engine_and_golden_phy.support import ScenarioBuilder, interface, profile

from test_satellite.support import S_BAND, beam_index_by_the_orbits
from wsim.contracts import LinkRole, NodeRole
from wsim.contracts.constellation import Constellation
from wsim.contracts.models import GroundOrigin, HeterogeneousNodeSpec, OrbitSlot
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.orbits import ground_position_m, link_geometry, local_axes, satellite_state
from wsim.engine_ref.orbits import is_visible as satellite_is_visible
from wsim.engine_ref.satellites import CANDIDATE_MARGIN_DEG

PARK = (30.25, 120.25)
"""Where the park stands for these tests: the middle of a cell of the engine's grid, so that its
terminals lie in one cell and the sky over it is scanned once per instant."""
PLANES = 8
SATELLITES_TO_A_PLANE = 20
SATELLITE_COUNT = PLANES * SATELLITES_TO_A_PLANE + 1  # the shell, and one satellite overhead
TERMINALS = 200
MIN_ELEVATION_DEG = 10.0
LINKED = "sat-000-00"
"""The satellite every terminal is linked to: the first of the shell, far from the park."""
OVERHEAD = "sat-over"
"""A satellite of a second shell that stands at the park's zenith at the start and is linked to
no terminal."""


def shell_constellation() -> Constellation:
    """A shell of 160 satellites at 550 km, inclined at 53°, in eight planes — none of them over
    the park in the first seconds — and a second shell of one satellite on a polar orbit that
    stands at the park's zenith at the start."""
    return Constellation.model_validate(
        {
            "constellation_id": "test-shell",
            "version": "1.0.0",
            "name": "测试壳层",
            "service_band": "S",
            "feeder_band": "Ka",
            "shells": [
                {
                    "shell_id": "shell-1",
                    "altitude_km": 550.0,
                    "inclination_deg": 53.0,
                    "plane_count": PLANES,
                    "satellites_per_plane": SATELLITES_TO_A_PLANE,
                },
                {
                    "shell_id": "overhead",
                    "altitude_km": 550.0,
                    "inclination_deg": 90.0,
                    "plane_count": 1,
                    "satellites_per_plane": 1,
                    "raan_offset_deg": 120.25,
                    "phase_offset_deg": 30.25,
                },
            ],
        }
    )


def park_scenario(duration_s: float) -> Any:
    """``TERMINALS`` terminals over a kilometre of the park, each linked to the first satellite of
    the shell; every satellite of both shells is a node of the scenario."""
    builder = ScenarioBuilder("park-under-a-shell", duration_s=duration_s)
    builder.with_propagation("prop.free_space.v1")
    builder.with_profiles(
        profile("terminal", NodeRole.TERMINAL, interface("rf0", S_BAND)),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            interface("service", S_BAND),
            mobility="mob.orbit.v1",
        ),
    )
    for index in range(TERMINALS):
        builder.with_node(
            f"ue{index:03d}",
            "terminal",
            position=(1_000.0 * (index % 20) / 20.0, 1_000.0 * (index // 20) / 20.0, 1.5),
        )
        builder.with_link(
            f"ue{index:03d}",
            "rf0",
            LINKED,
            "service",
            link_id=f"up-{index:03d}",
            role=LinkRole.SERVICE,
        )
    for plane in range(PLANES):
        for index in range(SATELLITES_TO_A_PLANE):
            builder.nodes[f"sat-{plane:03d}-{index:02d}"] = HeterogeneousNodeSpec(
                node_id=f"sat-{plane:03d}-{index:02d}",
                profile_id="satellite",
                orbit=OrbitSlot(shell_id="shell-1", plane_index=plane, satellite_index=index),
            )
    builder.nodes[OVERHEAD] = HeterogeneousNodeSpec(
        node_id=OVERHEAD,
        profile_id="satellite",
        orbit=OrbitSlot(shell_id="overhead", plane_index=0, satellite_index=0),
    )
    spec = builder.build()
    return spec.model_copy(
        update={
            "constellation_ref": "test-shell@1.0.0",
            "ground_origin": GroundOrigin(latitude_deg=PARK[0], longitude_deg=PARK[1]),
        }
    )


def prepared(spec: Any, constellation: Constellation) -> ReferenceDiscreteEventAdapter:
    from wsim.compiler import compile_scenario

    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        constellations={(constellation.constellation_id, constellation.version): constellation},
    )
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, spec.base_seed)
    return adapter


def candidates_in_the_sky(constellation: Constellation, at_s: float) -> int:
    """How many satellites stand within the engine's candidate margin of the minimum elevation
    from the park at ``at_s``, by the mathematics of orbits: what a scan of the sky must find."""
    minimum = MIN_ELEVATION_DEG - CANDIDATE_MARGIN_DEG
    states = [satellite_state(constellation.shells[1], 0, 0, at_s)]
    states += [
        satellite_state(constellation.shells[0], plane, index, at_s)
        for plane in range(PLANES)
        for index in range(SATELLITES_TO_A_PLANE)
    ]
    return sum(1 for state in states if link_geometry(state, *PARK).elevation_deg >= minimum)


def test_the_sky_is_scanned_once_per_instant_and_not_once_per_terminal() -> None:
    """Over 2 s of simulation — twenty sampling instants — the sky over the park is scanned once
    per instant, examining each of the 161 satellites once. Each terminal is then observed exactly
    with the satellite it is linked to and with the candidates the scan found, by the mathematics
    of orbits — a handful — and with no other satellite. Examining every satellite for every
    terminal would have been 644,000 pairs."""
    adapter = prepared(park_scenario(duration_s=2.0), shell_constellation())
    constellation = shell_constellation()

    adapter.step_until(2.0)

    budget = adapter.satellite_sampling_budget()
    instants = 20  # at 0.0 s and at every refresh of the first two seconds
    assert budget.sky_scans == instants * SATELLITE_COUNT
    expected_pairs = sum(
        TERMINALS * (1 + candidates_in_the_sky(constellation, 0.1 * step))
        for step in range(instants)
    )
    assert budget.pair_samples == expected_pairs
    assert expected_pairs * 25 < instants * TERMINALS * SATELLITE_COUNT
    assert budget.sky_scans * 190 < instants * TERMINALS * SATELLITE_COUNT


def test_every_satellite_visible_from_the_park_is_a_candidate_of_every_terminal_there() -> None:
    """At each of several instants, the satellites the terminals' views report as visible are the
    satellites the mathematics of orbits says stand above the park's horizon at the minimum
    elevation — all of them, and no other."""
    adapter = prepared(park_scenario(duration_s=3.0), shell_constellation())
    constellation = shell_constellation()

    for at_s in (0.0, 0.7, 1.9, 2.6):
        adapter.step_until(at_s)
        visible_by_the_orbits = {
            f"sat-{plane:03d}-{index:02d}"
            for plane in range(PLANES)
            for index in range(SATELLITES_TO_A_PLANE)
            if satellite_is_visible(
                satellite_state(constellation.shells[0], plane, index, at_s),
                *PARK,
                min_elevation_deg=MIN_ELEVATION_DEG,
            )
        } | {
            OVERHEAD
            if satellite_is_visible(
                satellite_state(constellation.shells[1], 0, 0, at_s),
                *PARK,
                min_elevation_deg=MIN_ELEVATION_DEG,
            )
            else None
        } - {None}
        views = adapter.snapshot_views([f"node:ue{index:03d}" for index in range(TERMINALS)])
        reported = [
            {satellite for satellite, visible in view.extra["satellite_visible"].items() if visible}
            for view in views.values()
        ]

        assert reported, "the views carry no satellite observables"
        assert all(satellites == reported[0] for satellites in reported)
        assert reported[0] == visible_by_the_orbits
        assert OVERHEAD in reported[0]  # the satellite overhead is visible


def test_a_terminal_observes_a_satellite_it_is_linked_to_before_it_rises() -> None:
    """A linked satellite is observed whether or not it is visible, so that the curves of a pass
    run from before the rise to after the setting; a satellite in no beam of which the terminal
    stands carries no received power and no beam."""
    adapter = prepared(park_scenario(duration_s=0.5), shell_constellation())

    adapter.step_until(0.5)

    view = adapter.snapshot_views(["node:ue000"])["node:ue000"]
    assert view.extra["satellite_visible"][LINKED] is False  # far below the park's horizon
    assert view.extra["satellite_elevation_deg"][LINKED] < -40.0
    assert LINKED not in view.extra["satellite_rx_power_dbm"]
    assert LINKED not in view.extra["satellite_beam_index"]
    assert view.extra["serving_satellite_node_id"] == LINKED


def test_a_terminal_sees_the_beam_and_the_power_of_a_satellite_it_is_not_linked_to() -> None:
    """A satellite visible from the park and in a beam of which the terminal stands is observed
    with its beam and its power, though no Logical Link joins them: what a policy of handover
    reads before a handover. The satellite overhead holds the terminal in its central beam at the
    start, and its beams sweep over the terminal as it travels north."""
    constellation = shell_constellation()
    adapter = prepared(park_scenario(duration_s=4.0), constellation)
    east, _, up = local_axes(*PARK)
    place = ground_position_m(*PARK) + 1.5 * up

    seen: list[int] = []
    for step in range(0, 9):
        at_s = step * 0.5
        adapter.step_until(at_s)
        view = adapter.snapshot_views(["node:ue000"])["node:ue000"]
        beam = view.extra["satellite_beam_index"].get(OVERHEAD)
        # The beam the view names is the one the layout of the beams gives the terminal's place
        # under the satellite's position at that instant, by the mathematics of orbits.
        holding = beam_index_by_the_orbits(constellation, "overhead", 0, 0, place, at_s)
        assert beam == holding
        if beam is not None:
            # About −76 dBm at the zenith for the S-band handheld at 550 km over 20 MHz, a few
            # decibels less towards the rim of the footprint: the satellite's EIRP density, which
            # holds the gain of its antenna, less the losses of the path (the tests of the beams
            # set the figure beside the link budget of TR 38.821).
            assert -90.0 < view.extra["satellite_rx_power_dbm"][OVERHEAD] < -70.0
        seen.append(-1 if beam is None else beam)

    assert seen[0] == 0
    assert seen[-1] >= 0  # the footprint, 85 km north of the point beneath the satellite, is
    # still over the terminal four seconds in
    assert len(set(seen)) >= 2  # the beams swept over the terminal


def test_the_trace_of_the_geometry_names_the_linked_and_the_serving_satellites_only() -> None:
    """The widened observation is for the views a policy reads; the event trace, from which the
    curves of a run are served, carries what each terminal sees of the satellites it is linked to
    and of the one that serves it, as it did."""
    adapter = prepared(park_scenario(duration_s=0.3), shell_constellation())

    adapter.step_until(0.3)

    traced = [
        event
        for event in adapter.collect_trace_events()
        if event.event_kind == "satellite_geometry"
    ]
    assert {event.payload["satellite_node_id"] for event in traced} == {LINKED}
    assert {event.target_id for event in traced} == {
        f"node:ue{index:03d}" for index in range(TERMINALS)
    }
