"""A ``Satellite Node`` in the engine (Seam S2): built from the constellation, observed, traced.

A satellite's place is the closed form of :mod:`wsim.engine_ref.orbits` — a function of the
satellite's orbital shell, its place in it, the scenario's place on Earth and the simulation time —
so the engine samples it at any instant and integrates nothing: a run that resumes from a
checkpoint finds every satellite where it was. The position is given in the frame of the scenario's
origin, metres east, north and up, which is the frame the engine reads a node's ``position_m`` in.

What a node on the ground observes of the satellites its ``Logical Links`` reach — the elevation,
the slant range, the one-way delay, the signed ``Carrier Doppler Shift`` and whether it is visible —
is in the node's view for a ``Control Policy Plugin`` to read, and is traced against time at every
refresh of the coupling, which is how the curves of an experiment are written.

Nothing of how a packet is judged changes: a scenario on the ground gives the results it gave, and
the golden cases hold them to it.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from test_engine_and_golden_phy.support import (
    ScenarioBuilder,
    compile_plan,
    control_manifest,
    interface,
    node_target,
    profile,
    single_link_scenario,
    store_plan,
)

from wsim.compiler import compile_scenario
from wsim.contracts import (
    ControlAction,
    NodeRole,
    PluginManifest,
    ScenarioSpec,
    SimViewSnapshot,
    TriggerPolicy,
)
from wsim.contracts.enums import LinkRole, TriggerKind
from wsim.contracts.models import GroundOrigin
from wsim.contracts.protocols import DeterministicRng, ReadOnlyBlackboard
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.orbits import (
    EARTH_ANGULAR_VELOCITY_RADPS,
    EARTH_RADIUS_M,
    carrier_doppler_shift_hz,
    link_geometry,
    one_way_delay_s,
    orbital_speed_mps,
    satellite_state,
    to_local_frame,
)
from wsim.runtime import TickBatchedControlBridge, run_simulation
from wsim.runtime.runner import advance
from wsim.store import SqliteArtifactStore

from .support import (
    ANTIPODE_PHASE_DEG,
    S_BAND,
    TEST_CONSTELLATION_REF,
    orbiting_constellation,
    satellite_node,
    single_pass_scenario,
)

SATELLITE_GEOMETRY_EVENT = "satellite_geometry"
SATELLITE_OBSERVABLES = (
    "satellite_elevation_deg",
    "satellite_slant_range_m",
    "satellite_one_way_delay_s",
    "satellite_carrier_doppler_shift_hz",
    "satellite_visible",
)
PARK = (30.0, 120.0)
ALTITUDE_M = 550_000.0
REFRESH_S = 0.1


def compile_satellite_plan(
    spec: ScenarioSpec,
    *,
    constellation: Any = None,
    plugins: Mapping[tuple[str, str], PluginManifest] | None = None,
) -> Any:
    """Compile ``spec`` against the reference engine with the test constellation named."""
    sky = constellation if constellation is not None else orbiting_constellation()
    return compile_scenario(
        spec,
        reference_capability_manifest(),
        plugins=dict(plugins or {}),
        constellations={(sky.constellation_id, sky.version): sky},
    )


def prepared(
    spec: ScenarioSpec,
    *,
    constellation: Any = None,
    plugins: Mapping[tuple[str, str], PluginManifest] | None = None,
    seed: int = 42,
) -> ReferenceDiscreteEventAdapter:
    """Compile ``spec`` with the test constellation and hand its plan to a fresh engine."""
    plan = compile_satellite_plan(spec, constellation=constellation, plugins=plugins)
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, seed)
    return adapter


def place_at(adapter: ReferenceDiscreteEventAdapter, node_id: str) -> np.ndarray:
    return np.asarray(
        adapter.snapshot_views([node_target(node_id)])[node_target(node_id)].extra["position_m"]
    )


def expected_place(sky: Any, sim_time_s: float, origin: tuple[float, float] = PARK) -> np.ndarray:
    """Where the mathematics of orbits put the test constellation's satellite, in the frame of
    ``origin``."""
    state = satellite_state(sky.shells[0], 0, 0, sim_time_s)
    return to_local_frame(state.position_m, *origin)


def satellite_events(adapter: ReferenceDiscreteEventAdapter) -> list[Any]:
    return [
        event
        for event in adapter.collect_trace_events()
        if event.event_kind == SATELLITE_GEOMETRY_EVENT
    ]


# ---------------------------------------------------------------------------
# Built, and where
# ---------------------------------------------------------------------------


def test_the_engine_builds_a_satellite_where_its_orbit_puts_it_in_the_frame_of_the_park() -> None:
    sky = orbiting_constellation()
    adapter = prepared(single_pass_scenario(), constellation=sky)

    place = place_at(adapter, "sat-1")

    assert place == pytest.approx(expected_place(sky, 0.0), abs=1e-6)
    assert place[0] == pytest.approx(0.0, abs=1.0) and place[1] == pytest.approx(0.0, abs=1.0)
    assert place[2] == pytest.approx(ALTITUDE_M, abs=1.0)


def test_a_satellite_moves_along_its_orbit_and_its_place_is_a_function_of_the_time_alone() -> None:
    sky = orbiting_constellation()
    stepped = prepared(single_pass_scenario(duration_s=400.0), constellation=sky)
    direct = prepared(single_pass_scenario(duration_s=400.0), constellation=sky)

    for moment in np.arange(REFRESH_S, 200.0, REFRESH_S):
        stepped.step_until(float(moment))
    stepped.step_until(200.0)
    direct.step_until(200.0)

    assert place_at(stepped, "sat-1") == pytest.approx(expected_place(sky, 200.0), abs=1e-6)
    assert place_at(direct, "sat-1") == pytest.approx(expected_place(sky, 200.0), abs=1e-6)
    assert place_at(stepped, "sat-1") == pytest.approx(place_at(direct, "sat-1"), abs=1e-9)


def turning_speed_mps() -> float:
    """How fast a point over the park at the satellite's height turns eastwards with the Earth, in
    metres per second: the Earth's angular velocity times its distance from the axis."""
    return float(
        EARTH_ANGULAR_VELOCITY_RADPS
        * (EARTH_RADIUS_M + ALTITUDE_M)
        * math.cos(math.radians(PARK[0]))
    )


