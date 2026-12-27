"""The park whose stations grant its uplink, with a satellite over it: both lines in one engine.

The appearance line built the uplink a ``Base Station`` grants its terminals (``mac.ul_grant.v1``)
and the park of 滨江科创园 that runs on it; the satellite line built the ``Satellite Node``, the
delay of propagation and the ``Transparent Payload`` (ADR-0015). This is the two in one scenario.
The park is taken exactly as it ships — five stations granting the uplink of 200 terminals to a
core, the terminals handed from station to station by the engine's A3 policy — and beside it a
terminal reaches a ``Feeder Station`` through one satellite that stands over the park when the run
begins. Nothing of the park is changed to make room for the satellite.

The scenario names a ``Constellation``, so every link of the park carries its delay of propagation
too, as ADR-0015 decides for a satellite scenario (Q30): a reception begins where its signal
arrives, and a grant is judged at the station when it gets there. The park's grants are planned,
sent and judged under that rule here. At the scale of the park the delay of a link is a few
microseconds against a slot of 5 ms, which is why the owner kept the ground as it was (Q30); so
the park under the satellite is held to what the park on the ground measures, over the same
seconds: the same packets delivered, flow for flow, and the same blocks granted, station for
station. What differs is the time on every record, which is the arrival of its signal.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from test_engine_and_golden_phy.support import ScenarioBuilder, interface, profile, store_plan

from presets_examples.venues import build_campus_binjiang_scenario
from test_satellite.support import (
    KA_BAND,
    TEST_CONSTELLATION_REF,
    orbiting_constellation,
    satellite_node,
)
from wsim.compiler import compile_scenario
from wsim.contracts import (
    Constellation,
    EnvironmentSpec,
    FailureReasonCode,
    HeterogeneousNodeSpec,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeRole,
    PacketEventRecord,
    RunManifest,
    ScenarioSpec,
    TrafficFlowSpec,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.runtime import TickBatchedControlBridge, run_simulation
from wsim.scheduler.official import official_plugins
from wsim.store import SqliteArtifactStore
from wsim.twin.replay import RunTraces, aggregate_run, read_run_traces

#: How long each run lasts, in seconds of virtual time. The park is run for a few seconds of
#: virtual time in the suite's own run, as its own tests do; the satellite stands at the zenith
#: of the park when the run begins and is still high over it when the run ends.
DURATION_S = 2.0

SATELLITE_TERMINAL_ID = "sat-ue"
FEEDER_ID = "feeder"
SATELLITE_ID = "sat-1"
SATELLITE_FLOW_ID = "satellite-uplink"
SATELLITE_PPS = 10.0

#: The park's stations are ``bs-0`` to ``bs-4`` and the core is ``core``.
STATION_PREFIX = "bs-"
CORE_ID = "core"

#: The radios of the satellite's path are those of the second scenario of the satellite line
#: (``scenarios_examples/leo_bent_pipe.yaml``), whose budget is measured and written down: a VSAT
#: at the terminal — 35 dBi pointed at the zenith, 33 dBm over 250 MHz in Ku band — a dish of
#: 45 dBi at the feeder station in Ka band, and a satellite that transmits at 40 dBm. With
#: isotropic antennas the path over 550 km does not close.
KU_SERVICE_BAND = (12e9, 250e6)
VSAT = {
    "max_gain_db": 35.0,
    "beamwidth_3db_deg": 3.0,
    "front_to_back_db": 30.0,
    "pointing_el_deg": 90.0,
}
FEEDER_DISH = {
    "max_gain_db": 45.0,
    "beamwidth_3db_deg": 10.0,
    "front_to_back_db": 30.0,
    "pointing_el_deg": 90.0,
}


def sky_over_the_park() -> Constellation:
    """The satellite tests' constellation — one satellite that stands at the zenith of the park
    when the simulation begins — serving in Ku band, the band of the path's service link."""
    return orbiting_constellation().model_copy(update={"service_band": "Ku"})


