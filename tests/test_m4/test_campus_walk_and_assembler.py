"""M4-T04 — a scene on the uplink a station grants, and a TDMA slot that holds a packet.

Two builders are held here. :func:`~wsim.scene_builders.scene_assembler.assemble_scene` types
every node, keeps a slot of its TDMA frame long enough for one packet however many nodes there
are, and runs on ``mac.ul_grant.v1`` where the caller asks for it. The walking campus of the
reference page 课题四 (:mod:`presets_examples.venues.campus_walk`) gets the page's network on that
granted uplink beside the scene the platform ships, which is left as it is. Every scene is
compiled by the real compiler, run on the real reference engine, and its blocks are read by the
real replay. Nothing stands in for any of them.

A station that grants the uplink divides each slot of 1 ms into 50 ``Physical Resource Blocks``. A
packet takes the share of a slot its airtime is: 36 blocks for the 64 bytes at MCS 0 of an assembled
scene, so one such packet fits in a slot, and 20 for the 100 bytes at MCS 2 of the walking campus,
so two of them do.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from plugins_examples.handover_a3 import HandoverA3Policy, handover_a3_manifest
from presets_examples.venues import campus_walk as walk
from wsim.cli.common import load_scenario
from wsim.compiler import compile_scenario, load_preset_file, validate_against_schema
from wsim.compiler.presets import expand_presets
from wsim.contracts import (
    BuildPlan,
    ChannelAuthorityMode,
    ConfidenceLevel,
    MaterializedIrKind,
    ModelSpecRef,
    NodeRole,
    PacketEventRecord,
    PrbAllocationEntry,
    RunManifest,
    ScenarioSpec,
    SchemaValidationError,
    SimulationRunOutput,
    SiteBoundaryConfig,
    TwinSceneBundle,
    TwinVenue,
    VenueKind,
    VenueRoute,
    sha256_canonical,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.adjudication import PhyConfig
from wsim.engine_ref.capability import UL_GRANT_MAC, UL_GRANT_SCHEDULERS
from wsim.engine_ref.primitives import (
    UL_GRANT_SCHEDULER,
    UL_GRANT_SLOT_S,
    UL_GRANT_TOTAL_PRBS,
)
from wsim.materializer import MaterializationRunner
from wsim.runtime import TickBatchedControlBridge, run_simulation
from wsim.scene_builders.scene_assembler import (
    MAX_GATEWAYS,
    MAX_TERMINALS,
    SUPPORTED_TEMPLATES,
    TemplateName,
    assemble_scene,
)
from wsim.scheduler.official import official_plugins
from wsim.store import SqliteArtifactStore
from wsim.twin.replay import (
    DEFAULT_WINDOW_MS,
    AggregatedRun,
    aggregate_run,
    read_run_traces,
)

ROOT = Path(__file__).resolve().parents[2]
BUNDLE_FILE = ROOT / "presets_examples" / "campus_walk.yaml"
EXAMPLE_FILE = ROOT / "scenarios_examples" / "campus_walk.yaml"

POLICY = handover_a3_manifest()
POLICY_KEY = (POLICY.plugin_id, POLICY.version)

#: The MAC by which a station grants the uplinks of its terminals, and the orders it grants in.
GRANT_MAC = "mac.ul_grant.v1"
GRANT_SCHEDULERS = ("rr", "pf")
#: How long a backlogged scene runs: four hundred slots and four fifths of the next. A station
#: plans a slot at the instant the run would end on were this a whole number of slots, and the
#: packet it grants there is still on the air; this far past the last grant, none is.
BACKLOGGED_S = 0.4008
#: A slot of the granted uplink and the blocks it is divided into.
SLOT_S = 0.001
TOTAL_PRBS = 50
#: How much of the walking campus runs in the clear of its building, before the pedestrian
#: reaches it: three seconds and four fifths of a millisecond more. Four packets are created at
#: the mark of three seconds, and the slot that opens there grants one of them, which is off
#: the air before the run ends; no slot opens at the run's last instant, so none is in flight.
CLEAR_S = 3.0008
#: What the station of the clear walk is granted and carries, counted by hand: 2,100 packets
#: are offered before the mark and one more is granted after it, of 100 bytes in 20 blocks each.
CLEAR_PACKETS = 2101
#: The nodes of the walking campus.
STATION, PEDESTRIAN, FIXED = "gnb-01", "pedestrian-a", "terminal-b"
SHIPPED_PROFILES = {
    "cw-base-station",
    "cw-pedestrian",
    "cw-fixed-terminal",
    "cw-pedestrian-first",
    "cw-fixed-second",
}
GRANTED_PROFILES = ("cw-granting-station", "cw-granted-pedestrian", "cw-granted-fixed-terminal")


# -- places, and how a scene is made, compiled, run and read --


def park(**changes: Any) -> TwinVenue:
    """A park of 400 m by 300 m, ninety metres high, with nothing standing in it and no route."""
    fields: dict[str, Any] = dict(
        venue_id="park",
        version="1.0.0",
        name="Park",
        kind=VenueKind.CAMPUS_3D,
        seed=7,
        bounds_m=(0.0, 400.0, 0.0, 300.0, 0.0, 90.0),
    )
    return TwinVenue(**{**fields, **changes})


def office(**changes: Any) -> TwinVenue:
    """An office floor of 60 m by 40 m, four metres high."""
    fields: dict[str, Any] = dict(
        venue_id="office",
        version="1.0.0",
        name="Office",
        kind=VenueKind.INDOOR_LAB,
        seed=1,
        bounds_m=(0.0, 60.0, 0.0, 40.0, 0.0, 4.0),
    )
    return TwinVenue(**{**fields, **changes})


def corridor(**changes: Any) -> TwinVenue:
    """A corridor of 600 m by 60 m with a road along its middle, driven at 40 m/s."""
    fields: dict[str, Any] = dict(
        venue_id="line",
        version="1.0.0",
        name="Line",
        kind=VenueKind.HIGH_SPEED_CORRIDOR,
        seed=3,
        bounds_m=(0.0, 600.0, 0.0, 60.0, 0.0, 20.0),
        routes=(
            VenueRoute(
                route_id="road",
                waypoints_m=((30.0, 30.0, 0.0), (570.0, 30.0, 0.0)),
                default_speed_mps=40.0,
            ),
        ),
    )
    return TwinVenue(**{**fields, **changes})


PLACES: Mapping[str, Callable[[], TwinVenue]] = {
    "campus_grid": park,
    "indoor_office": office,
    "corridor_handover": corridor,
}


def assembled(
    venue: TwinVenue, template: TemplateName = "campus_grid", **asked: Any
) -> TwinSceneBundle:
    return assemble_scene(venue, template=template, bundle_id="scene-1", name="A scene", **asked)


def gateways_of(spec: ScenarioSpec) -> list[str]:
    """The ids of a scene's gateways, in the order its nodes list them."""
    return [
        node_id
        for node_id, node in spec.nodes.items()
        if spec.node_profiles[node.profile_id].role is NodeRole.GATEWAY
    ]