def test_a_satellites_speed_is_that_of_its_orbit_as_the_earth_fixed_frame_sees_it() -> None:
    """The frame of a place is a turn of the frame fixed to the Earth, so the speed is the same in
    both: that of a circular orbit less the turning of the Earth carried along."""
    adapter = prepared(single_pass_scenario())

    velocity = np.asarray(
        adapter.snapshot_views([node_target("sat-1")])[node_target("sat-1")].extra["velocity_mps"]
    )
    state = satellite_state(orbiting_constellation().shells[0], 0, 0, 0.0)

    assert float(np.linalg.norm(velocity)) == pytest.approx(
        float(np.linalg.norm(state.velocity_mps)), rel=1e-9
    )
    # Over the park the orbit runs north along the meridian and the Earth turns east under it, so
    # the two are at right angles: the speed in the frame fixed to the Earth is the hypotenuse.
    turning = turning_speed_mps()
    assert float(np.linalg.norm(velocity)) == pytest.approx(
        math.hypot(float(orbital_speed_mps(ALTITUDE_M)), turning), rel=1e-6
    )


def test_the_place_the_scenario_names_for_its_frame_moves_the_satellite_with_it() -> None:
    """The origin of a scenario's positions stands where ``ground_origin`` says; a satellite is
    given in the frame of that place."""
    sky = orbiting_constellation()
    turin = single_pass_scenario().model_copy(
        update={"ground_origin": GroundOrigin(latitude_deg=45.0, longitude_deg=7.0)}
    )

    place = place_at(prepared(turin, constellation=sky), "sat-1")

    assert place == pytest.approx(expected_place(sky, 0.0, origin=(45.0, 7.0)), abs=1e-6)
    assert place[2] < ALTITUDE_M - 100_000.0  # the satellite over the park is far from Turin


def test_a_satellite_below_the_horizon_is_built_too_and_stands_where_its_orbit_puts_it() -> None:
    sky = orbiting_constellation(ANTIPODE_PHASE_DEG)
    adapter = prepared(single_pass_scenario(), constellation=sky)

    place = place_at(adapter, "sat-1")

    assert place == pytest.approx(expected_place(sky, 0.0), abs=1e-6)
    assert place[2] < 0.0