def park_under_a_satellite(*, duration_s: float = DURATION_S) -> ScenarioSpec:
    """The park as it ships at its default ``Load Level``, with a satellite's path beside it.

    ``sat-ue`` is a terminal of the park that reaches the ``Feeder Station`` ``feeder`` through the
    ``Transparent Payload`` of ``sat-1``, by a ``Service Link`` in Ku band and a ``Feeder Link`` in
    Ka band. The terminal transmits in slot 0 of a 10 ms frame. The channel is the one of TR 38.811,
    which keeps a log-distance model for the links between two nodes on the ground, at the park's
    own exponent.
    """
    park = build_campus_binjiang_scenario()
    slot = {"frame_duration_s": 0.01, "slots_per_frame": 10, "max_tx_attempts": 1}
    profiles = {
        **park.node_profiles,
        "ntn-terminal": profile(
            "ntn-terminal",
            NodeRole.TERMINAL,
            interface(
                "rf0",
                KU_SERVICE_BAND,
                tx_power_dbm=33.0,
                stack_params={**slot, "tx_slots": [0]},
                antenna="ant.directional.v1",
                antenna_params=VSAT,
            ),
        ),
        "feeder-station": profile(
            "feeder-station",
            NodeRole.GATEWAY,
            interface(
                "rf0",
                KA_BAND,
                tx_power_dbm=30.0,
                stack_params={**slot, "tx_slots": [5]},
                antenna="ant.directional.v1",
                antenna_params=FEEDER_DISH,
            ),
        ),
        "satellite": profile(
            "satellite",
            NodeRole.SATELLITE,
            interface("service", KU_SERVICE_BAND, tx_power_dbm=40.0, stack_params=slot),
            interface("feeder", KA_BAND, tx_power_dbm=40.0, stack_params=slot),
            mobility="mob.orbit.v1",
        ),
    }
    nodes = {
        **park.nodes,
        SATELLITE_TERMINAL_ID: HeterogeneousNodeSpec(
            node_id=SATELLITE_TERMINAL_ID,
            profile_id="ntn-terminal",
            position_m=(120.0, -80.0, 1.5),
        ),
        FEEDER_ID: HeterogeneousNodeSpec(
            node_id=FEEDER_ID, profile_id="feeder-station", position_m=(0.0, 0.0, 20.0)
        ),
        SATELLITE_ID: satellite_node(),
    }
    links = {
        **park.logical_links,
        "service-up": LogicalLinkSpec(
            link_id="service-up",
            src_node_id=SATELLITE_TERMINAL_ID,
            src_interface_id="rf0",
            dst_node_id=SATELLITE_ID,
            dst_interface_id="service",
            link_role=LinkRole.SERVICE,
        ),
        "service-down": LogicalLinkSpec(
            link_id="service-down",
            src_node_id=SATELLITE_ID,
            src_interface_id="service",
            dst_node_id=SATELLITE_TERMINAL_ID,
            dst_interface_id="rf0",
            link_role=LinkRole.SERVICE,
        ),
        "feeder-up": LogicalLinkSpec(
            link_id="feeder-up",
            src_node_id=FEEDER_ID,
            src_interface_id="rf0",
            dst_node_id=SATELLITE_ID,
            dst_interface_id="feeder",
            link_role=LinkRole.FEEDER,
        ),
        "feeder-down": LogicalLinkSpec(
            link_id="feeder-down",
            src_node_id=SATELLITE_ID,
            src_interface_id="feeder",
            dst_node_id=FEEDER_ID,
            dst_interface_id="rf0",
            link_role=LinkRole.FEEDER,
        ),
    }
    flows = {
        **park.traffic_flows,
        SATELLITE_FLOW_ID: TrafficFlowSpec(
            flow_id=SATELLITE_FLOW_ID,
            src_node_id=SATELLITE_TERMINAL_ID,
            dst_node_id=FEEDER_ID,
            model=ModelSpecRef(
                type="traffic.cbr.v1", version="1.0.0", params={"rate_pps": SATELLITE_PPS}
            ),
            start_s=0.0,
            stop_s=duration_s,
            packet_size_bytes=64,
            mcs=0,
        ),
    }
    return park.model_copy(
        update={
            "scenario_id": "park-under-a-satellite",
            "duration_s": duration_s,
            "environment": EnvironmentSpec(
                propagation=ModelSpecRef(
                    type="prop.ntn_38_811.v1",
                    version="1.0.0",
                    params={
                        "terrestrial_exponent": park.environment.propagation.params["exponent"]
                    },
                )
            ),
            "node_profiles": profiles,
            "nodes": nodes,
            "logical_links": links,
            "traffic_flows": flows,
            "constellation_ref": TEST_CONSTELLATION_REF,
        }
    )