def stack_of(spec: ScenarioSpec, node_id: str) -> ModelSpecRef:
    """The MAC on the first ``Radio Interface`` of the profile ``node_id`` mounts."""
    return spec.node_profiles[spec.nodes[node_id].profile_id].interfaces[0].protocol_stack


def frame_of(spec: ScenarioSpec) -> tuple[float, int]:
    """``(frame_duration_s, slots_per_frame)`` of the first gateway's TDMA frame."""
    params = stack_of(spec, gateways_of(spec)[0]).params
    return float(params["frame_duration_s"]), int(params["slots_per_frame"])


def granting_params(scheduler: str) -> dict[str, Any]:
    """``mac.ul_grant.v1`` as the station that grants the uplink mounts it."""
    return {"scheduler": scheduler, "total_prbs": TOTAL_PRBS, "slot_duration_s": SLOT_S}


def granted_mac(scheduler: str, *, station: bool) -> ModelSpecRef:
    """The granted uplink as a station mounts it, with the cell's slot and blocks, or as a
    terminal does: waiting for the station's grants, it names nothing of its own."""
    return ModelSpecRef(
        type=GRANT_MAC, version="1.0.0", params=granting_params(scheduler) if station else {}
    )


def granted_spec(spec: ScenarioSpec, scheduler: str) -> ScenarioSpec:
    """``spec`` with the granted uplink on the ``Radio Interface`` of every profile it holds, in
    place of the MAC each mounted; everything else is the scenario's own."""
    profiles = {
        profile_id: profile.model_copy(
            update={
                "interfaces": tuple(
                    interface.model_copy(
                        update={
                            "protocol_stack": granted_mac(
                                scheduler, station=profile.role is NodeRole.GATEWAY
                            )
                        }
                    )
                    for interface in profile.interfaces
                )
            }
        )
        for profile_id, profile in spec.node_profiles.items()
    }
    return spec.model_copy(update={"node_profiles": profiles})


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteArtifactStore]:
    """An authoritative store with nothing registered yet."""
    with SqliteArtifactStore(tmp_path / "store") as opened:
        yield opened


class Driven(NamedTuple):
    """A scene run to its end on the reference engine, the handover policy deciding where one is
    bound."""

    output: SimulationRunOutput
    grants: tuple[tuple[str, dict[str, Any]], ...]
    """Every ``prb_allocation`` event with the station that traced it."""
    waiting: int
    """The packets waiting in the queues of every node when the run is over."""


def driven(spec: ScenarioSpec) -> Driven:
    """Run the scene as the runner has it run: the engine is stepped to each instant the plan asks
    the handover policy to decide, and what the policy writes is handed to the engine."""
    plan = compile_scenario(spec, reference_capability_manifest(), plugins={POLICY_KEY: POLICY})
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, spec.base_seed)
    bridge = (
        TickBatchedControlBridge(
            plan, {POLICY_KEY: POLICY}, plugins={POLICY_KEY: HandoverA3Policy()}
        )
        if "handover" in spec.plugin_bindings
        else None
    )
    cursor = 0.0
    try:
        while (
            bridge is not None
            and (instant := bridge.next_decision_time(cursor, spec.duration_s)) is not None
        ):
            adapter.step_until(instant)
            for commit in bridge.execute_decision_point(instant, adapter):
                adapter.apply_knob_commit(commit)
            cursor = instant
        adapter.step_until(spec.duration_s)
        output = adapter.collect_results()
        grants = tuple(
            (event.target_id, event.payload)
            for event in adapter.collect_trace_events()
            if event.event_kind == "prb_allocation"
        )
        waiting = sum(
            view.queue_depth
            for view in adapter.snapshot_views(
                [f"iface:{node_id}:rf0" for node_id in spec.nodes]
            ).values()
        )
    finally:
        if bridge is not None:
            bridge.close()
        adapter.close()
    return Driven(output, grants, waiting)


def tally(run: Driven) -> tuple[int, int, int]:
    """Packets of a run delivered end to end, lost after their last attempt, and still waiting.

    Read at an instant when no grant is on the air: a station may plan a slot at the last instant
    of a run, and the packet it grants there is in flight when the run ends.
    """
    records = run.output.packet_records
    delivered = {
        (record.lineage.flow_id, record.lineage.flow_packet_id)
        for record in records
        if record.delivered_e2e
    }
    lost = {
        (record.lineage.flow_id, record.lineage.flow_packet_id)
        for record in records
        if record.lineage.attempt_id == 4 and not record.delivered_hop
    } - delivered
    return len(delivered), len(lost), run.waiting


def accounted(run: Driven) -> bool:
    """Whether every packet a flow created is delivered, lost after its last attempt, or waiting."""
    return run.output.metrics_summary.total_e2e_packets_sent == sum(tally(run))


def archived(store: SqliteArtifactStore, spec: ScenarioSpec) -> RunManifest:
    """Compile ``spec``, keep its plan in the store and run it through the runner, which archives
    the run's traces beside the plan. Where the scene binds the handover policy the runner is given
    the bridge that has it decide at its instants, as the gateway runs a scene."""
    decides = "handover" in spec.plugin_bindings
    plugins = {POLICY_KEY: POLICY} if decides else {}
    for manifest in plugins.values():
        store.register_plugin(manifest)
    plan = compile_scenario(spec, reference_capability_manifest(), plugins=plugins, store=store)
    store.save_build_plan(plan)
    bridge = (
        TickBatchedControlBridge(plan, plugins, plugins={POLICY_KEY: HandoverA3Policy()})
        if decides
        else None
    )
    return run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge)


def spans_of(run: AggregatedRun, node_id: str, direction: str) -> list[PrbAllocationEntry]:
    """The spans of blocks the replay folds for ``node_id``, sent in ``direction``."""
    return [
        entry
        for _window, entry in run.prb
        if entry.node_id == node_id and entry.link_direction == direction
    ]


def blocks_per_station(
    grants: Iterable[tuple[str, dict[str, Any]]],
) -> dict[tuple[str, int], int]:
    """Blocks granted by each station in each slot, ``(station, slot) -> blocks``."""
    blocks: Counter[tuple[str, int]] = Counter()
    for station, payload in grants:
        blocks[station, int(payload["slot_index"])] += int(payload["prb_count"])
    return dict(blocks)


# -- 1. The frame of a scene that shares its band by TDMA --