def test_a_satellite_is_built_by_the_satellite_it_claims_and_not_by_its_rank() -> None:
    """A shell of several planes and satellites: the node's ``orbit`` says which one it is."""
    sky = orbiting_constellation(plane_count=3, satellites_per_plane=4, phasing_factor_f=1)
    spec = single_pass_scenario(
        satellite=satellite_node(plane_index=2, satellite_index=3), duration_s=10.0
    )

    place = place_at(prepared(spec, constellation=sky), "sat-1")

    assert place == pytest.approx(
        to_local_frame(satellite_state(sky.shells[0], 2, 3, 0.0).position_m, *PARK), abs=1e-6
    )


# ---------------------------------------------------------------------------
# Resumed from a checkpoint
# ---------------------------------------------------------------------------


def test_a_run_resumed_from_a_checkpoint_finds_the_satellite_where_it_was(tmp_path: Path) -> None:
    sky = orbiting_constellation()
    whole = prepared(single_pass_scenario(duration_s=200.0), constellation=sky)
    cut = prepared(single_pass_scenario(duration_s=200.0), constellation=sky)
    cut.step_until(80.0)
    path = tmp_path / "cut.json"
    time_s, sha256 = cut.save_checkpoint(path)

    resumed = ReferenceDiscreteEventAdapter()
    resumed.load_checkpoint(path, sha256)
    resumed.prepare(
        compile_satellite_plan(single_pass_scenario(duration_s=200.0), constellation=sky), {}, 42
    )
    resumed.step_until(200.0)
    whole.step_until(200.0)

    assert time_s == pytest.approx(80.0)
    assert place_at(resumed, "sat-1") == pytest.approx(place_at(whole, "sat-1"), abs=1e-9)
    assert place_at(resumed, "sat-1") == pytest.approx(expected_place(sky, 200.0), abs=1e-6)


def test_the_curves_after_a_checkpoint_are_those_of_the_run_that_was_never_cut(
    tmp_path: Path,
) -> None:
    sky = orbiting_constellation()
    whole = prepared(single_pass_scenario(duration_s=30.0), constellation=sky)
    cut = prepared(single_pass_scenario(duration_s=30.0), constellation=sky)
    cut.step_until(10.03)
    path = tmp_path / "cut.json"
    _, sha256 = cut.save_checkpoint(path)

    resumed = ReferenceDiscreteEventAdapter()
    resumed.load_checkpoint(path, sha256)
    resumed.prepare(
        compile_satellite_plan(single_pass_scenario(duration_s=30.0), constellation=sky), {}, 42
    )
    resumed.step_until(30.0)
    whole.step_until(30.0)

    def samples(adapter: ReferenceDiscreteEventAdapter, *, after: float) -> list[tuple[Any, ...]]:
        return [
            (event.sim_time_s, event.payload["elevation_deg"], event.payload["slant_range_m"])
            for event in satellite_events(adapter)
            if event.sim_time_s > after
        ]

    assert samples(resumed, after=10.0) == samples(whole, after=10.0)
    assert samples(resumed, after=10.0)


# ---------------------------------------------------------------------------
# What a node observes of its satellite
# ---------------------------------------------------------------------------


def satellite_view(adapter: ReferenceDiscreteEventAdapter, node_id: str = "ue") -> dict[str, Any]:
    extra = adapter.snapshot_views([node_target(node_id)])[node_target(node_id)].extra
    return {name: extra[name] for name in SATELLITE_OBSERVABLES}