@dataclass(frozen=True)
class ParkRun:
    """One run of the park: its manifest and the traces it archived."""

    manifest: RunManifest
    traces: RunTraces

    def delivered_per_flow(self) -> dict[str, int]:
        """How many packets of each of the park's 200 flows reached the core end to end."""
        return dict(
            Counter(
                record.lineage.flow_id
                for record in park_records(self)
                if record.delivered_e2e and record.dst_node_id == CORE_ID
            )
        )

    def blocks_granted_per_station(self) -> dict[str, int]:
        """The blocks each of the park's five stations granted over the run."""
        return {
            station.node_id: station.prb_granted
            for station in aggregate_run(self.traces, window_ms=100).resources()
            if station.node_id.startswith(STATION_PREFIX)
        }

    def offered(self) -> int:
        """How many packets the park's terminals generated over the run."""
        return sum(
            event.event_kind == "packet_generated"
            and event.target_id != f"node:{SATELLITE_TERMINAL_ID}"
            for event in self.traces.events
        )


def park_records(run: ParkRun) -> list[PacketEventRecord]:
    """The records of the park's own 200 flows, in the order the run wrote them: those of the
    satellite's terminal are left out."""
    return [
        record
        for record in run.traces.records
        if record.lineage.flow_id.endswith("-up") and record.lineage.flow_id != SATELLITE_FLOW_ID
    ]


def run_park(spec: ScenarioSpec, store_root: Path, *, sky: Constellation | None = None) -> ParkRun:
    """Compile ``spec`` and run it once to its end under the park's handover policy, with the
    constellation ``sky`` when the scenario names one; return what the run archived."""
    catalog = official_plugins()
    constellations = {} if sky is None else {(sky.constellation_id, sky.version): sky}
    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        plugins=catalog.manifests,
        constellations=constellations,
    )
    bridge = TickBatchedControlBridge(
        plan, catalog.manifests, plugins=dict(catalog.control_plugins)
    )
    with SqliteArtifactStore(store_root) as store:
        stored = store_plan(plan, store)
        try:
            manifest = run_simulation(
                stored, ReferenceDiscreteEventAdapter(), store, control_hook=bridge
            )
        finally:
            bridge.close()
        return ParkRun(manifest, read_run_traces(manifest, store))


@pytest.fixture(scope="module")
def on_the_ground(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ParkRun]:
    """The park as it ships, on the ground, for the same seconds."""
    yield run_park(
        build_campus_binjiang_scenario().model_copy(update={"duration_s": DURATION_S}),
        tmp_path_factory.mktemp("park-ground-store") / "authority",
    )


@pytest.fixture(scope="module")
def under_the_satellite(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ParkRun]:
    """The park with the satellite's path beside it, for the same seconds."""
    yield run_park(
        park_under_a_satellite(),
        tmp_path_factory.mktemp("park-sky-store") / "authority",
        sky=sky_over_the_park(),
    )


def test_the_park_and_the_satellite_compile_into_one_plan() -> None:
    """One compilation checks what both lines require of a scenario: the MAC by which a station
    grants its uplink is mounted at both ends of every link of the park, and the ``Satellite
    Node`` claims a satellite of the ``Constellation`` the scenario names."""
    spec = park_under_a_satellite()
    catalog = official_plugins()
    sky = sky_over_the_park()

    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        plugins=catalog.manifests,
        constellations={(sky.constellation_id, sky.version): sky},
    )

    mounted = {slot.type for slot in ScenarioBuilder.model_slots(plan.expanded_scenario)}
    assert {"mac.ul_grant.v1", "mob.orbit.v1"} <= mounted
    assert plan.expanded_scenario.environment.propagation.type == "prop.ntn_38_811.v1"
    stations = [node for node in spec.nodes.values() if node.node_id.startswith(STATION_PREFIX)]
    assert len(stations) == 5
    for station in stations:
        access = spec.node_profiles[station.profile_id].interfaces[0]
        assert access.protocol_stack.type == "mac.ul_grant.v1"
    assert spec.nodes[SATELLITE_ID].orbit is not None


def test_the_park_s_stations_keep_granting_their_uplink_under_the_satellite(
    under_the_satellite: ParkRun,
) -> None:
    """The five stations grant the uplink of their terminals as they do on the ground: their
    grants are traced, each with blocks granted and blocks to spare at this ``Load Level``, and
    the packets they are granted are delivered to the core end to end."""
    traces = under_the_satellite.traces
    grants = [event for event in traces.events if event.event_kind == "prb_allocation"]
    uplink = [event for event in grants if event.payload["link_direction"] == "uplink"]

    assert under_the_satellite.manifest.runner_state.value == "succeeded"
    assert uplink
    granting_stations = {event.target_id for event in grants}
    assert len(granting_stations) == 5
    assert all(
        target.startswith("iface:") and STATION_PREFIX in target for target in granting_stations
    )
    # A grant carries one packet of the park on at most the blocks a packet takes at MCS 0.
    assert all(0 < event.payload["prb_count"] <= 50 for event in uplink)
    # Within capacity, the default level, no station is granted a quarter of its blocks.
    for station in aggregate_run(traces, window_ms=100).resources():
        if station.node_id.startswith(STATION_PREFIX):
            assert 0.0 < station.resource_utilisation < 0.25, station.node_id