@pytest.mark.parametrize(
    ("gateways", "terminals"), [(12, 10), (MAX_GATEWAYS, MAX_TERMINALS)], ids=["22", "96"]
)
def test_every_slot_of_a_tdma_frame_holds_a_packet_of_the_scene_however_many_nodes(
    gateways: int, terminals: int
) -> None:
    """A slot of the frame is a millisecond at least, and a 64-byte packet at MCS 0 is on the air
    for 0.704 ms. With 22 nodes, and with the 96 a scene holds at the most, every transmission is
    over before the slot of the next node opens."""
    spec = assembled(park(), num_gateways=gateways, num_terminals=terminals).scenario
    airtime_s = PhyConfig().airtime_s(64, 0)

    assert len(spec.nodes) == gateways + terminals
    for profile in spec.node_profiles.values():
        params = profile.interfaces[0].protocol_stack.params
        slot_duration_s = float(params["frame_duration_s"]) / int(params["slots_per_frame"])
        assert params["slots_per_frame"] == gateways + terminals
        assert slot_duration_s >= SLOT_S
        assert slot_duration_s >= airtime_s


def test_a_frame_grows_by_a_millisecond_a_slot_and_is_ten_milliseconds_at_ten_slots() -> None:
    """Ten slots at least make ten milliseconds. Every slot beyond the tenth makes the frame a
    millisecond longer, so that a node is given as long a slot as the others however many nodes
    there are."""
    frames = {
        nodes: frame_of(assembled(park(), num_gateways=gateways, num_terminals=terminals).scenario)
        for nodes, gateways, terminals in ((7, 3, 4), (10, 4, 6), (11, 3, 8), (22, 12, 10))
    }
    biggest = assembled(park(), num_gateways=MAX_GATEWAYS, num_terminals=MAX_TERMINALS).scenario
    frames[MAX_GATEWAYS + MAX_TERMINALS] = frame_of(biggest)

    assert frames[7] == (0.01, 10)
    assert frames[10] == (0.01, 10)
    assert frames[11] == (0.011, 11)
    assert frames[22] == (0.022, 22)
    assert frames[96] == (0.096, 96)


@pytest.mark.parametrize("template", SUPPORTED_TEMPLATES)
def test_the_frame_of_what_a_template_makes_unasked_is_the_one_it_always_had(
    template: TemplateName,
) -> None:
    """What a template makes when nothing is asked of it has ten nodes at the most, so its frame
    is still ten milliseconds of ten slots, as the scenes made before this change were."""
    spec = assembled(PLACES[template](), template).scenario

    assert len(spec.nodes) <= 10
    assert frame_of(spec) == (0.01, 10)


# -- 2. What kind of node each one is --


def types_of(bundle: TwinSceneBundle) -> Counter[str]:
    """How many nodes of a scene there are of each type."""
    return Counter(node.metadata["terminal_type"] for node in bundle.scenario.nodes.values())


@pytest.mark.parametrize("mac_mode", ["tdma", "ul_grant"])
@pytest.mark.parametrize("template", SUPPORTED_TEMPLATES)
def test_every_node_of_a_scene_says_what_kind_of_node_it_is(
    template: TemplateName, mac_mode: str
) -> None:
    """A gateway is a base station and a terminal is something else; no node is left without a
    type, in either mode of the uplink."""
    spec = assembled(PLACES[template](), template, mac_mode=mac_mode).scenario

    for node_id, node in spec.nodes.items():
        role = spec.node_profiles[node.profile_id].role
        assert node.metadata["terminal_type"], node_id
        assert (node.metadata["terminal_type"] == "base_station") == (role is NodeRole.GATEWAY)


def test_a_terminal_is_typed_by_whether_it_stands_still_walks_or_drives() -> None:
    """The words the scenes have typed their nodes by since they were first assembled, and that the
    console has words for: a terminal that stands still is ``fixed``, one that walks a route at a
    walking pace is a ``pedestrian``, and one that takes a road at 40 m/s is a ``vehicle``."""
    aisle = VenueRoute(
        route_id="aisle", waypoints_m=((6.0, 20.0, 0.0), (54.0, 20.0, 0.0)), default_speed_mps=1.2
    )
    standing = types_of(assembled(park(), "campus_grid"))
    walking = types_of(assembled(office(routes=(aisle,)), "indoor_office"))
    driving = types_of(assembled(corridor(), "corridor_handover"))

    assert standing == Counter({"fixed": 6, "base_station": 4})
    assert walking == Counter({"pedestrian": 4, "base_station": 3})
    assert driving == Counter({"vehicle": 2, "base_station": 3})


#: The pace a route is taken at above which a terminal that walks it is a vehicle.
VEHICLE_ABOVE_MPS = 3.0


@pytest.mark.parametrize("template", SUPPORTED_TEMPLATES)
@pytest.mark.parametrize(
    ("speed_mps", "terminal_type"),
    [(1.2, "pedestrian"), (3.0, "pedestrian"), (3.01, "vehicle"), (40.0, "vehicle")],
    ids=["walking", "at-three", "just-above-three", "driving"],
)
def test_a_terminal_that_walks_a_route_is_a_vehicle_only_above_three_metres_a_second(
    template: TemplateName, speed_mps: float, terminal_type: str
) -> None:
    """A terminal that walks a route is a ``pedestrian`` at 3 m/s and below and a ``vehicle`` above
    it, whatever the template of the scene: the corridor of a scene of handover does not make its
    walkers vehicles when its route is taken at a walking pace, and a campus does not keep them
    pedestrians when its route is driven. The type is read from the speed of the route the terminal
    walks, which is the speed its own mobility moves it at."""
    road = VenueRoute(
        route_id="road",
        waypoints_m=((6.0, 20.0, 0.0), (54.0, 20.0, 0.0)),
        default_speed_mps=speed_mps,
    )
    spec = assembled(office(routes=(road,)), template, num_terminals=2).scenario
    walkers = [
        node for node in spec.nodes.values() if node.metadata["terminal_type"] != "base_station"
    ]

    assert len(walkers) == 2
    for node in walkers:
        assert node.metadata["terminal_type"] == terminal_type, (template, speed_mps)
        assert node.metadata["route_id"] == "road"
        assert float(node.metadata["speed_mps"]) == speed_mps
        assert spec.node_profiles[node.profile_id].mobility.params["speed_mps"] == speed_mps


# -- 3. A scene on the uplink a station grants --


def terminals_of(spec: ScenarioSpec) -> list[str]:
    """The ids of a scene's terminals, in the order its nodes list them."""
    stations = set(gateways_of(spec))
    return [node_id for node_id in spec.nodes if node_id not in stations]


def undressed(spec: ScenarioSpec) -> dict[str, Any]:
    """What a scene says of each node once the MAC on its ``Radio Interface``, and the profile a
    gateway mounts, are looked past: where it stands, what it is called, its role and its
    mobility, and the band, the power and the antenna it sends with. Two scenes that differ in
    their MACs alone read the same."""
    views = {}
    for node_id, node in spec.nodes.items():
        profile = spec.node_profiles[node.profile_id]
        radios = tuple(
            (radio.band_center_hz, radio.bandwidth_hz, radio.tx_power_dbm, radio.antenna)
            for radio in profile.interfaces
        )
        views[node_id] = (node.position_m, node.metadata, profile.role, profile.mobility, radios)
    return views