def test_a_terminal_sees_of_its_satellite_its_elevation_range_delay_doppler_and_visibility() -> (
    None
):
    sky = orbiting_constellation()
    adapter = prepared(single_pass_scenario(duration_s=400.0), constellation=sky)

    at_the_zenith = satellite_view(adapter)

    assert set(at_the_zenith) == set(SATELLITE_OBSERVABLES)
    for values in at_the_zenith.values():
        assert list(values) == ["sat-1"]
    assert at_the_zenith["satellite_elevation_deg"]["sat-1"] == pytest.approx(90.0, abs=1e-6)
    assert at_the_zenith["satellite_slant_range_m"]["sat-1"] == pytest.approx(
        ALTITUDE_M - 1.5, abs=1.0
    )
    assert at_the_zenith["satellite_one_way_delay_s"]["sat-1"] == pytest.approx(
        float(one_way_delay_s(ALTITUDE_M - 1.5)), rel=1e-9
    )
    assert at_the_zenith["satellite_carrier_doppler_shift_hz"]["sat-1"] == pytest.approx(
        0.0, abs=1.0
    )
    assert at_the_zenith["satellite_visible"]["sat-1"] is True

    adapter.step_until(150.0)
    seen = satellite_view(adapter)
    geometry = link_geometry(satellite_state(sky.shells[0], 0, 0, 150.0), *PARK)

    assert 0.0 < seen["satellite_elevation_deg"]["sat-1"] < 90.0
    # The engine measures from where the terminal stands, a metre and a half up; the mathematics
    # of orbits from the place itself on the ground.
    assert seen["satellite_elevation_deg"]["sat-1"] == pytest.approx(
        geometry.elevation_deg, abs=1e-3
    )
    assert seen["satellite_slant_range_m"]["sat-1"] == pytest.approx(
        geometry.slant_range_m, rel=1e-6
    )
    assert seen["satellite_one_way_delay_s"]["sat-1"] == pytest.approx(
        float(one_way_delay_s(geometry.slant_range_m)), rel=1e-6
    )
    # The satellite has passed over and the range opens: the shift is negative, and it is the
    # shift of the terminal's own carrier on the link.
    assert seen["satellite_carrier_doppler_shift_hz"]["sat-1"] == pytest.approx(
        float(carrier_doppler_shift_hz(geometry.range_rate_mps, S_BAND[0])), rel=1e-6
    )
    assert seen["satellite_carrier_doppler_shift_hz"]["sat-1"] < 0.0
    assert seen["satellite_visible"]["sat-1"] is True


def test_a_satellite_below_the_mask_of_the_constellation_is_not_visible_and_is_still_observed() -> (
    None
):
    """The curves of a pass run from before the rise to after the setting: a satellite the
    terminal cannot use is still observed, and marked as not visible."""
    adapter = prepared(single_pass_scenario(duration_s=400.0))
    adapter.step_until(450.0)

    seen = satellite_view(adapter)

    assert seen["satellite_elevation_deg"]["sat-1"] < 0.0
    assert seen["satellite_visible"]["sat-1"] is False
    assert seen["satellite_carrier_doppler_shift_hz"]["sat-1"] < 0.0


def test_the_mask_of_the_constellation_decides_what_is_visible() -> None:
    """A constellation that sees down to the horizon calls the same satellite visible that one
    with the mask of 3GPP does not."""
    low = orbiting_constellation(phase_offset_deg=50.0).model_copy(
        update={"min_elevation_deg": 0.0}
    )
    strict = low.model_copy(update={"min_elevation_deg": 45.0})
    spec = single_pass_scenario(duration_s=10.0)

    lenient_view = satellite_view(prepared(spec, constellation=low))
    strict_view = satellite_view(prepared(spec, constellation=strict))

    elevation = lenient_view["satellite_elevation_deg"]["sat-1"]
    assert 0.0 < elevation < 10.0
    assert lenient_view["satellite_visible"]["sat-1"] is True
    assert strict_view["satellite_visible"]["sat-1"] is False


def test_a_node_linked_to_no_satellite_observes_none_and_a_satellite_observes_no_satellite() -> (
    None
):
    builder = ScenarioBuilder("lonely", duration_s=1.0)
    builder.with_profiles(profile("terminal", NodeRole.TERMINAL, interface("rf0", S_BAND)))
    builder.with_node("ue", "terminal")
    lonely = builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})

    view = prepared(lonely).snapshot_views([node_target("ue")])[node_target("ue")].extra

    assert not any(name in view for name in SATELLITE_OBSERVABLES)
    sat_view = prepared(single_pass_scenario()).snapshot_views([node_target("sat-1")])
    assert not any(name in sat_view[node_target("sat-1")].extra for name in SATELLITE_OBSERVABLES)


