"""The measures of a run over a constellation: whether a terminal had service, how its handovers
are counted apart, and its traffic (ADR-0015, "Consequences": "A run over a constellation reports
measures it did not have before: the share of time a terminal has service, the seconds in which it
has none, and the count of its changes of beam and of satellite, kept apart").

Everything is read from the run's results and its event trace, at the public seams. The facts the
tests pin come from the mathematics of orbits and from the layout of the beams, not from the engine:
a terminal has service while the satellite that serves it is in sight of it and one of its beams
holds it, which is when the engine grants it blocks and the terminal receives its power. A satellite
in sight of a terminal whose beams reach elsewhere gives it none, however long it stays visible.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_engine_and_golden_phy.support import (
    ScenarioBuilder,
    compile_plan,
    interface,
    knob_commit,
    node_target,
    profile,
    single_link_scenario,
    store_plan,
)

from test_satellite.support import (
    BENT_PIPE_POWER_DBM,
    NARROW_SERVICE_BAND,
    NTN_PROPAGATION,
    S_BAND,
    TEST_CONSTELLATION_REF,
    beam_index_by_the_orbits,
    feeder_downlink,
    feeder_interface,
    orbiting_constellation,
    satellite_node,
    two_satellite_constellation,
)
from test_satellite.test_satellite_beams import (
    SWEEP_PHASE_DEG,
    TERMINAL_EAST_M,
    sweep_scenario,
)
from test_satellite.test_satellite_beams import prepared as prepared_sweep
from wsim.compiler import compile_scenario
from wsim.contracts import LinkRole, NodeRole
from wsim.contracts.constellation import PARK_LATITUDE_DEG, PARK_LONGITUDE_DEG, Constellation
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.adjudication import PhyConfig
from wsim.engine_ref.orbits import ground_position_m, local_axes, satellite_state
from wsim.engine_ref.orbits import is_visible as satellite_is_visible
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS
from wsim.runtime import run_simulation
from wsim.store import SqliteArtifactStore

PARK = (30.0, 120.0)
MIN_ELEVATION_DEG = 10.0
REFRESH_S = 0.1
#: Where a satellite of the test constellation stands at the start: 13.5° of phase past the park's
#: zenith, about 2° of elevation above the minimum, so that it sets about 25 s in.
SETTING_PHASE_DEG = 30.0 + 13.5
PACKET_BYTES = 64


def setting_time_s(constellation: Constellation, duration_s: float) -> float:
    """When the satellite of ``constellation``'s first shell is last seen from the park at the
    minimum elevation, by the mathematics of orbits, to a tenth of a second."""
    last_seen = 0.0
    for step in range(int(duration_s / REFRESH_S) + 1):
        at_s = step * REFRESH_S
        if satellite_is_visible(
            satellite_state(constellation.shells[0], 0, 0, at_s),
            *PARK,
            min_elevation_deg=MIN_ELEVATION_DEG,
        ):
            last_seen = at_s
    return last_seen


def service_scenario(
    *,
    duration_s: float,
    phase_offset_deg: float = SETTING_PHASE_DEG,
    traffic: bool = False,
) -> Any:
    """One terminal at the park linked to the first satellite of the test constellation, sending
    packets when ``traffic`` is set.

    Without traffic the service link is 550 km long under a loss that grows slowly with distance,
    and nothing is transmitted. With traffic the stream goes on over the satellite's ``Transparent
    Payload`` to a gateway at the park, which is no destination short of that: the channel is the
    channel of TR 38.811 over the narrow service band, at the powers with which the bent pipe
    closes, and the gateway hears the feeder link on a dish
    (:func:`test_satellite.support.feeder_downlink`)."""
    builder = ScenarioBuilder("service", duration_s=duration_s)
    if not traffic:
        # The service link is 550 km long: a loss that grows slowly with distance lets the packets
        # through, so that the measure's traffic is the flow's and not the channel's.
        builder.with_propagation("prop.log_distance.v1", exponent=1.0)
        service = interface("rf0", S_BAND)
        satellite_interfaces: tuple[Any, ...] = (interface("service", S_BAND),)
    else:
        builder.with_propagation(NTN_PROPAGATION)
        service = interface("rf0", NARROW_SERVICE_BAND, tx_power_dbm=BENT_PIPE_POWER_DBM)
        satellite_interfaces = (
            interface("service", NARROW_SERVICE_BAND, tx_power_dbm=BENT_PIPE_POWER_DBM),
            feeder_interface(),
        )
    builder.with_profiles(
        profile("terminal", NodeRole.TERMINAL, service),
        profile("satellite", NodeRole.SATELLITE, *satellite_interfaces, mobility="mob.orbit.v1"),
    )
    builder.with_node("ue", "terminal", position=(0.0, 0.0, 1.5))
    builder.nodes["sat-1"] = satellite_node()
    builder.with_link("ue", "rf0", "sat-1", "service", link_id="service-up", role=LinkRole.SERVICE)
    if traffic:
        builder.with_flow(
            "uplink", "ue", "gw", rate_pps=10.0, packet_size_bytes=PACKET_BYTES, mcs=0
        )
        feeder_downlink(builder)
    spec = builder.build()
    return spec.model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})


def handover_scenario(*, duration_s: float = 4.0) -> Any:
    """One terminal at the park linked to two satellites over it, ``sat-1`` and ``sat-2``, in that
    order, so that ``sat-1`` serves it until a handover names ``sat-2``."""
    builder = ScenarioBuilder("handover", duration_s=duration_s)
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
    builder.with_node("ue", "terminal", position=(0.0, 0.0, 1.5))
    builder.nodes["sat-1"] = satellite_node("sat-1", shell_id="lead")
    builder.nodes["sat-2"] = satellite_node("sat-2", shell_id="zenith")
    builder.with_link("ue", "rf0", "sat-1", "service", link_id="up-1", role=LinkRole.SERVICE)
    builder.with_link("ue", "rf0", "sat-2", "service", link_id="up-2", role=LinkRole.SERVICE)
    spec = builder.build()
    return spec.model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})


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


def record_of(adapter: ReferenceDiscreteEventAdapter, node_id: str) -> Any:
    records = {record.node_id: record for record in adapter.collect_results().terminal_service}
    assert node_id in records, f"the results carry no measure of {node_id}"
    return records[node_id]


def events_of(adapter: ReferenceDiscreteEventAdapter, kind: str) -> list[Any]:
    return [event for event in adapter.collect_trace_events() if event.event_kind == kind]


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


def test_a_terminal_that_has_service_for_part_of_a_run_has_the_rest_in_its_seconds_without() -> (
    None
):
    """The satellite of the sweep stays in sight of the terminal for the whole run of 28 s, but its
    beams pass over the terminal once, from about 1 s to about 24 s in. The terminal has service
    for those seconds — found by the mathematics of orbits and the layout of the beams, and not by
    the engine — and for the rest of the run it has none, though it still sees the satellite: the
    beams are elsewhere, and they carry nothing to the terminal. Its seconds with service and its
    seconds without add up to the run's duration, and its share of service is the first over the
    whole."""
    spec = sweep_scenario()
    constellation = orbiting_constellation(phase_offset_deg=SWEEP_PHASE_DEG)
    adapter = prepared_sweep(spec, constellation)
    east, _, up = local_axes(PARK_LATITUDE_DEG, PARK_LONGITUDE_DEG)
    place = ground_position_m(PARK_LATITUDE_DEG, PARK_LONGITUDE_DEG) + TERMINAL_EAST_M * east
    place = place + 1.5 * up

    adapter.step_until(spec.duration_s)

    record = record_of(adapter, "ue")
    # The engine samples the terminal at every refresh of the coupling, the run's time from each
    # sample to the next being counted as the terminal stood at the sample.
    samples = round(spec.duration_s / REFRESH_S)
    held = [
        step
        for step in range(samples)
        if beam_index_by_the_orbits(constellation, "polar", 0, 0, place, step * REFRESH_S)
        is not None
    ]
    first_s, last_s = held[0] * REFRESH_S, (held[-1] + 1) * REFRESH_S
    assert first_s == pytest.approx(1.0, abs=1.5)
    assert last_s == pytest.approx(24.0, abs=1.5)
    assert held == list(range(held[0], held[-1] + 1))  # one passage of the footprint, no more
    assert record.served_s == pytest.approx(last_s - first_s, abs=REFRESH_S)
    assert record.no_service_s == pytest.approx(spec.duration_s - record.served_s, abs=1e-9)
    assert record.served_s + record.no_service_s == pytest.approx(spec.duration_s, abs=1e-9)
    assert record.service_share == pytest.approx(record.served_s / spec.duration_s, abs=1e-9)
    assert 0.78 < record.service_share < 0.86
    assert adapter.snapshot_views(["node:ue"])["node:ue"].extra["satellite_visible"]["sat-1"]


def test_a_terminal_that_sees_its_satellite_from_outside_every_beam_has_no_service() -> None:
    """The satellite stands 13.5° of phase past the park's zenith, about 1,300 km from the
    terminal: in sight of it for 23 s of a run of 60 s, at and above the minimum elevation. Its
    beams cover about a hundred kilometres about the point beneath it and never reach the terminal,
    which is granted no blocks and receives no power from it. Sight alone is not service: the run
    counts no second of service for the terminal, and the whole run as seconds without."""
    duration_s = 60.0
    constellation = orbiting_constellation(phase_offset_deg=SETTING_PHASE_DEG)
    adapter = prepared(service_scenario(duration_s=duration_s), constellation)
    adapter.step_until(0.0)

    view = adapter.snapshot_views(["node:ue"])["node:ue"].extra
    assert view["satellite_visible"]["sat-1"] is True
    assert "sat-1" not in view["satellite_beam_index"]
    assert "sat-1" not in view["satellite_rx_power_dbm"]

    adapter.step_until(duration_s)

    sets_at_s = setting_time_s(constellation, duration_s)
    assert 20.0 < sets_at_s < 30.0  # about 25 s in sight, by the orbits
    record = record_of(adapter, "ue")
    assert record.served_s == pytest.approx(0.0)
    assert record.no_service_s == pytest.approx(duration_s)
    assert record.service_share == pytest.approx(0.0)


def test_a_terminal_whose_satellite_is_overhead_has_service_the_whole_run() -> None:
    """The satellite passes over the park: the terminal stands under its central beam, and has
    service for the whole of the short run."""
    adapter = prepared(
        service_scenario(duration_s=3.0, phase_offset_deg=30.0), orbiting_constellation()
    )

    adapter.step_until(3.0)

    record = record_of(adapter, "ue")
    assert record.service_share == pytest.approx(1.0)
    assert record.no_service_s == pytest.approx(0.0)
    assert record.served_s == pytest.approx(3.0)


def test_the_run_of_a_scenario_on_the_ground_carries_no_measures_of_service() -> None:
    from test_engine_and_golden_phy.support import single_link_scenario

    adapter = ReferenceDiscreteEventAdapter()
    from wsim.compiler import compile_scenario

    adapter.prepare(
        compile_scenario(single_link_scenario(), reference_capability_manifest()), {}, 42
    )

    adapter.step_until(1.0)

    assert adapter.collect_results().terminal_service == ()


# ---------------------------------------------------------------------------
# The two counts, kept apart
# ---------------------------------------------------------------------------


def test_a_satellite_handover_is_counted_and_traced_apart_from_a_change_of_beam() -> None:
    """The terminal is served by ``sat-1``, the first satellite its links name. A
    ``routing.next_hop`` commit at 1 s names ``sat-2``: that is one ``Satellite Handover``,
    counted, traced with the reason, and not a ``Cell Handover`` between stations nor a change of
    beam."""
    adapter = prepared(handover_scenario(), two_satellite_constellation())

    adapter.step_until(1.5)
    before = adapter.snapshot_views(["node:ue"])["node:ue"].extra
    adapter.apply_knob_commit(
        knob_commit(
            node_target("ue"),
            "routing.next_hop",
            {"dst_node_id": "*", "next_hop_node_id": "sat-2", "reason": "the policy decided"},
            apply_at_s=1.5,
        )
    )
    adapter.step_until(4.0)
    after = adapter.snapshot_views(["node:ue"])["node:ue"].extra

    assert before["serving_satellite_node_id"] == "sat-1"
    assert before["satellite_handover_count"] == 0
    assert after["serving_satellite_node_id"] == "sat-2"
    assert after["satellite_handover_count"] == 1
    assert after["handover_count"] == 0  # no station on the ground changed
    assert after["beam_handover_count"] >= before["beam_handover_count"]
    (event,) = events_of(adapter, "satellite_handover")
    assert event.target_id == "node:ue"
    assert event.sim_time_s == pytest.approx(1.5, abs=0.011)  # at the next frame boundary
    assert event.payload["previous_satellite_node_id"] == "sat-1"
    assert event.payload["target_satellite_node_id"] == "sat-2"
    assert event.payload["reason"] == "the policy decided"
    record = record_of(adapter, "ue")
    assert record.satellite_handover_count == 1
    # Both satellites reached the terminal throughout, in sight and with a beam over it, before
    # and after the handover.
    assert record.service_share == pytest.approx(1.0)


def test_a_change_of_beam_is_counted_on_its_own_and_never_as_a_change_of_satellite() -> None:
    """Under the beams of one satellite the terminal changes beam several times; its count of
    changes of satellite stays at zero."""
    adapter = prepared_sweep(
        sweep_scenario(), orbiting_constellation(phase_offset_deg=SWEEP_PHASE_DEG)
    )

    adapter.step_until(sweep_scenario().duration_s)

    record = record_of(adapter, "ue")
    assert record.beam_handover_count == 4
    assert record.satellite_handover_count == 0


def test_the_first_satellite_a_terminal_comes_to_is_not_a_handover() -> None:
    """A terminal linked to no satellite in sight, handed by a commit to one that is, has had no
    ``Satellite Handover``: it has come to its first satellite. Its seconds without service stop
    at the commit."""
    constellation = two_satellite_constellation()
    adapter = prepared(handover_scenario(), constellation)
    adapter.step_until(0.5)
    adapter.apply_knob_commit(
        knob_commit(
            node_target("ue"),
            "routing.next_hop",
            {"dst_node_id": "*", "next_hop_node_id": None, "reason": "cleared"},
            apply_at_s=0.5,
        )
    )
    adapter.step_until(1.0)

    assert adapter.snapshot_views(["node:ue"])["node:ue"].extra["satellite_handover_count"] == 0


# ---------------------------------------------------------------------------
# Traffic
# ---------------------------------------------------------------------------


def test_the_measure_of_a_terminal_carries_its_throughput_its_delay_and_its_loss() -> None:
    """The terminal sends ten packets a second for 4 s while its satellite stands high over the
    park. The measure counts the packets it sent, those that arrived intact, the share lost, the
    rate at which they arrived and their mean delay; the loss and the delay agree with the run's
    own account of its packets.

    The stream is carried on over the satellite's ``Transparent Payload`` to a gateway at the park,
    and a packet is delivered where it arrives, at the gateway: its delay is measured to that
    arrival, the end of its airtime moved by the delay of the service link and of the feeder link
    together — about 3.7 ms for a satellite at the zenith — and is never less. The run is 4 s and
    not the 10 s it was before the delay of propagation: the satellite travels at 7.6 km/s, the
    pattern of its feeder beams is narrow in Ka band, and the gateway stands in it for about the
    first five seconds of the pass. Before, the stream ended at the satellite, which was in sight
    for the whole of ten seconds, and its delay was the airtime alone."""
    duration_s = 4.0
    adapter = prepared(
        service_scenario(duration_s=duration_s, phase_offset_deg=30.0, traffic=True),
        orbiting_constellation(),
    )

    adapter.step_until(duration_s)

    record = record_of(adapter, "ue")
    results = adapter.collect_results()
    sent = round(10.0 * duration_s)
    assert record.packets_sent == results.metrics_summary.total_e2e_packets_sent == sent
    delivered = results.metrics_summary.total_e2e_packets_delivered
    assert record.packets_delivered == delivered == sent  # the path holds for the whole run
    assert {item.dst_node_id for item in results.packet_records if item.delivered_hop} == {"gw"}
    assert record.loss_ratio == pytest.approx(1.0 - delivered / sent)
    assert record.throughput_bps == pytest.approx(delivered * PACKET_BYTES * 8 / duration_s)
    assert record.mean_delay_ms == pytest.approx(results.metrics_summary.mean_e2e_delay_ms)
    airtime_s = PhyConfig().airtime_s(PACKET_BYTES, 0)
    assert record.mean_delay_ms >= 1000.0 * (airtime_s + 2.0 * 550_000.0 / SPEED_OF_LIGHT_MPS)


# ---------------------------------------------------------------------------
# One seed, one result
# ---------------------------------------------------------------------------


def test_two_runs_with_one_seed_give_the_same_results() -> None:
    def run() -> tuple[Any, list[Any]]:
        adapter = prepared_sweep(
            sweep_scenario(), orbiting_constellation(phase_offset_deg=SWEEP_PHASE_DEG)
        )
        adapter.step_until(sweep_scenario().duration_s)
        return adapter.collect_results(), list(adapter.collect_trace_events())

    first_results, first_events = run()
    again_results, again_events = run()

    assert again_results == first_results
    assert again_events == first_events
    assert first_results.terminal_service[0].beam_handover_count == 4


# ---------------------------------------------------------------------------
# A checkpoint
# ---------------------------------------------------------------------------


def test_a_run_resumed_from_a_checkpoint_keeps_its_measures_of_service(
    tmp_path: Any,
) -> None:
    """A checkpoint taken in the middle of the sweep carries the terminal's beam, its seconds of
    service and its two counts; the resumed run's measures are those of the uninterrupted run,
    and its changes of beam after the checkpoint are counted on top of those before it."""
    from wsim.compiler import compile_scenario

    constellation = orbiting_constellation(phase_offset_deg=SWEEP_PHASE_DEG)
    spec = sweep_scenario()
    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        constellations={(constellation.constellation_id, constellation.version): constellation},
    )

    def fresh() -> ReferenceDiscreteEventAdapter:
        adapter = ReferenceDiscreteEventAdapter()
        adapter.prepare(plan, {}, spec.base_seed)
        return adapter

    whole = fresh()
    whole.step_until(spec.duration_s)
    expected = whole.collect_results().terminal_service

    cut = fresh()
    cut.step_until(9.0)
    path = tmp_path / "cut.json"
    _, digest = cut.save_checkpoint(path)
    before = cut.collect_results().terminal_service
    resumed = ReferenceDiscreteEventAdapter()
    resumed.load_checkpoint(path, digest)
    resumed.prepare(plan, {}, spec.base_seed)
    assert resumed.collect_results().terminal_service == before

    resumed.step_until(spec.duration_s)

    assert resumed.collect_results().terminal_service == expected
    assert expected[0].beam_handover_count == 4
    assert before[0].beam_handover_count < 4
    assert len(events_of(resumed, "beam_handover")) == 4 - before[0].beam_handover_count


def test_a_checkpoint_whose_measures_of_service_are_unsound_is_refused(tmp_path: Any) -> None:
    """A negative count of seconds, or a field the state does not declare, refuses the checkpoint
    as a typed error: the engine is left with no run, as before it was given the checkpoint."""
    import hashlib
    import json

    from wsim.compiler import compile_scenario
    from wsim.contracts import SchemaValidationError

    constellation = orbiting_constellation()
    spec = service_scenario(duration_s=2.0, phase_offset_deg=30.0)
    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        constellations={(constellation.constellation_id, constellation.version): constellation},
    )
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, spec.base_seed)
    adapter.step_until(1.0)
    path = tmp_path / "cut.json"
    adapter.save_checkpoint(path)
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["state"]["satellite_service"]["ue"]["served_s"] == pytest.approx(1.0)

    for unsound in ({"served_s": -1.0}, {"beam_index": 2.5}, {"minutes_of_service": 1}):
        corrupted = tmp_path / "unsound.json"
        table = {**document["state"]["satellite_service"]["ue"], **unsound}
        corrupted.write_text(
            json.dumps(
                {**document, "state": {**document["state"], "satellite_service": {"ue": table}}}
            ),
            encoding="utf-8",
        )
        resumed = ReferenceDiscreteEventAdapter()
        with pytest.raises(SchemaValidationError):
            resumed.load_checkpoint(corrupted, hashlib.sha256(corrupted.read_bytes()).hexdigest())
            resumed.prepare(plan, {}, spec.base_seed)


# ---------------------------------------------------------------------------
# The record of a run
# ---------------------------------------------------------------------------


def test_the_measures_are_kept_in_the_record_of_a_run(tmp_path: Any) -> None:
    """A run made through the runner is archived — its traces and its summary of metrics — and its
    result is read back from the store, not from the engine. The measures of each terminal are
    kept on the run's record with the rest. A run on the ground measures no terminal and its record
    is written as it was before the measures existed."""
    constellation = orbiting_constellation(phase_offset_deg=SWEEP_PHASE_DEG)
    with SqliteArtifactStore(tmp_path / "authority") as store:
        plan = store_plan(
            compile_scenario(
                sweep_scenario(),
                reference_capability_manifest(),
                constellations={
                    (constellation.constellation_id, constellation.version): constellation
                },
            ),
            store,
        )
        manifest = run_simulation(plan, ReferenceDiscreteEventAdapter(), store)
        on_the_ground = run_simulation(
            store_plan(compile_plan(single_link_scenario()), store),
            ReferenceDiscreteEventAdapter(),
            store,
        )
        kept = store.get_run_manifest(manifest.run_id).terminal_service

    (record,) = manifest.terminal_service
    assert record.node_id == "ue"
    assert record.beam_handover_count == 4  # as a run read from the engine gives them
    assert record.satellite_handover_count == 0
    assert record.served_s + record.no_service_s == pytest.approx(sweep_scenario().duration_s)
    assert kept == manifest.terminal_service
    assert on_the_ground.terminal_service == ()
    assert "terminal_service" not in on_the_ground.model_dump(mode="json")