def cell_offset(index: int, cells: int) -> float:
    """Where on the band of slots the grid of the ``index``-th of ``cells`` gateways starts."""
    return index * SLOT_S / cells


@pytest.mark.parametrize("scheduler", GRANT_SCHEDULERS)
@pytest.mark.parametrize("template", SUPPORTED_TEMPLATES)
def test_a_scene_on_the_granted_uplink_mounts_the_granting_mac_and_changes_nothing_else(
    template: TemplateName, scheduler: str
) -> None:
    """Every node mounts ``mac.ul_grant.v1``, which the compiler requires of both ends of a link.
    A gateway carries the cell's slot, its blocks and the order asked for, and each gateway after
    the first a profile of its own; a terminal names nothing, since it sends only with a grant.
    Where the nodes stand, how they are joined and what they send are the TDMA scene's own."""
    alike = assembled(PLACES[template](), template, duration_s=1.5, rate_pps=5.0).scenario
    granted = assembled(
        PLACES[template](),
        template,
        duration_s=1.5,
        rate_pps=5.0,
        mac_mode="ul_grant",
        ul_scheduler=scheduler,
    ).scenario
    stations = gateways_of(granted)

    assert stack_of(alike, stations[0]).type == "mac.tdma.v1"
    assert stations == gateways_of(alike)
    station_profiles = {
        profile_id
        for profile_id, profile in granted.node_profiles.items()
        if profile.role is NodeRole.GATEWAY
    }

    assert station_profiles == {"gateway", *(f"gateway-{node_id}" for node_id in stations[1:])}
    for index, node_id in enumerate(stations):
        first = index == 0
        assert granted.nodes[node_id].profile_id == ("gateway" if first else f"gateway-{node_id}")
        assert stack_of(granted, node_id).params == {
            **granting_params(scheduler),
            "slot_offset_s": cell_offset(index, len(stations)),
        }
    for node_id in terminals_of(granted):
        stack = stack_of(granted, node_id)
        assert (stack.type, stack.version, stack.params) == (GRANT_MAC, "1.0.0", {})
    assert undressed(granted) == undressed(alike)
    assert granted.logical_links == alike.logical_links
    assert granted.traffic_flows == alike.traffic_flows
    assert granted.environment == alike.environment


def test_the_granted_uplink_the_assembler_writes_is_the_engine_s_own() -> None:
    """The assembler writes the MAC as the engine names it, with the engine's own defaults — the
    slot of a millisecond, 50 blocks and the equal turn — as it does the version of every
    primitive. Every MAC a scene mounts validates against the schema the engine publishes for it."""
    spec = assembled(park(), mac_mode="ul_grant").scenario
    [schema] = [
        primitive.params_json_schema
        for primitive in reference_capability_manifest().primitives
        if primitive.primitive_id == UL_GRANT_MAC
    ]

    assert GRANT_MAC == UL_GRANT_MAC
    assert GRANT_SCHEDULERS == UL_GRANT_SCHEDULERS
    assert stack_of(spec, gateways_of(spec)[0]).params == {
        "scheduler": UL_GRANT_SCHEDULER,
        "total_prbs": UL_GRANT_TOTAL_PRBS,
        "slot_duration_s": UL_GRANT_SLOT_S,
        "slot_offset_s": 0.0,
    }
    for profile in spec.node_profiles.values():
        for interface in profile.interfaces:
            validate_against_schema(
                interface.protocol_stack.params,
                schema,
                subject="the MAC on a Radio Interface of the scene",
            )


def test_the_uplink_s_options_change_nothing_in_a_scene_that_shares_its_band_by_tdma() -> None:
    """The order and the blocks belong to the granted uplink alone. In the default mode the
    assembler makes the scene it made before the options existed, whatever they say."""
    venue = park()
    plain = assembled(venue)
    asked = assembled(venue, mac_mode="tdma", ul_scheduler="pf", total_prbs=275)

    assert asked == plain
    assert sha256_canonical(asked) == sha256_canonical(plain)


@pytest.mark.parametrize("blocks", [1, 275])
def test_a_station_may_be_given_any_number_of_blocks_from_one_to_275(blocks: int) -> None:
    spec = assembled(park(), mac_mode="ul_grant", total_prbs=blocks).scenario

    plan = compile_scenario(spec, reference_capability_manifest(), plugins={POLICY_KEY: POLICY})

    assert stack_of(spec, gateways_of(spec)[0]).params["total_prbs"] == blocks
    assert plan.build_plan_digest


REFUSED = [
    pytest.param({"mac_mode": "ofdma"}, "unknown_mac_mode", "mac_mode", id="mac-ofdma"),
    pytest.param({"mac_mode": "TDMA"}, "unknown_mac_mode", "mac_mode", id="mac-case"),
    pytest.param({"mac_mode": ""}, "unknown_mac_mode", "mac_mode", id="mac-blank"),
    pytest.param({"mac_mode": 5}, "unknown_mac_mode", "mac_mode", id="mac-number"),
    pytest.param({"mac_mode": None}, "unknown_mac_mode", "mac_mode", id="mac-null"),
    pytest.param(
        {"ul_scheduler": "priority"}, "unknown_scheduler", "ul_scheduler", id="order-priority"
    ),
    pytest.param({"ul_scheduler": "RR"}, "unknown_scheduler", "ul_scheduler", id="order-case"),
    pytest.param({"ul_scheduler": None}, "unknown_scheduler", "ul_scheduler", id="order-null"),
    pytest.param({"ul_scheduler": ["rr"]}, "unknown_scheduler", "ul_scheduler", id="order-list"),
    pytest.param({"total_prbs": 0}, "invalid_count", "total_prbs", id="blocks-none"),
    pytest.param({"total_prbs": -5}, "invalid_count", "total_prbs", id="blocks-negative"),
    pytest.param({"total_prbs": 276}, "invalid_count", "total_prbs", id="blocks-too-many"),
    pytest.param({"total_prbs": True}, "invalid_option", "total_prbs", id="blocks-true"),
    pytest.param({"total_prbs": False}, "invalid_option", "total_prbs", id="blocks-false"),
    pytest.param({"total_prbs": 50.0}, "invalid_option", "total_prbs", id="blocks-float"),
    pytest.param({"total_prbs": "50"}, "invalid_option", "total_prbs", id="blocks-text"),
    pytest.param({"total_prbs": None}, "invalid_option", "total_prbs", id="blocks-null"),
]