def test_the_satellite_carries_its_terminal_s_packets_beside_the_park(
    under_the_satellite: ParkRun,
) -> None:
    """The satellite serves the park while it stands over it: the packets of its terminal arrive
    at the feeder station, dated by their arrival after the delay of both legs, and the geometry
    of the link is traced."""
    traces = under_the_satellite.traces
    sent = [record for record in traces.records if record.lineage.flow_id == SATELLITE_FLOW_ID]
    delivered = [record for record in sent if record.delivered_e2e]

    assert delivered
    assert {record.dst_node_id for record in delivered} == {FEEDER_ID}
    # The geometry a run traces is that of the nodes a ``Service Link`` joins to a satellite: a
    # ``Feeder Station``, joined by a ``Feeder Link`` alone, is not observed (ADR-0015, "The beams,
    # the handover between satellites and the measures"). The terminal and the feeder station both
    # stand under the satellite at the zenith of the park, so the one-way delay of the terminal's
    # service link is the feeder leg's to within a microsecond.
    geometry = [
        event
        for event in traces.events
        if event.event_kind == "satellite_geometry"
        and event.target_id == f"node:{SATELLITE_TERMINAL_ID}"
    ]
    assert geometry and geometry[0].payload["visible"] is True
    # A packet is dated by its arrival at the feeder station: after the signal has crossed the
    # service link and the feeder link, and within a frame of the terminal's first slot.
    one_way_s = geometry[0].payload["one_way_delay_s"]
    assert 2.0 * one_way_s < delivered[0].sim_time_s < 2.0 * one_way_s + 0.01
    arrivals = [event for event in traces.events if event.event_kind == "signal_arrived"]
    assert any(event.payload["delay_s"] > 2.0 * one_way_s * 0.99 for event in arrivals)


def test_the_satellite_re_dates_the_park_and_changes_nothing_it_measures(
    on_the_ground: ParkRun, under_the_satellite: ParkRun
) -> None:
    """Every link of the park carries its delay of propagation under the satellite, so a packet of
    the park is recorded when its signal arrives, a few microseconds after the end of its airtime.
    At the scale of the park that is nothing against a slot of 5 ms (Q30): the same packets of the
    park's 200 flows reach the core, and each station grants the same blocks as on the ground."""
    shifts = [
        sky.sim_time_s - ground.sim_time_s
        for ground, sky in zip(
            park_records(on_the_ground), park_records(under_the_satellite), strict=True
        )
        if (ground.lineage.flow_packet_id, ground.lineage.hop_id)
        == (sky.lineage.flow_packet_id, sky.lineage.hop_id)
    ]
    assert len(shifts) > 0.9 * len(park_records(on_the_ground))
    assert all(0.0 <= shift < 1e-3 for shift in shifts)

    delivered_on_the_ground = on_the_ground.delivered_per_flow()
    assert delivered_on_the_ground == under_the_satellite.delivered_per_flow()
    # Within capacity nearly everything the park offered reached the core, on the ground and so
    # under the satellite; a packet that failed at its station is sent again.
    offered = on_the_ground.offered()
    assert offered > 1000
    assert sum(delivered_on_the_ground.values()) >= 0.9 * offered
    blocks_on_the_ground = on_the_ground.blocks_granted_per_station()
    assert blocks_on_the_ground == under_the_satellite.blocks_granted_per_station()
    assert len(blocks_on_the_ground) == 5 and sum(blocks_on_the_ground.values()) > 0


def test_nothing_is_stopped_for_want_of_a_route_or_a_station(under_the_satellite: ParkRun) -> None:
    """No packet of the park, and none of the satellite's terminal, is stopped because the engine
    lost its way: a station that grants the uplink under a satellite finds every terminal's packets
    where it left them, and the satellite finds its feeder station."""
    stopped = [
        record
        for record in under_the_satellite.traces.records
        if record.failure_reason
        in (FailureReasonCode.NO_ROUTE, FailureReasonCode.UNREGISTERED, FailureReasonCode.NO_SLOT)
    ]

    assert stopped == []