def test_the_doppler_spread_of_fast_fading_a_view_carries_is_untouched_by_a_satellite() -> None:
    """``neighbor_doppler_hz`` is the unsigned Doppler Spread of fast fading, of the stations a
    node hears; a satellite is not a station and adds nothing to it (Q31)."""
    from test_engine_ref_twin.support import two_cell_scenario

    adapter = prepared(two_cell_scenario(policy=False, traffic=False))

    before = adapter.snapshot_views([node_target("ue")])[node_target("ue")].extra

    satellite = prepared(single_pass_scenario())
    after = satellite.snapshot_views([node_target("ue")])[node_target("ue")].extra

    assert "neighbor_doppler_hz" in before
    assert after["neighbor_doppler_hz"] == {}


# ---------------------------------------------------------------------------
# Traced against time
# ---------------------------------------------------------------------------


def test_the_geometry_of_a_pass_is_traced_against_the_time_at_every_refresh_of_the_coupling() -> (
    None
):
    adapter = prepared(single_pass_scenario(duration_s=3.0))
    adapter.step_until(3.0)

    traced = satellite_events(adapter)

    times = [event.sim_time_s for event in traced]
    assert [round(time_s, 6) for time_s in times[:30]] == [
        round(index * REFRESH_S, 6) for index in range(30)
    ]
    assert len(times) in (30, 31)  # the last instant is reached to within a rounding of the sum
    assert {event.target_id for event in traced} == {"node:ue"}
    first, last = traced[0].payload, traced[-1].payload
    assert first["satellite_node_id"] == "sat-1"
    assert first["elevation_deg"] == pytest.approx(90.0, abs=1e-6)
    assert first["visible"] is True
    assert first["slant_range_m"] == pytest.approx(ALTITUDE_M - 1.5, abs=1.0)
    assert first["one_way_delay_s"] == pytest.approx(
        first["slant_range_m"] / 299_792_458.0, rel=1e-12
    )
    assert first["carrier_doppler_shift_hz"] == pytest.approx(0.0, abs=1.0)
    assert last["elevation_deg"] < first["elevation_deg"]
    assert last["carrier_doppler_shift_hz"] < first["carrier_doppler_shift_hz"]
    assert set(first) == {
        "satellite_node_id",
        "elevation_deg",
        "azimuth_deg",
        "slant_range_m",
        "range_rate_mps",
        "one_way_delay_s",
        "carrier_doppler_shift_hz",
        "visible",
        # The beams (Q51): the power received on the downlink and the beam the node stands in.
        "rx_power_dbm",
        "beam_index",
    }


def test_a_scenario_on_the_ground_traces_no_satellite_geometry() -> None:
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(compile_plan(single_link_scenario()), {}, 42)
    adapter.step_until(1.0)

    assert satellite_events(adapter) == []


def test_the_satellite_refreshes_the_coupling_as_it_moves() -> None:
    """A satellite is a node that moves: the engine rebuilds the coupling graph on its period."""
    adapter = prepared(single_pass_scenario(duration_s=1.0))
    adapter.step_until(1.0)

    refreshes = [
        event
        for event in adapter.collect_trace_events()
        if event.event_kind == "interference_graph_recomputed"
    ]

    assert len(refreshes) >= 9


# ---------------------------------------------------------------------------
# A Control Policy Plugin reads them; the run names its constellation
# ---------------------------------------------------------------------------


SATELLITE_POLICY = control_manifest(
    "satellite.reader",
    stage="sensing",
    requires_observables=SATELLITE_OBSERVABLES,
)


@dataclass
class SatelliteReaderPolicy:
    """A ``Control Policy Plugin`` that reads the satellite observables of every view it is given
    and decides nothing: what it read is kept in the state it returns."""

    reads: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        for target_id, view in sorted(target_views.items()):
            self.reads.setdefault(target_id, []).append(
                {
                    "sim_time_s": sim_time_s,
                    **{name: view.extra.get(name) for name in SATELLITE_OBSERVABLES},
                }
            )
        return {}, {}, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        return {}