@pytest.mark.parametrize(("asked", "reason", "option"), REFUSED)
def test_an_option_of_the_uplink_that_makes_no_scene_is_refused_with_a_400(
    asked: dict[str, Any], reason: str, option: str
) -> None:
    """A mode or an order that is not one of the two, and a number of blocks that is none, too
    many or not a whole number, are refused by the assembler as a typed 400 that names the
    option — never as a bare error of Python, whatever a client sends."""
    with pytest.raises(SchemaValidationError) as refused:
        assembled(park(), **{"mac_mode": "ul_grant", **asked})

    assert refused.value.http_status == 400
    assert refused.value.details["reason"] == reason
    assert refused.value.details["option"] == option
    assert option in refused.value.message


@pytest.mark.parametrize(
    "asked", [{"total_prbs": 0}, {"ul_scheduler": "priority"}], ids=["blocks", "order"]
)
def test_an_option_that_makes_no_scene_is_refused_in_the_default_mode_too(
    asked: dict[str, Any],
) -> None:
    """The options are checked before anything is built: in the default mode, where they would
    otherwise be ignored in silence, one that is not one is refused all the same."""
    with pytest.raises(SchemaValidationError) as refused:
        assembled(park(), **asked)

    assert refused.value.http_status == 400


@pytest.mark.parametrize("mac_mode", ["tdma", "ul_grant"])
def test_a_scene_made_twice_is_one_scene_under_one_digest_and_leaves_its_venue_as_it_was(
    mac_mode: str,
) -> None:
    """The invariants of a scene, in either mode. The same venue and the same arguments give the
    same scene under the same digest; no node is a ``RELAY``; the venue is not changed, and the
    boundary of its ``Live Site`` is kept, each node it locks being a gateway."""
    locked = ("rru-live-1", "rru-live-2")
    venue = park(site_boundary=SiteBoundaryConfig(has_live_site=True, locked_node_ids=locked))
    before = venue.model_copy(deep=True)
    first = assembled(venue, mac_mode=mac_mode)
    again = assembled(venue, mac_mode=mac_mode)

    assert again == first
    assert sha256_canonical(again) == sha256_canonical(first)
    assert venue == before
    assert first.venue.sha256 == sha256_canonical(before)
    assert set(locked) <= set(gateways_of(first.scenario))
    roles = {
        first.scenario.node_profiles[node.profile_id].role for node in first.scenario.nodes.values()
    }
    assert roles == {NodeRole.GATEWAY, NodeRole.TERMINAL}


@pytest.mark.parametrize("scheduler", GRANT_SCHEDULERS)
@pytest.mark.parametrize("template", SUPPORTED_TEMPLATES)
def test_a_scene_on_the_granted_uplink_runs_cleanly_and_grants_whole_packets(
    template: TemplateName, scheduler: str
) -> None:
    """Run to its end with the handover policy deciding: every packet offered is delivered, and
    every grant is traced by a station, names the order asked for and lies inside the blocks of
    its slot. No packet of the scene goes downlink, so the uplinks are granted to terminals
    alone, in whole packets of 36 blocks."""
    spec = assembled(
        PLACES[template](),
        template,
        duration_s=2.0,
        mac_mode="ul_grant",
        ul_scheduler=scheduler,
    ).scenario
    stations = {f"iface:{node_id}:rf0" for node_id in gateways_of(spec)}
    terminals = set(terminals_of(spec))

    run = driven(spec)

    assert tally(run) == (len(terminals) * 20 * 2, 0, 0)
    assert run.grants and {station for station, _payload in run.grants} <= stations
    assert {payload["node_id"] for _station, payload in run.grants} == terminals
    for _station, payload in run.grants:
        assert payload["scheduler"] == scheduler
        assert payload["link_direction"] == "uplink"
        assert payload["prb_count"] == 36
        assert payload["start_prb"] >= 0 and payload["start_prb"] + 36 <= TOTAL_PRBS
    assert max(blocks_per_station(run.grants).values()) <= TOTAL_PRBS


@pytest.mark.parametrize("scheduler", GRANT_SCHEDULERS)
@pytest.mark.parametrize("template", SUPPORTED_TEMPLATES)
def test_the_replay_reads_the_blocks_each_station_was_granted_and_used(
    store: SqliteArtifactStore, template: TemplateName, scheduler: str
) -> None:
    """Archived by the runner and folded by the replay: every station that granted something was
    given blocks of each of its slots and used a share of them that is more than none and less
    than all; the utilisation of each window lies in that range; and every terminal holds spans of
    uplink blocks that lie inside the slot."""
    spec = assembled(
        PLACES[template](),
        template,
        duration_s=2.0,
        mac_mode="ul_grant",
        ul_scheduler=scheduler,
    ).scenario
    stations = gateways_of(spec)
    terminals = terminals_of(spec)

    manifest = archived(store, spec)
    run = aggregate_run(read_run_traces(manifest, store), window_ms=DEFAULT_WINDOW_MS)
    resources = {station.node_id: station for station in run.resources()}
    frames = [run.frame(index) for index in range(run.frame_count)]

    assert manifest.termination_reason == "completed"
    assert list(resources) == stations
    assert run.traces_uplink_granting == set(spec.nodes)
    for node_id, station in resources.items():
        assert station.prb_available == TOTAL_PRBS * 2000
        assert 0.0 <= station.resource_utilisation <= 1.0, node_id
    assert any(0.0 < station.resource_utilisation < 1.0 for station in resources.values())
    for frame in frames:
        assert [sample.node_id for sample in frame.stations] == stations
        assert all(0.0 <= sample.prb_utilization <= 1.0 for sample in frame.stations)
    assert any(0.0 < sample.prb_utilization < 1.0 for frame in frames for sample in frame.stations)
    for node_id in terminals:
        spans = spans_of(run, node_id, "uplink")

        assert spans, node_id
        assert {span.prb_count for span in spans} == {36}
        assert all(span.start_prb + span.prb_count <= TOTAL_PRBS for span in spans)


# -- 3b. Cells on one band, and how many nodes a scene holds --


def failed_attempts(run: Driven) -> int:
    """Transmission attempts of a run that did not get through."""
    return sum(1 for record in run.output.packet_records if record.failure_reason is not None)


def on_one_slot_grid(spec: ScenarioSpec) -> ScenarioSpec:
    """A scene on the granted uplink with the slot grid of every gateway starting together, as it
    would be if the gateways did not stagger their grids."""
    profiles = {
        profile_id: profile.model_copy(
            update={
                "interfaces": tuple(
                    radio.model_copy(
                        update={
                            "protocol_stack": radio.protocol_stack.model_copy(
                                update={
                                    "params": {
                                        **radio.protocol_stack.params,
                                        "slot_offset_s": 0.0,
                                    }
                                }
                            )
                        }
                    )
                    for radio in profile.interfaces
                )
            }
        )
        for profile_id, profile in spec.node_profiles.items()
    }
    return spec.model_copy(update={"node_profiles": profiles})


def test_each_cell_of_a_granted_scene_starts_its_slot_grid_at_its_own_share_of_a_slot() -> None:
    """The gateways of a scene share one band, and each grants the uplink of its own cell without
    knowing of the others. On one slot grid their grants begin on the same symbols, and the
    terminals of neighbouring cells speak over one another. With the grid of each cell starting at
    its own share of a slot, the same packets are delivered in fewer attempts: on the campus of
    four gateways six attempts fail where fifty do on one grid."""
    staggered = assembled(park(), duration_s=3.0, mac_mode="ul_grant").scenario

    kept = driven(staggered)
    together = driven(on_one_slot_grid(staggered))

    assert (tally(kept), tally(together)) == ((360, 0, 0), (360, 0, 0))
    assert failed_attempts(kept) * 2 < failed_attempts(together)


SCALE = [
    pytest.param(12, 10, "tdma", id="22-tdma"),
    pytest.param(12, 10, "ul_grant", id="22-granted"),
    pytest.param(MAX_GATEWAYS, MAX_TERMINALS, "tdma", id="96-tdma"),
]


@pytest.mark.parametrize(("gateways", "terminals", "mac_mode"), SCALE)
def test_how_much_a_scene_carries_when_it_is_shared_by_tdma_or_granted(
    gateways: int, terminals: int, mac_mode: str
) -> None:
    """No packet is lost after its last attempt. By TDMA no two nodes of a scene are ever on the
    air together, since each has a slot of its own that holds its packet; by the granted uplink a
    station grants one terminal at a time. At 22 nodes everything offered in ten seconds is
    delivered, in either mode.

    At the 96 nodes a scene holds at the most, a TDMA frame is 96 ms long and a terminal has one
    slot in it: it sends ten packets a second where it asks for twenty, and the rest wait in its
    queue. Before its slot was made long enough to hold a packet, 8129 of these packets were
    delivered and 4671 lost after their last attempt, each transmission running into the slots of
    the nodes that followed it."""
    spec = assembled(
        park(), num_gateways=gateways, num_terminals=terminals, mac_mode=mac_mode
    ).scenario

    run = driven(spec)

    assert accounted(run)
    assert run.output.metrics_summary.total_e2e_packets_sent == terminals * 20 * 10
    expected = (6656, 0, 6144) if terminals == MAX_TERMINALS else (2000, 0, 0)
    assert tally(run) == expected


def test_a_scene_of_the_most_nodes_on_the_granted_uplink_compiles() -> None:
    """Its run is not made here: with 32 stations granting at once on one band, ten seconds of it
    take half a minute on the reference engine."""
    spec = assembled(park(), num_gateways=MAX_GATEWAYS, num_terminals=MAX_TERMINALS).scenario
    granted = assembled(
        park(), num_gateways=MAX_GATEWAYS, num_terminals=MAX_TERMINALS, mac_mode="ul_grant"
    ).scenario

    plan = compile_scenario(granted, reference_capability_manifest(), plugins={POLICY_KEY: POLICY})

    assert len(gateways_of(granted)) == MAX_GATEWAYS
    assert len(terminals_of(granted)) == MAX_TERMINALS
    assert plan.build_plan_digest
    assert undressed(granted) == undressed(spec)


# -- 3c. The order a station grants in --


def promenade() -> TwinVenue:
    """A promenade 800 m long and 50 m wide. The assembler sets its one station in the middle and
    deals four terminals along it, 64 m, 113 m, 222 m and 254 m from the station."""
    return park(bounds_m=(0.0, 800.0, 0.0, 50.0, 0.0, 20.0))


def backlogged(scheduler: str) -> ScenarioSpec:
    """The promenade on the granted uplink, each of its four terminals asking for a packet in every
    slot of a slot that holds one: the order alone says who is granted."""
    return assembled(
        promenade(),
        num_gateways=1,
        num_terminals=4,
        duration_s=BACKLOGGED_S,
        rate_pps=1000.0,
        enable_handover=False,
        mac_mode="ul_grant",
        ul_scheduler=scheduler,
    ).scenario


def uplink_shares(spec: ScenarioSpec) -> tuple[dict[str, float], list[str], Driven]:
    """A scene of one station run to its end: the share of its uplink grants each terminal had,
    its terminals from the one nearest the station to the one farthest from it, and the run."""
    [station] = gateways_of(spec)
    terminals = terminals_of(spec)
    run = driven(spec)
    granted = Counter(payload["node_id"] for _target, payload in run.grants)

    assert accounted(run)
    assert set(granted) == set(terminals)
    shares = {node_id: granted[node_id] / sum(granted.values()) for node_id in terminals}
    by_distance = sorted(
        terminals,
        key=lambda node_id: math.dist(
            spec.nodes[node_id].position_m, spec.nodes[station].position_m
        ),
    )
    return shares, by_distance, run


def test_by_the_equal_turn_each_terminal_is_granted_alike() -> None:
    """By the equal turn each terminal is granted a quarter of the slots, whether the station hears
    it well or badly."""
    shares, by_distance, _run = uplink_shares(backlogged("rr"))

    assert [shares[node_id] for node_id in by_distance] == pytest.approx([0.25] * 4, abs=0.01)


def test_by_proportionally_fair_order_the_terminal_heard_best_is_granted_more() -> None:
    """By proportional fairness the terminal the station hears best is granted the most and the
    one it hears worst the least: 44% of the slots against 12%, where the equal turn grants each a
    quarter. More of what is granted then gets through, since more of it is granted to the
    terminals the station hears."""
    shares, by_distance, fair = uplink_shares(backlogged("pf"))
    _shares, _by_distance, equal = uplink_shares(backlogged("rr"))
    granted_share = [shares[node_id] for node_id in by_distance]

    assert granted_share == sorted(granted_share, reverse=True)
    assert granted_share[0] > 0.4
    assert granted_share[-1] < 0.15
    assert tally(fair)[0] > tally(equal)[0] * 1.2


# -- 4. The walking campus on the granted uplink --

#: The profile of the shipped scene each granted profile takes the place of.
SHIPPED_TWINS = ("cw-base-station", "cw-pedestrian", "cw-fixed-terminal")


def traced_plan(store: SqliteArtifactStore, spec: ScenarioSpec) -> BuildPlan:
    """Compile a traced example of the walking campus as the command line does: with the shipped
    bundle registered, the official plugins and a store to materialize its trace into."""
    preset = load_preset_file(BUNDLE_FILE)
    plugins = official_plugins()
    return compile_scenario(
        spec,
        reference_capability_manifest(),
        presets={(preset.preset_id, preset.version): preset},
        plugins=plugins.manifests,
        materialized_plugins=plugins.materialized_plugins,
        materializer=MaterializationRunner(store),
        store=store,
    )