def reading_scenario() -> ScenarioSpec:
    """The single pass with a control policy bound over every node, polled twice a second."""
    builder = ScenarioBuilder("read-satellites", duration_s=2.0)
    builder.with_propagation("prop.log_distance.v1", exponent=3.0)
    builder.with_profiles(
        profile("terminal", NodeRole.TERMINAL, interface("rf0", S_BAND)),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            interface("service", S_BAND),
            mobility="mob.orbit.v1",
        ),
    )
    builder.with_node("ue", "terminal", position=(0.0, 0.0, 1.5))
    builder.nodes["sat-1"] = satellite_node()
    builder.with_link("ue", "rf0", "sat-1", "service", link_id="service-up", role=LinkRole.SERVICE)
    builder.with_control_plugin(
        "reader",
        SATELLITE_POLICY,
        trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=500.0),
    )
    return builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})


def test_a_control_policy_may_require_and_read_the_satellite_observables() -> None:
    """The compiler accepts a policy that requires the five observables — the manifest declares
    them — and the views the policy is given carry them, at every decision instant."""
    sky = orbiting_constellation()
    plugins = {(SATELLITE_POLICY.plugin_id, SATELLITE_POLICY.version): SATELLITE_POLICY}
    plan = compile_scenario(
        reading_scenario(),
        reference_capability_manifest(),
        plugins=plugins,
        constellations={(sky.constellation_id, sky.version): sky},
    )
    reader = SatelliteReaderPolicy()
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, 42)
    bridge = TickBatchedControlBridge(
        plan, plugins, plugins={("satellite.reader", "1.0.0"): reader}
    )

    advance(adapter, 2.0, bridge, should_stop=lambda: None)
    bridge.close()

    reads = reader.reads[node_target("ue")]
    assert [read["sim_time_s"] for read in reads] == [0.0, 0.5, 1.0, 1.5]
    at_the_zenith, _, _, after = reads
    assert at_the_zenith["satellite_elevation_deg"] == {"sat-1": pytest.approx(90.0, abs=1e-6)}
    assert at_the_zenith["satellite_visible"] == {"sat-1": True}
    # Near the zenith the elevation falls fast: a tenth of a degree of the way along the orbit
    # is a degree and a half of elevation from a place on the ground.
    assert (
        85.0
        < after["satellite_elevation_deg"]["sat-1"]
        < at_the_zenith["satellite_elevation_deg"]["sat-1"]
    )
    assert after["satellite_carrier_doppler_shift_hz"]["sat-1"] < 0.0
    assert (
        after["satellite_one_way_delay_s"]["sat-1"]
        > at_the_zenith["satellite_one_way_delay_s"]["sat-1"]
    )


def test_a_policy_that_requires_an_observable_the_manifest_does_not_have_is_refused() -> None:
    from wsim.contracts import PluginBinding
    from wsim.contracts.enums import TriggerKind

    greedy = control_manifest(
        "satellite.greedy", stage="sensing", requires_observables=("satellite_range_km",)
    )
    spec = single_pass_scenario().model_copy(
        update={
            "plugin_bindings": {
                "greedy": PluginBinding(
                    instance_id="greedy",
                    plugin_id=greedy.plugin_id,
                    plugin_version=greedy.version,
                    trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=500.0),
                )
            }
        }
    )
    plugins = {(greedy.plugin_id, greedy.version): greedy}

    with pytest.raises(Exception, match="satellite_range_km"):
        compile_satellite_plan(spec, plugins=plugins)


def test_a_run_names_its_constellation_on_its_manifest_and_a_ground_run_writes_none(
    tmp_path: Path,
) -> None:
    sky = orbiting_constellation()
    with SqliteArtifactStore(tmp_path / "authority") as store:
        plan = store_plan(
            compile_scenario(
                single_pass_scenario(duration_s=1.0),
                reference_capability_manifest(),
                constellations={(sky.constellation_id, sky.version): sky},
            ),
            store,
        )
        manifest = run_simulation(plan, ReferenceDiscreteEventAdapter(), store)
        on_the_ground = run_simulation(
            store_plan(compile_plan(single_link_scenario()), store),
            ReferenceDiscreteEventAdapter(),
            store,
        )

    assert manifest.constellation_ref == TEST_CONSTELLATION_REF
    assert manifest.runner_state.value == "succeeded"
    assert on_the_ground.constellation_ref is None
    assert "constellation_ref" not in on_the_ground.model_dump(mode="json")