@pytest.mark.parametrize("scheduler", GRANT_SCHEDULERS)
def test_the_granted_scene_is_the_pages_network_on_an_uplink_the_station_grants(
    scheduler: str,
) -> None:
    """The station, Pedestrian A on its walk and Terminal B standing still, joined and sending as
    the shipped scene has them; the uplink alone is changed. The station grants it by the order
    asked for, from the page's 50 blocks in a slot of 1 ms; each terminal waits for its grants and
    names nothing of its own."""
    shipped = walk.build_campus_walk_scenario()
    granted = walk.build_campus_walk_granted_scenario(scheduler)

    def placed(spec: ScenarioSpec) -> dict[str, Any]:
        return {
            node_id: (node.position_m, node.subnet_ids, node.metadata)
            for node_id, node in spec.nodes.items()
        }

    assert granted.scenario_id == f"campus-walk-granted-{scheduler}"
    assert placed(granted) == placed(shipped)
    assert {node.profile_id for node in granted.nodes.values()} == set(GRANTED_PROFILES)
    assert granted.logical_links == shipped.logical_links
    assert granted.traffic_flows == shipped.traffic_flows
    assert granted.environment == shipped.environment
    assert (granted.duration_s, granted.base_seed) == (shipped.duration_s, shipped.base_seed)
    assert list(granted.node_profiles) == list(GRANTED_PROFILES)
    assert granted.node_profiles == walk.campus_walk_granted_profiles(scheduler)
    for granted_id, shipped_id in zip(GRANTED_PROFILES, SHIPPED_TWINS, strict=True):
        mine = granted.node_profiles[granted_id]
        theirs = shipped.node_profiles[shipped_id]
        stack = mine.interfaces[0].protocol_stack
        swapped = mine.model_copy(
            update={
                "profile_id": shipped_id,
                "interfaces": tuple(
                    interface.model_copy(
                        update={"protocol_stack": theirs.interfaces[0].protocol_stack}
                    )
                    for interface in mine.interfaces
                ),
            }
        )

        assert (stack.type, stack.version) == (GRANT_MAC, "1.0.0")
        assert stack.params == (
            granting_params(scheduler) if shipped_id == "cw-base-station" else {}
        )
        assert swapped == theirs


@pytest.mark.parametrize("scheduler", GRANT_SCHEDULERS)
def test_the_granted_scene_is_made_into_a_bundle_over_the_venues_of_the_shipped_one(
    scheduler: str,
) -> None:
    shipped = walk.build_campus_walk_bundle()
    granted = walk.build_campus_walk_granted_bundle(scheduler=scheduler)

    assert granted.bundle_id == f"campus-walk-granted-{scheduler}"
    assert granted.scenario == walk.build_campus_walk_granted_scenario(scheduler)
    assert granted.venue == shipped.venue
    assert granted.timeline_actions == shipped.timeline_actions
    assert granted.binding_map == shipped.binding_map
    assert granted == walk.build_campus_walk_granted_bundle(scheduler=scheduler)


def test_the_shipped_scene_and_its_bundle_keep_their_two_turns_of_slot_tables() -> None:
    """The granted uplink is added beside the scene the platform ships and changes none of it.
    The bundle ``wsim.campus-walk`` and the profiles of its module still hold the two turns, as
    five profiles on TDMA, and the shipped scene mounts no other MAC."""
    bundle = load_preset_file(BUNDLE_FILE)
    profiles = walk.campus_walk_profiles()

    assert bundle.node_profiles == profiles
    assert set(profiles) == SHIPPED_PROFILES
    assert set(GRANTED_PROFILES).isdisjoint(profiles)
    assert all(
        profile.interfaces[0].protocol_stack.type == "mac.tdma.v1" for profile in profiles.values()
    )
    for turn in walk.SCENARIO_IDS:
        spec = walk.build_campus_walk_scenario(turn)
        macs = {
            interface.protocol_stack.type
            for profile in spec.node_profiles.values()
            for interface in profile.interfaces
        }

        assert set(spec.node_profiles) == SHIPPED_PROFILES
        assert macs == {"mac.tdma.v1"}


def test_the_shipped_bundle_still_compiles_the_example_traced_with_it(
    store: SqliteArtifactStore,
) -> None:
    """The bundle is compiled with the example made from it, as the command line compiles the two
    together: every profile the example mounts is one of the bundle's, and the plan materializes
    the trace of the walk."""
    composed = composed_example()

    plan = traced_plan(store, composed)

    assert set(composed.node_profiles) <= SHIPPED_PROFILES
    assert [artifact.kind for artifact in plan.materialized_irs] == [
        MaterializedIrKind.CHANNEL_TRACE_TENSOR
    ]


@pytest.mark.parametrize("scheduler", GRANT_SCHEDULERS)
def test_the_granted_walk_runs_on_the_reference_engine_and_the_replay_reads_its_blocks(
    store: SqliteArtifactStore, scheduler: str
) -> None:
    """The first three seconds of the walk, all of them in the clear of the building. Run on the
    engine directly, every packet is accounted for and every grant is the station's, made in the
    order asked for. Archived by the runner and folded by the replay, the station is granted what
    a hand counting says: 2,101 packets, each of 20 blocks, are 42,020 of the 150,000 blocks of
    its 3,000 slots, and carry five bytes to a block. Each terminal holds spans of uplink blocks
    and of downlink blocks, each of 20 blocks and inside the slot.

    A slot holds two of the campus's packets where a turn of the TDMA frame carries one, so
    everything offered in the clear is delivered: Pedestrian A has the 300 packets a second it asks
    for delivered, against the 250 its equal turn carries."""
    spec = walk.build_campus_walk_granted_scenario(scheduler).model_copy(
        update={"duration_s": CLEAR_S}
    )

    direct = driven(spec)
    manifest = archived(store, spec)
    run = aggregate_run(read_run_traces(manifest, store), window_ms=DEFAULT_WINDOW_MS)
    (station,) = run.resources()
    frames = [run.frame(index) for index in range(run.frame_count)]
    delivered = Counter(record.lineage.flow_id for record in run.records if record.delivered_e2e)

    assert accounted(direct)
    assert direct.grants
    assert {target for target, _payload in direct.grants} == {f"iface:{STATION}:rf0"}
    assert {payload["scheduler"] for _target, payload in direct.grants} == {scheduler}
    assert max(blocks_per_station(direct.grants).values()) <= TOTAL_PRBS
    assert manifest.termination_reason == "completed"
    # Three of the four packets created at the mark of three seconds wait for a slot that never
    # opens: the run ends first.
    assert tally(direct) == (CLEAR_PACKETS, 0, 3)
    assert (station.node_id, station.prb_granted, station.prb_available) == (
        STATION,
        CLEAR_PACKETS * 20,
        TOTAL_PRBS * 3000,
    )
    assert station.resource_utilisation == pytest.approx(CLEAR_PACKETS * 20 / (TOTAL_PRBS * 3000))
    assert station.payload_delivered_bytes == CLEAR_PACKETS * walk.PACKET_BYTES
    assert station.carrying_efficiency_bytes_per_prb == pytest.approx(5.0)
    # Thirty whole windows of 100 ms, each busy, and a last one of 0.8 ms.
    assert len(frames) == 31
    assert all(0.0 < frame.stations[0].prb_utilization < 1.0 for frame in frames[:-1])
    assert 0.0 <= frames[-1].stations[0].prb_utilization <= 1.0
    for node_id in (PEDESTRIAN, FIXED):
        for direction in ("uplink", "downlink"):
            spans = spans_of(run, node_id, direction)

            assert spans, (node_id, direction)
            assert {span.prb_count for span in spans} == {20}
            assert all(span.start_prb + span.prb_count <= TOTAL_PRBS for span in spans)
    offered = {
        "a-up": walk.UPLINK_A_PPS,
        "b-up": walk.UPLINK_B_PPS,
        "a-down": walk.DOWNLINK_A_PPS,
        "b-down": walk.DOWNLINK_B_PPS,
    }
    for flow_id, rate_pps in offered.items():
        assert delivered[flow_id] == pytest.approx(rate_pps * CLEAR_S, abs=3), flow_id


def test_a_granted_walk_run_again_grants_the_same_blocks(store: SqliteArtifactStore) -> None:
    spec = walk.build_campus_walk_granted_scenario("rr").model_copy(update={"duration_s": 2.0})

    first = archived(store, spec)
    again = archived(store, spec)
    one = aggregate_run(read_run_traces(first, store), window_ms=DEFAULT_WINDOW_MS)
    two = aggregate_run(read_run_traces(again, store), window_ms=DEFAULT_WINDOW_MS)

    assert again.run_id == first.run_id
    assert again.artifact_checksums == first.artifact_checksums
    assert two.prb == one.prb
    assert two.records == one.records


# -- 5. The granted uplink behind the building --

#: How much of the traced walk is run, and the stretches over which a rate is read: the clear walk
#: before the central building, the stretch behind it and the clear walk past it.
TRACED_S = 38.0
WINDOWS: Mapping[str, tuple[float, float]] = {
    "before": (0.0, 15.0),
    "behind": (15.1, 35.0),
    "after": (35.0, TRACED_S),
}
FLOWS = ("a-up", "b-up", "a-down", "b-down")


def composed_example() -> ScenarioSpec:
    """The shipped traced example composed with the shipped bundle, as the command line composes
    the two."""
    bundle = load_preset_file(BUNDLE_FILE)
    return expand_presets(load_scenario(EXAMPLE_FILE), {(bundle.preset_id, bundle.version): bundle})


def rate_in(records: Sequence[PacketEventRecord], flow_id: str, window: str) -> float:
    """Packets a second of flow ``flow_id`` delivered end to end over ``window``."""
    start, stop = WINDOWS[window]
    delivered = sum(
        record.delivered_e2e
        for record in records
        if record.lineage.flow_id == flow_id and start <= record.sim_time_s < stop
    )
    return delivered / (stop - start)


def attempts_in(records: Sequence[PacketEventRecord], flow_id: str, window: str) -> int:
    """Transmissions of flow ``flow_id`` made over ``window``, delivered or not."""
    start, stop = WINDOWS[window]
    return sum(
        1
        for record in records
        if record.lineage.flow_id == flow_id and start <= record.sim_time_s < stop
    )


@pytest.mark.parametrize("scheduler", GRANT_SCHEDULERS)
def test_the_granted_uplink_takes_the_page_s_blockage_from_a_channel_trace(
    store: SqliteArtifactStore, scheduler: str
) -> None:
    """The shipped traced example with its three profiles mounting the granted uplink, and nothing
    else changed: every ``Radio Interface`` takes its loss from the trace the built-in ray caster
    casts along the walk, which is the trace the shipped example is given.

    The building costs the granted uplink what it costs the shipped scene, but not its rate. Behind
    it half of Pedestrian A's uplink attempts fail, where none fail in the clear; the station goes
    on granting A the attempts it needs, from room a fixed turn of the frame does not have, and A
    delivers 280 of the 300 packets a second it asks for, where its equal turn carries about 120 of
    its 250. Terminal B's uplink never meets the building. The two orders grant the same blocks on
    this scene: a slot holds two packets and no more than two links wait at once, so the order
    within a slot changes nothing."""
    spec = granted_spec(composed_example(), scheduler).model_copy(update={"duration_s": TRACED_S})
    shipped = composed_example().model_copy(update={"duration_s": TRACED_S})

    shipped_trace = traced_plan(store, shipped).materialized_irs
    plan = traced_plan(store, spec)
    store.save_build_plan(plan)
    manifest = run_simulation(plan, ReferenceDiscreteEventAdapter(), store)
    run = aggregate_run(read_run_traces(manifest, store), window_ms=DEFAULT_WINDOW_MS)
    (station,) = run.resources()
    records = run.records

    assert manifest.termination_reason == "completed"
    assert manifest.confidence_level is ConfidenceLevel.MODEL_ASSUMPTION
    assert manifest.tracers == ("builtin_ray_caster",)
    assert [(item.kind, item.artifact_sha256) for item in plan.materialized_irs] == [
        (item.kind, item.artifact_sha256) for item in shipped_trace
    ]
    mounted = {node.profile_id for node in spec.nodes.values()}
    interfaces = [
        interface
        for profile_id in mounted
        for interface in spec.node_profiles[profile_id].interfaces
    ]
    assert {interface.protocol_stack.type for interface in interfaces} == {GRANT_MAC}
    assert all(
        interface.channel_mode is ChannelAuthorityMode.MEASURED_LOSS_TRACE
        for interface in interfaces
    )

    # Terminal B's link is clear throughout: each of its packets is delivered at its first attempt.
    for window in WINDOWS:
        start, stop = WINDOWS[window]
        rate = rate_in(records, "b-up", window)
        assert rate == pytest.approx(walk.UPLINK_B_PPS, abs=1.5), window
        assert attempts_in(records, "b-up", window) == pytest.approx(
            walk.UPLINK_B_PPS * (stop - start), abs=2
        )
    # Pedestrian A's link is clean before the building and past it.
    assert rate_in(records, "a-up", "before") == pytest.approx(walk.UPLINK_A_PPS, abs=1.5)
    assert rate_in(records, "a-up", "after") == pytest.approx(walk.UPLINK_A_PPS, abs=3.0)
    clear_attempts = attempts_in(records, "a-up", "before")
    assert clear_attempts == pytest.approx(walk.UPLINK_A_PPS * 15.0, abs=2)
    # Behind it half of A's attempts fail, and the granted uplink absorbs them: the rate barely
    # falls, and the blocks spent on A's uplink are more than double.
    behind = rate_in(records, "a-up", "behind")
    assert behind > 0.9 * walk.UPLINK_A_PPS
    assert attempts_in(records, "a-up", "behind") > 1.8 * behind * (35.0 - 15.1)
    assert station.resource_utilisation == pytest.approx(0.348, abs=0.003)
    assert {span.prb_count for span in spans_of(run, PEDESTRIAN, "uplink")} == {20}
