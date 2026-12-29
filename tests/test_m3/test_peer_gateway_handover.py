"""Peer ``GATEWAY`` handover: ``plugins_examples.handover_a3.HandoverA3Policy`` between gateways
that are peers, in scenes that hold no ``RELAY`` (M3-T03; seams S1 and S2).

A gateway is a ``Base Station`` as a relay is, so a terminal can be handed from one gateway to
another while the two forward for each other over a peer backhaul. Three things then have to
hold. Each is shown through the ``ControlPolicyPlugin`` contract, with views shaped as the engine
writes them, and also for real where the reference engine can show it: compiled into a plan,
decided by the control bridge on the engine, and checked against the packets that reached their
destination.

* A gateway in a broad ``Control Scope`` is never handed over as a terminal is. Such a scope
  gives the policy the routing of every node in it, gateways included, and a routing override
  written on two gateways that forward for each other sends a packet back and forth between
  them.
* A terminal is handed over only to a ``Base Station`` that is another node: to a gateway or a
  relay the scope holds a view of, never to a terminal beside it and never to itself.
* A terminal whose gateway went silent is handed to a peer gateway at once, and when the peer
  picked goes silent too, on to the next one: nothing the policy waits for holds it back.

The reference engine measures at terminals and at monitors alone, and takes for a ``Base
Station`` a gateway or a relay. It therefore writes no readings for a gateway, and never a
terminal among the stations a terminal hears. A run on it shows that no gateway is handed over,
but can neither tell the first rule from its absence nor show the second at all. Those two are
shown through the contract, with readings added to the gateways' views and a terminal set beside
the first among the stations it hears.

``tests/test_m3`` is not a package, so this file imports nothing from another test directory: the
scene builders below are its own, written on the contracts alone.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from plugins_examples.handover_a3 import HandoverA3Policy, handover_a3_manifest
from wsim.compiler import compile_scenario
from wsim.contracts import (
    BuildPlan,
    ControlAction,
    ControlReplayEntry,
    ControlScope,
    DeterministicRng,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PacketEventRecord,
    PluginBinding,
    RadioInterfaceSpec,
    RunManifest,
    ScenarioSpec,
    ScheduledKnobCommit,
    SchemaValidationError,
    SimViewSnapshot,
    TrafficFlowSpec,
    TriggerKind,
    TriggerPolicy,
)
from wsim.contracts.protocols import ReadOnlyBlackboard, SimulationEngineAdapter
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.runtime import (
    CENTRALIZED_STATE_KEY,
    TickBatchedControlBridge,
    TraceEvent,
    read_event_trace_parquet,
    read_packet_trace_parquet,
    run_simulation,
)
from wsim.runtime.trace import trace_uri
from wsim.store import SqliteArtifactStore

NEXT_HOP = "routing.next_hop"
NODE_ENABLED = "node.enabled"
#: The ``dst_node_id`` of a routing override that redirects a terminal's traffic to every
#: destination of its own.
EVERY_DESTINATION = "*"
POLICY = handover_a3_manifest()
POLICY_KEY = (POLICY.plugin_id, POLICY.version)
#: ``event_kind`` of the engine event that carries a ``Cell Handover``, and of the one that
#: carries a ``Control Knob`` commit taking effect.
HANDOVER_EVENT = "handover"
KNOB_APPLIED_EVENT = "knob_commit_applied"

#: ``(center, width)`` of the band a terminal shares with the access radio of a gateway, and of
#: the band of the backhaul radios, which no terminal hears.
ACCESS_BAND = (2.4e9, 20e6)
BACKHAUL_BAND = (5.8e9, 40e6)
#: A short TDMA frame of ten slots: every radio of a scene gets a transmit slot of its own, so
#: no two of them speak at once.
SLOT = {"frame_duration_s": 0.01, "slots_per_frame": 10}
#: One frame, and the most a decided handover waits before the engine applies it.
FRAME_S = 0.01
#: How often the policy is asked to decide.
DECISION_MS = 200.0
#: What the radios send with. A backhaul radio at 40 dBm clears the built-in PHY's curve, which
#: asks 12 dB at MCS 0, over the 200 m of the first scene; at the access radios' 30 dBm it sits
#: near 6 dB, where that curve fails one packet in two.
ACCESS_TX_POWER_DBM = 30.0
TERMINAL_TX_POWER_DBM = 20.0
BACKHAUL_TX_POWER_DBM = 40.0
#: The traffic of one flow: a packet every 20 ms, each short enough to fit one slot. One slot a
#: frame carries a hundred.
PACKET_BYTES = 64
PACKETS_PER_S = 50.0

#: The ``Control Knob`` the reference engine declares: a commit of the test's own names the
#: boundary and the graphs of its knob as the engine declares them.
POLICY_KNOBS = reference_capability_manifest().knobs

GATEWAY_PROFILE = NodeProfile(
    profile_id="gateway",
    role=NodeRole.GATEWAY,
    mobility=ModelSpecRef(type="mob.static.v1", version="1.0.0", params={}),
    interfaces=(
        RadioInterfaceSpec(
            interface_id="rf0",
            band_center_hz=ACCESS_BAND[0],
            bandwidth_hz=ACCESS_BAND[1],
            tx_power_dbm=ACCESS_TX_POWER_DBM,
            antenna=ModelSpecRef(type="ant.isotropic.v1", version="1.0.0", params={}),
            protocol_stack=ModelSpecRef(type="mac.tdma.v1", version="1.0.0", params=dict(SLOT)),
        ),
        RadioInterfaceSpec(
            interface_id="rf1",
            band_center_hz=BACKHAUL_BAND[0],
            bandwidth_hz=BACKHAUL_BAND[1],
            tx_power_dbm=BACKHAUL_TX_POWER_DBM,
            antenna=ModelSpecRef(type="ant.isotropic.v1", version="1.0.0", params={}),
            protocol_stack=ModelSpecRef(type="mac.tdma.v1", version="1.0.0", params=dict(SLOT)),
        ),
    ),
)

Position = tuple[float, float, float]


# -- scenes ----------------------------------------------------------------------------------------


def _model(kind: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=kind, version="1.0.0", params=params)


def _terminal_profile(profile_id: str, **mobility: Any) -> NodeProfile:
    """A terminal with one access radio, standing still or following ``mobility`` waypoints."""
    return NodeProfile(
        profile_id=profile_id,
        role=NodeRole.TERMINAL,
        mobility=(
            _model("mob.static.v1") if not mobility else _model("mob.waypoints.v1", **mobility)
        ),
        interfaces=(
            RadioInterfaceSpec(
                interface_id="rf0",
                band_center_hz=ACCESS_BAND[0],
                bandwidth_hz=ACCESS_BAND[1],
                tx_power_dbm=TERMINAL_TX_POWER_DBM,
                antenna=ModelSpecRef(type="ant.isotropic.v1", version="1.0.0", params={}),
                protocol_stack=ModelSpecRef(type="mac.tdma.v1", version="1.0.0", params=dict(SLOT)),
            ),
        ),
    )


@dataclass
class Scene:
    """A scene under construction: gateways, the terminals they serve and what the terminals
    send. No node of it is a ``RELAY``."""

    duration_s: float
    profiles: dict[str, NodeProfile] = field(default_factory=lambda: {"gateway": GATEWAY_PROFILE})
    nodes: dict[str, HeterogeneousNodeSpec] = field(default_factory=dict)
    links: dict[str, LogicalLinkSpec] = field(default_factory=dict)
    flows: dict[str, TrafficFlowSpec] = field(default_factory=dict)

    def gateway(self, node_id: str, position: Position) -> None:
        self.nodes[node_id] = HeterogeneousNodeSpec(
            node_id=node_id, profile_id="gateway", position_m=position
        )

    def terminal(self, node_id: str, position: Position, **mobility: Any) -> None:
        profile_id = f"{node_id}-terminal"
        self.profiles[profile_id] = _terminal_profile(profile_id, **mobility)
        self.nodes[node_id] = HeterogeneousNodeSpec(
            node_id=node_id, profile_id=profile_id, position_m=position
        )

    def _link(
        self, source: str, source_radio: str, target: str, target_radio: str, role: LinkRole
    ) -> None:
        link_id = f"{source}>{target}"
        self.links[link_id] = LogicalLinkSpec(
            link_id=link_id,
            src_node_id=source,
            src_interface_id=source_radio,
            dst_node_id=target,
            dst_interface_id=target_radio,
            link_role=role,
        )

    def reaches(self, terminal: str, gateway: str) -> None:
        """Access ``Logical Links`` both ways between ``terminal`` and ``gateway``. A terminal
        is served by the first station its links name, and that is the gateway whose id comes
        first: every terminal here starts in the cell of ``gw1``."""
        self._link(terminal, "rf0", gateway, "rf0", LinkRole.ACCESS)
        self._link(gateway, "rf0", terminal, "rf0", LinkRole.ACCESS)

    def joined_by_backhaul(self, first: str, second: str) -> None:
        """A ``Logical Link`` each way between the backhaul radios of two gateways."""
        self._link(first, "rf1", second, "rf1", LinkRole.BACKBONE)
        self._link(second, "rf1", first, "rf1", LinkRole.BACKBONE)

    def sends(self, flow_id: str, source: str, destination: str) -> None:
        self.flows[flow_id] = TrafficFlowSpec(
            flow_id=flow_id,
            src_node_id=source,
            dst_node_id=destination,
            model=_model("traffic.cbr.v1", rate_pps=PACKETS_PER_S),
            start_s=0.0,
            stop_s=self.duration_s,
            packet_size_bytes=PACKET_BYTES,
            mcs=0,
        )

    def build(
        self, *, params: Mapping[str, Any] | None = None, policy: bool = True
    ) -> ScenarioSpec:
        """The scene as a ``ScenarioSpec``: every node in the ``Control Scope`` of the policy,
        asked every ``DECISION_MS``, unless ``policy`` is false and none is bound."""
        bindings: dict[str, PluginBinding] = {}
        if policy:
            bindings["handover"] = PluginBinding(
                instance_id="handover",
                plugin_id=POLICY.plugin_id,
                plugin_version=POLICY.version,
                scope=ControlScope(all_nodes=True),
                trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=DECISION_MS),
                params=dict(params or {}),
            )
        return ScenarioSpec(
            scenario_id="peer-gateways",
            duration_s=self.duration_s,
            environment=EnvironmentSpec(propagation=_model("prop.log_distance.v1", exponent=3.0)),
            node_profiles=self.profiles,
            nodes=self.nodes,
            logical_links=self.links,
            traffic_flows=self.flows,
            plugin_bindings=bindings,
        )


def two_gateways(*, duration_s: float = 4.5) -> Scene:
    """``gw1`` and ``gw2`` stand 200 m apart, joined by the peer backhaul. ``ue1`` starts 40 m
    from ``gw1``, drives at 40 m/s to 40 m from ``gw2`` and stays there, sending to ``gw1`` the
    whole time: over one hop while it is in the cell of ``gw1``, and over two, through ``gw2``
    and the backhaul, once it has been handed over."""
    scene = Scene(duration_s)
    scene.gateway("gw1", (0.0, 0.0, 20.0))
    scene.gateway("gw2", (200.0, 0.0, 20.0))
    scene.terminal(
        "ue1",
        (40.0, 0.0, 1.5),
        waypoints_m=[[0.0, 0.0, 0.0], [120.0, 0.0, 0.0]],
        speed_mps=40.0,
    )
    scene.reaches("ue1", "gw1")
    scene.reaches("ue1", "gw2")
    scene.joined_by_backhaul("gw1", "gw2")
    scene.sends("to-first-gateway", "ue1", "gw1")
    return scene


def gateway_failure(*, duration_s: float = 4.0) -> Scene:
    """``gw1`` and ``gw2`` are joined by the peer backhaul. ``ue1`` stands in the cell of ``gw1``
    and hears ``gw2`` too; ``ue2`` stands in the cell of ``gw2`` and is attached to ``gw2``
    alone. ``ue1`` sends to ``ue2``, which it reaches through ``gw2``."""
    scene = Scene(duration_s)
    scene.gateway("gw1", (0.0, 0.0, 20.0))
    scene.gateway("gw2", (200.0, 0.0, 20.0))
    scene.terminal("ue1", (70.0, 0.0, 1.5))
    scene.terminal("ue2", (160.0, 0.0, 1.5))
    scene.reaches("ue1", "gw1")
    scene.reaches("ue1", "gw2")
    scene.reaches("ue2", "gw2")
    scene.joined_by_backhaul("gw1", "gw2")
    scene.sends("to-peer", "ue1", "ue2")
    return scene


def gateway_chain(*, duration_s: float = 4.0) -> Scene:
    """Three gateways 80 m apart in a line, each with a backhaul to the core gateway ``g0``.
    ``ue1`` stands near ``gw1`` and is reached by all three. It sends to ``g0``, which is as many
    hops away through ``gw1`` as through the others, so its packets go through the gateway that
    serves it: ``gw2`` is heard a little more weakly than ``gw1``, and ``gw3`` more weakly still."""
    scene = Scene(duration_s)
    for node_id, x_m in (("gw1", 0.0), ("gw2", 80.0), ("gw3", 160.0)):
        scene.gateway(node_id, (x_m, 0.0, 20.0))
    scene.gateway("g0", (80.0, 60.0, 20.0))
    scene.terminal("ue1", (38.0, 0.0, 1.5))
    for gateway in ("gw1", "gw2", "gw3"):
        scene.reaches("ue1", gateway)
        scene.joined_by_backhaul(gateway, "g0")
    scene.sends("to-core", "ue1", "g0")
    return scene


# -- runs on the reference engine ------------------------------------------------------------------

Faults = Mapping[float, Sequence[ScheduledKnobCommit]]


@dataclass(frozen=True)
class Run:
    """What one run of a scene left on the reference engine."""

    #: ``(when decided, the action)`` of every ``Control Action`` the policy returned.
    actions: list[tuple[float, ControlAction]]
    #: ``(when, terminal, from, to, reason)`` of every ``Cell Handover``.
    handovers: list[tuple[float, str, str, str, str]]
    #: Every hop attempt, in virtual-time order.
    records: tuple[PacketEventRecord, ...]
    #: ``(when, target, knob)`` of every ``Control Knob`` commit the engine applied.
    knobs: list[tuple[float, str, str]]
    #: The engine's view of every node of the scene as the run ended. Empty for a run the
    #: runner drove: it closes the engine before handing the run back.
    views: dict[str, SimViewSnapshot]


@dataclass(frozen=True)
class BridgeHook:
    """The control bridge as the ``ControlStepHook`` the runner drives."""

    bridge: TickBatchedControlBridge

    def next_decision_time(self, after_s: float, duration_s: float) -> float | None:
        return self.bridge.next_decision_time(after_s, duration_s)

    def execute_decision_point(
        self, sim_time_s: float, engine: SimulationEngineAdapter
    ) -> list[ScheduledKnobCommit]:
        return self.bridge.execute_decision_point(sim_time_s, engine)

    def replay_entries(self) -> list[ControlReplayEntry]:
        return self.bridge.replay_entries()

    def close(self) -> None:
        self.bridge.close()


def switched_off(node_id: str, at_s: float) -> ScheduledKnobCommit:
    """A commit of the test's own that takes ``node_id`` out of service at ``at_s``."""
    spec = next(knob for knob in POLICY_KNOBS if knob.knob_id == NODE_ENABLED)
    return ScheduledKnobCommit(
        apply_at_s=at_s,
        target_id=f"node:{node_id}",
        knob_id=NODE_ENABLED,
        value=False,
        apply_boundary=spec.apply_boundary,
        dirty_graphs=spec.dirty_graphs,
        source_instance_id="a-gateway-failing",
    )


def compiled(spec: ScenarioSpec) -> BuildPlan:
    return compile_scenario(spec, reference_capability_manifest(), plugins={POLICY_KEY: POLICY})


def _bridge(plan: BuildPlan) -> TickBatchedControlBridge:
    return TickBatchedControlBridge(
        plan, {POLICY_KEY: POLICY}, plugins={POLICY_KEY: HandoverA3Policy()}
    )


def _hand_to_engine(
    adapter: ReferenceDiscreteEventAdapter, commits: Sequence[ScheduledKnobCommit]
) -> None:
    for commit in commits:
        adapter.apply_knob_commit(commit)


def _run_of(
    actions: list[tuple[float, ControlAction]],
    events: Sequence[TraceEvent],
    records: Sequence[PacketEventRecord],
    views: dict[str, SimViewSnapshot],
) -> Run:
    handovers = [
        (
            event.sim_time_s,
            event.target_id[len("node:") :],
            str(event.payload["previous_station_id"]),
            str(event.payload["target_station_id"]),
            str(event.payload["reason"]),
        )
        for event in events
        if event.event_kind == HANDOVER_EVENT
    ]
    knobs = [
        (event.sim_time_s, event.target_id, str(event.payload["knob_id"]))
        for event in events
        if event.event_kind == KNOB_APPLIED_EVENT
    ]
    return Run(actions, handovers, tuple(records), knobs, views)


def _actions_of(bridge: TickBatchedControlBridge) -> list[tuple[float, ControlAction]]:
    return [
        (entry.sim_time_s, action) for entry in bridge.replay_entries() for action in entry.actions
    ]


def driven_on_engine(spec: ScenarioSpec, faults: Faults | None = None) -> Run:
    """Run ``spec`` on the reference engine. With the policy bound, the engine is stepped to
    each of the plan's decision instants and the control bridge asks the policy there; what the
    policy wrote, then the faults of the test, are handed to the engine. Without it the engine
    is stepped alone, and only the faults reach it."""
    plan = compiled(spec)
    failures = dict(faults or {})
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, spec.base_seed)
    try:
        actions: list[tuple[float, ControlAction]] = []
        if spec.plugin_bindings:
            bridge = _bridge(plan)
            try:
                cursor = 0.0
                while (instant := bridge.next_decision_time(cursor, spec.duration_s)) is not None:
                    adapter.step_until(instant)
                    _hand_to_engine(adapter, bridge.execute_decision_point(instant, adapter))
                    _hand_to_engine(adapter, failures.get(instant, ()))
                    cursor = instant
                actions = _actions_of(bridge)
            finally:
                bridge.close()
        else:
            for at_s in sorted(failures):
                adapter.step_until(at_s)
                _hand_to_engine(adapter, failures[at_s])
        adapter.step_until(spec.duration_s)
        targets = [f"node:{node_id}" for node_id in sorted(spec.nodes)]
        return _run_of(
            actions,
            adapter.collect_trace_events(),
            adapter.collect_results().packet_records,
            adapter.snapshot_views(targets),
        )
    finally:
        adapter.close()


def driven_by_runner(store: SqliteArtifactStore, spec: ScenarioSpec) -> Run:
    """Run ``spec`` through ``run_simulation``: the runner steps the engine and the control
    bridge at the plan's decision instants and archives the run in ``store``."""
    plan = compiled(spec)
    store.save_build_plan(plan)
    hook = BridgeHook(bridge=_bridge(plan))
    manifest: RunManifest = run_simulation(
        plan, ReferenceDiscreteEventAdapter(), store, control_hook=hook
    )

    def archived(category: str) -> Path:
        sha256 = manifest.artifact_checksums[category]
        return store.verify_file_sha256(trace_uri(category, sha256), sha256)

    return _run_of(
        _actions_of(hook.bridge),
        read_event_trace_parquet(archived("event_trace")),
        read_packet_trace_parquet(archived("packet_trace")),
        {},
    )


# -- through the contract, with views shaped as the engine writes them ----------------------------


@dataclass(frozen=True)
class _NothingOnTheBlackboard:
    def get(self, target_id: str, topic: str, default: Any = None) -> Any:
        return default

    def snapshot(self) -> dict[str, Any]:
        return {}


@dataclass(frozen=True)
class _NoDraws:
    """A stream the policy has no use for: the first draw from it fails the test."""

    stream_id = "peer-gateway-handover-test"

    def random(self) -> float:
        raise AssertionError("the A3 policy has no use for a random number")

    def uniform(self, low: float, high: float) -> float:
        raise AssertionError("the A3 policy has no use for a random number")

    def gauss(self, mu: float, sigma: float) -> float:
        raise AssertionError("the A3 policy has no use for a random number")

    def integers(self, low: int, high: int) -> int:
        raise AssertionError("the A3 policy has no use for a random number")

    def fork(self, sub_key: str) -> DeterministicRng:
        raise AssertionError("the A3 policy has no use for a random number")


_NOTHING: ReadOnlyBlackboard = _NothingOnTheBlackboard()
_NO_DRAWS: DeterministicRng = _NoDraws()


@dataclass
class Drive:
    """A hand-driven run of the policy through its contract: each batch's views go in, and every
    action that came back and the state the policy returned are kept."""

    policy: HandoverA3Policy
    params: dict[str, Any] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)
    actions: list[tuple[float, ControlAction]] = field(default_factory=list)

    def at(self, at_s: float, views: dict[str, SimViewSnapshot]) -> list[ControlAction]:
        actions, states, _ = self.policy.on_tick_batch(
            at_s,
            views,
            {CENTRALIZED_STATE_KEY: self.state},
            _NOTHING,
            {CENTRALIZED_STATE_KEY: _NO_DRAWS},
            self.params,
        )
        self.state = states[CENTRALIZED_STATE_KEY]
        found = [actions[target_id] for target_id in sorted(actions)]
        self.actions.extend((at_s, action) for action in found)
        return found


def node_view(
    node_id: str,
    *,
    roles: Sequence[NodeRole] | None,
    serving: str | None,
    heard: Mapping[str, float],
    linked: Sequence[str],
    at_s: float = 0.0,
) -> SimViewSnapshot:
    """A node's view in the shape the engine writes it: what the node is, the station that
    serves it, what it hears of the stations around it and the nodes it is linked to.

    ``roles`` is empty for a view that does not say what the node is. A view the scope does not
    hold at all is simply left out of the batch.
    """
    extra: dict[str, Any] = {
        "neighbor_rsrp_dbm": dict(heard),
        "neighbor_rsrq_db": {station: level - 6.0 for station, level in heard.items()},
        "neighbor_doppler_hz": dict.fromkeys(heard, 0.0),
        "serving_node_id": serving,
        "handover_count": 0,
        "node_enabled": True,
        "measurement_time_s": at_s,
    }
    if roles is not None:
        extra["roles"] = [role.value for role in roles]
    return SimViewSnapshot(
        sim_time_s=at_s,
        target_id=f"node:{node_id}",
        active_neighbors=tuple(linked),
        extra=extra,
    )


def decided_as(actions: Sequence[ControlAction]) -> list[tuple[str, str]]:
    """``(which node is handed over, to which station)``, by node id."""
    return [
        (action.target_id[len("node:") :], str(action.knob_writes[NEXT_HOP]["next_hop_node_id"]))
        for action in actions
    ]


# -- readers of a run ----------------------------------------------------------


def first_hops(run: Run, flow_id: str) -> list[tuple[float, str, bool]]:
    """``(when, which node, delivered)`` of every hop the source of ``flow_id`` sent itself."""
    return [
        (record.sim_time_s, record.dst_node_id, bool(record.delivered_hop))
        for record in run.records
        if record.lineage.flow_id == flow_id and record.lineage.hop_id == 0
    ]


def delivered_after(run: Run, flow_id: str, at_s: float) -> int:
    """How many packets of ``flow_id`` that set out after ``at_s`` reached their destination."""
    return sum(
        1
        for record in run.records
        if record.lineage.flow_id == flow_id and record.delivered_e2e and record.sim_time_s > at_s
    )


def sent_between(
    run: Run, flow_id: str, *, after_s: float, before_s: float
) -> list[tuple[float, str]]:
    """``(when, which node)`` of the hops the source of ``flow_id`` sent itself between two
    instants."""
    return [
        (at_s, station)
        for at_s, station, _ in first_hops(run, flow_id)
        if after_s < at_s < before_s
    ]


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteArtifactStore]:
    """An authoritative store with nothing registered yet."""
    with SqliteArtifactStore(tmp_path / "store") as opened:
        yield opened


# -- through the contract ------------------------------------------------------


def test_a_broad_control_scope_hands_over_its_terminal_and_never_a_gateway_or_a_relay_in_it() -> (
    None
):
    """The ``Control Scope`` holds two gateways, a relay and a terminal. Every forwarding node's
    view names the station that serves it and a peer it hears 10 dB louder: were it a terminal,
    the policy would hand it over to that peer and write its routing. Written on two gateways
    that forward for each other, an override naming the other as the next hop of every packet
    sends that packet back and forth between them. Only the terminal is handed over.

    The reference engine measures at terminals and at monitors alone, so a gateway's view names
    a station but carries no readings: a run on that engine cannot tell this rule from its
    absence. These views are in the engine's shape with readings added, which nothing in the
    view contract forbids another engine backend from giving.
    """
    drive = Drive(HandoverA3Policy(), {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0})
    views = {
        "node:gw1": node_view(
            "gw1",
            roles=(NodeRole.GATEWAY,),
            serving="gw2",
            heard={"gw2": -80.0, "r3": -70.0},
            linked=("gw2", "r3", "ue1"),
        ),
        "node:gw2": node_view(
            "gw2",
            roles=(NodeRole.GATEWAY,),
            serving="gw1",
            heard={"gw1": -80.0, "r3": -70.0},
            linked=("gw1", "r3", "ue1"),
        ),
        "node:r3": node_view(
            "r3",
            roles=(NodeRole.RELAY,),
            serving="gw1",
            heard={"gw1": -80.0, "gw2": -70.0},
            linked=("gw1", "gw2", "ue1"),
        ),
        "node:ue1": node_view(
            "ue1",
            roles=(NodeRole.TERMINAL,),
            serving="gw1",
            heard={"gw1": -80.0, "gw2": -70.0},
            linked=("gw1", "gw2"),
        ),
    }

    found = drive.at(0.0, views)

    assert decided_as(found) == [("ue1", "gw2")]
    write = found[0].knob_writes[NEXT_HOP]
    assert (write["dst_node_id"], write["next_hop_node_id"]) == (EVERY_DESTINATION, "gw2")


@pytest.mark.parametrize(
    ("neighbour", "roles", "station"),
    [
        ("ue2", (NodeRole.TERMINAL,), None),
        ("gw2", (NodeRole.GATEWAY,), "gw2"),
        ("r2", (NodeRole.RELAY,), "r2"),
        ("bs2", (), "bs2"),
        ("bs3", None, "bs3"),
    ],
    ids=["terminal", "gateway", "relay", "a-view-that-says-nothing", "no-view-in-the-scope"],
)
def test_a_terminal_is_handed_over_only_to_a_base_station_that_is_another_node(
    neighbour: str, roles: Sequence[NodeRole] | None, station: str | None
) -> None:
    """``ue1`` is served by ``gw1`` and linked to one other node, which it hears 20 dB louder:
    were that node a ``Base Station``, Event A3 would hold from the first batch. What the scope
    says of the node decides whether it is one. On the ground a ``Base Station`` is a gateway or
    a relay; a terminal is not one, and is never handed over to. When the scope says nothing —
    it holds no view of the node, or a view that does not say what the node is — the node is
    taken for a station, as the stations of a scope that holds terminals alone always were.
    """
    drive = Drive(HandoverA3Policy(), {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0})
    views: dict[str, SimViewSnapshot] = {
        "node:ue1": node_view(
            "ue1",
            roles=(NodeRole.TERMINAL,),
            serving="gw1",
            heard={"gw1": -80.0, neighbour: -60.0},
            linked=("gw1", neighbour),
        )
    }
    if roles is not None:
        views[f"node:{neighbour}"] = node_view(
            neighbour, roles=roles, serving="gw1", heard={"gw1": -80.0}, linked=("ue1",)
        )

    found = drive.at(0.0, views)

    assert decided_as(found) == ([] if station is None else [("ue1", station)])


def test_a_terminal_is_never_handed_over_to_itself() -> None:
    """``ue1``'s own id is among the stations it is said to hear, the loudest of them, and among
    the nodes it is linked to. Its view does not say what it is, so nothing but its own id keeps
    the policy from choosing it. The station left, ``gw2``, is weaker than the serving ``gw1``:
    nothing is handed over."""
    drive = Drive(HandoverA3Policy(), {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0})
    view = node_view(
        "ue1",
        roles=(),
        serving="gw1",
        heard={"gw1": -80.0, "gw2": -85.0, "ue1": -60.0},
        linked=("gw1", "gw2", "ue1"),
    )

    assert drive.at(0.0, {"node:ue1": view}) == []
    assert drive.actions == []


@pytest.mark.parametrize(
    ("gw3_level_dbm", "expected"), [(-69.0, "gw3"), (-70.0, "gw2")], ids=["louder", "heard-alike"]
)
def test_with_several_gateways_in_the_scope_every_destination_goes_to_the_peer_gateway_that_wins(
    gw3_level_dbm: float, expected: str
) -> None:
    """No ``destination_node_id`` is given and the scope holds three gateways: no single gateway
    is the one the terminal's traffic is bound for, so the override redirects every destination.
    The next hop is the peer gateway heard loudest, and of two heard alike the one whose id comes
    first: in whatever order the dictionaries reach the policy."""
    outcomes: list[tuple[str, dict[str, Any]]] = []
    for backwards in (False, True):
        drive = Drive(HandoverA3Policy(), {"time_to_trigger_s": 0.0, "min_time_of_stay_s": 0.0})
        levels = [("gw2", -70.0), ("gw3", gw3_level_dbm)]
        stations = ["gw1", "gw2", "gw3"]
        if backwards:
            levels.reverse()
            stations.reverse()
        views = {
            f"node:{gateway}": node_view(
                gateway, roles=(NodeRole.GATEWAY,), serving=None, heard={}, linked=()
            )
            for gateway in stations
        }
        views["node:ue1"] = node_view(
            "ue1",
            roles=(NodeRole.TERMINAL,),
            serving="gw1",
            heard={"gw1": -80.0, **dict(levels)},
            linked=tuple(stations),
        )

        (action,) = drive.at(0.0, views)
        outcomes.append((action.target_id, action.knob_writes))

    assert outcomes[0] == outcomes[1]
    assert outcomes[0][0] == "node:ue1"
    write = outcomes[0][1][NEXT_HOP]
    assert (write["dst_node_id"], write["next_hop_node_id"]) == (EVERY_DESTINATION, expected)


def test_a_handover_still_waited_for_is_decided_again_once_its_station_has_been_silent() -> None:
    """The policy hands ``ue1`` over to ``gw2`` and the engine has not moved the terminal yet.
    ``gw2`` then goes silent: ``gw3`` is not stronger than ``gw1`` by the hysteresis, so nothing
    is handed over. ``gw2`` is heard again. A handover waited for is behind the policy once the
    station it named can no longer be handed over; otherwise ``gw2`` would be taken for still
    waited for and the terminal never handed to it, although Event A3 holds."""
    drive = Drive(HandoverA3Policy(), {"time_to_trigger_s": 0.2, "min_time_of_stay_s": 0.0})

    def views(gw2_level_dbm: float | None) -> dict[str, SimViewSnapshot]:
        heard = {"gw1": -80.0, "gw3": -79.0}
        if gw2_level_dbm is not None:
            heard["gw2"] = gw2_level_dbm
        return {
            "node:ue1": node_view(
                "ue1",
                roles=(NodeRole.TERMINAL,),
                serving="gw1",
                heard=heard,
                linked=tuple(heard),
            )
        }

    assert drive.at(0.0, views(-70.0)) == []  # Event A3 holds for gw2 from this batch on
    assert decided_as(drive.at(0.2, views(-70.0))) == [("ue1", "gw2")]
    assert drive.at(0.4, views(None)) == []  # gw2 went silent before the engine applied it
    assert drive.at(0.6, views(-70.0)) == []  # gw2 is heard again: Event A3 holds from now on

    assert decided_as(drive.at(0.8, views(-70.0))) == [("ue1", "gw2")]


def test_a_terminal_is_handed_on_at_once_though_the_gateway_just_picked_went_silent_too() -> None:
    """``gw1``, serving ``ue1``, goes silent: the policy hands ``ue1`` to ``gw2``, the loudest
    station left, without waiting for the time to trigger or the time of stay. Before the engine
    moves the terminal, ``gw2`` goes silent too. The handover to ``gw2`` does not hold ``ue1``
    there: on the next batch it is handed to ``gw3``. With no station left to go to, nothing is
    handed over; when a station is heard again, the terminal goes to it at once."""
    drive = Drive(HandoverA3Policy(), {"time_to_trigger_s": 5.0, "min_time_of_stay_s": 5.0})

    def views(heard: Mapping[str, float]) -> dict[str, SimViewSnapshot]:
        return {
            "node:ue1": node_view(
                "ue1",
                roles=(NodeRole.TERMINAL,),
                serving="gw1",
                heard=heard,
                linked=tuple(heard),
            )
        }

    (first,) = drive.at(0.0, views({"gw2": -70.0, "gw3": -78.0}))
    (second,) = drive.at(0.2, views({"gw3": -78.0}))
    assert drive.at(0.4, views({})) == []
    (third,) = drive.at(0.6, views({"gw2": -70.0}))

    decided = [decided_as([action])[0][1] for action in (first, second, third)]
    assert decided == ["gw2", "gw3", "gw2"]
    assert all("silent" in action.reason for action in (first, second, third))


NOT_A_NUMBER = float("nan")
INFINITE = float("inf")


@pytest.mark.parametrize(
    ("params", "parameter"),
    [
        ({"hysteresis_db": NOT_A_NUMBER}, "hysteresis_db"),
        ({"hysteresis_db": True}, "hysteresis_db"),
        ({"time_to_trigger_s": -1.0}, "time_to_trigger_s"),
        ({"min_time_of_stay_s": False}, "min_time_of_stay_s"),
        ({"min_target_rsrp_dbm": INFINITE}, "min_target_rsrp_dbm"),
    ],
    ids=["nan", "bool", "negative", "bool-stay", "infinite"],
)
def test_a_parameter_that_is_not_a_usable_number_is_refused(
    params: dict[str, Any], parameter: str
) -> None:
    """A threshold that is NaN, infinite, a bool or negative would decide nothing, or anything:
    it is refused before a batch is decided."""
    views = {
        "node:ue1": node_view(
            "ue1", roles=(NodeRole.TERMINAL,), serving="gw1", heard={"gw1": -80.0}, linked=()
        )
    }

    with pytest.raises(SchemaValidationError, match=parameter):
        Drive(HandoverA3Policy(), params).at(0.0, views)


# -- on the reference engine ---------------------------------------------------


def when_a3_starts() -> float:
    """When ``ue1`` of ``two_gateways`` first hears ``gw2`` 3 dB stronger than ``gw1``.

    Both gateways stand 20 m high and the terminal 1.5 m, so the margin is set by the ratio of
    the two distances. The place on the road where it reaches 3 dB is found by bisection, and
    the terminal covers the road at 40 m/s from ``x = 40`` m.
    """

    def margin_db(x_m: float) -> float:
        return 30.0 * math.log10(math.hypot(x_m, 18.5) / math.hypot(200.0 - x_m, 18.5))

    low, high = 100.0, 200.0  # the margin is 0 dB at x = 100 m and grows towards gw2
    for _ in range(80):
        middle = (low + high) / 2.0
        if margin_db(middle) < 3.0:
            low = middle
        else:
            high = middle
    return (low - 40.0) / 40.0


def test_a_terminal_driving_into_the_peer_gateway_s_cell_reaches_its_gateway_over_the_backhaul(
    store: SqliteArtifactStore,
) -> None:
    """``ue1`` is handed from ``gw1`` to ``gw2`` once Event A3 has held for the trigger time.
    From then on its packets for ``gw1`` go to ``gw2``, and on to ``gw1`` over the peer
    backhaul: two hops and never more. ``gw1``, where they end, sends none of them back."""
    scene = two_gateways()
    trigger_s = 1.0

    run = driven_by_runner(store, scene.build(params={"time_to_trigger_s": trigger_s}))

    ((decided_at, action),) = run.actions
    ((moment, terminal, previous, target, reason),) = run.handovers
    assert (terminal, previous, target) == ("ue1", "gw1", "gw2")
    assert "A3" in reason
    # Not before gw2 has been 3 dB stronger than gw1 for the trigger time, and within one
    # decision period and one frame after.
    entered = when_a3_starts()
    assert entered + trigger_s - 1e-6 <= moment
    assert moment <= entered + trigger_s + DECISION_MS / 1000.0 + FRAME_S
    assert decided_at <= moment <= decided_at + FRAME_S
    assert action.target_id == "node:ue1"
    write = action.knob_writes[NEXT_HOP]
    assert (write["dst_node_id"], write["next_hop_node_id"]) == (EVERY_DESTINATION, "gw2")

    # Before the handover every packet of the terminal went to gw1 on one hop ...
    flow = "to-first-gateway"
    hops = first_hops(run, flow)
    assert {station for at_s, station, _ in hops if at_s < moment - 1e-9} == {"gw1"}
    assert not [
        record
        for record in run.records
        if record.lineage.hop_id == 1 and record.sim_time_s < moment
    ]
    # ... and after it every one went to gw2 and was carried on to gw1 by gw2 alone.
    after = [(station, delivered) for at_s, station, delivered in hops if at_s > moment + 0.02]
    assert after and set(after) == {("gw2", True)}
    onwards = [
        (record.src_node_id, record.dst_node_id, bool(record.delivered_hop))
        for record in run.records
        if record.lineage.hop_id == 1 and record.sim_time_s > moment + 0.02
    ]
    assert onwards and set(onwards) == {("gw2", "gw1", True)}
    assert max(record.lineage.hop_id for record in run.records) == 1
    assert not [record for record in run.records if record.src_node_id == "gw1"]
    assert delivered_after(run, flow, moment + 0.02) >= len(after) > 0


def test_a_broad_control_scope_never_hands_a_gateway_over_and_two_runs_agree() -> None:
    """Every node of the scene is in the policy's ``Control Scope``, which makes the policy the
    one writer of ``routing.next_hop`` on the gateways too. It writes it on the terminal alone:
    the only ``Cell Handover`` is the terminal's, no routing commit lands on a gateway, and each
    gateway's own count of handovers stays at zero. No node of the scene is a relay. Two runs of
    the scene give the same actions, the same handovers and the same hops: the policy keeps what
    it remembers in the state the platform hands back to it, so the second run starts where the
    first did."""
    spec = two_gateways(duration_s=3.4).build()

    owners = compiled(spec).scoped_knob_owners
    assert [owners[f"node:{gateway}::routing.next_hop"] for gateway in ("gw1", "gw2")] == [
        "handover",
        "handover",
    ]
    run, again = driven_on_engine(spec), driven_on_engine(spec)

    assert [action.target_id for _, action in run.actions] == ["node:ue1"]
    assert [target for _, target, knob in run.knobs if knob == NEXT_HOP] == ["node:ue1"]
    assert [(terminal, previous, target) for _, terminal, previous, target, _ in run.handovers] == [
        ("ue1", "gw1", "gw2")
    ]
    for gateway in ("gw1", "gw2"):
        extra = run.views[f"node:{gateway}"].extra
        assert (extra["roles"], extra["handover_count"]) == (["gateway"], 0)
    assert {role for view in run.views.values() for role in view.extra["roles"]} == {
        "gateway",
        "terminal",
    }
    assert (run.actions, run.handovers, run.records) == (
        again.actions,
        again.handovers,
        again.records,
    )


def test_a_terminal_whose_gateway_is_switched_off_is_handed_to_the_peer_gateway_at_once() -> None:
    """``gw1`` is switched off at 2.0 s while it serves ``ue1``. The time to trigger and the
    time of stay are both 5 s, and neither is waited for: at the next decision ``ue1`` is handed
    to ``gw2``, the one station it has left. From then on its packets for ``ue2`` go to ``gw2``,
    and on to ``ue2``: two hops, as before the failure. Without the policy the terminal stays
    with the gateway that was switched off."""
    params = {"time_to_trigger_s": 5.0, "min_time_of_stay_s": 5.0}
    failures = {2.0: [switched_off("gw1", 2.0)]}

    run = driven_on_engine(gateway_failure().build(params=params), failures)

    ((moment, terminal, previous, target, reason),) = run.handovers
    assert (terminal, previous, target) == ("ue1", "gw1", "gw2")
    assert "silent" in reason
    # One decision after the gateway went off, and one frame for the handover to take effect.
    due = 2.0 + DECISION_MS / 1000.0
    assert due - 1e-9 <= moment <= due + FRAME_S
    flow = "to-peer"
    after = [
        (station, delivered)
        for at_s, station, delivered in first_hops(run, flow)
        if at_s > moment + 0.02
    ]
    assert after and set(after) == {("gw2", True)}
    onwards = [
        (record.src_node_id, record.dst_node_id, bool(record.delivered_hop))
        for record in run.records
        if record.lineage.hop_id == 1 and record.sim_time_s > moment + 0.02
    ]
    assert onwards and set(onwards) == {("gw2", "ue2", True)}
    assert max(record.lineage.hop_id for record in run.records) == 1
    assert delivered_after(run, flow, moment + 0.02) >= len(after) > 0
    extra = run.views["node:ue1"].extra
    assert (extra["serving_node_id"], extra["handover_count"]) == ("gw2", 1)

    unmanaged = driven_on_engine(gateway_failure().build(policy=False), failures)

    assert unmanaged.handovers == []
    assert unmanaged.views["node:ue1"].extra["serving_node_id"] == "gw1"


def test_a_terminal_is_handed_across_three_gateways_though_the_one_picked_went_silent() -> None:
    """``gw1`` is switched off at 2.0 s: at the next decision ``ue1`` is handed to ``gw2``, the
    louder of the two stations it has left. Five milliseconds after that handover took effect
    ``gw2`` is switched off too. The handover to ``gw2`` does not hold ``ue1`` there: at the next
    decision it is handed to ``gw3``, the one station left, and its packets reach ``g0`` again.
    No more than one decision period and one frame pass between a gateway going silent and the
    terminal being handed to one in service."""
    params = {"time_to_trigger_s": 5.0, "min_time_of_stay_s": 5.0}
    failures = {2.0: [switched_off("gw1", 2.0)], 2.2: [switched_off("gw2", 2.205)]}

    run = driven_on_engine(gateway_chain().build(params=params), failures)

    assert [(terminal, previous, target) for _, terminal, previous, target, _ in run.handovers] == [
        ("ue1", "gw1", "gw2"),
        ("ue1", "gw2", "gw3"),
    ]
    first, second = [at_s for at_s, *_ in run.handovers]
    assert all("silent" in reason for *_, reason in run.handovers)
    assert 2.0 + DECISION_MS / 1000.0 - 1e-9 <= first <= 2.2 + FRAME_S
    assert 2.2 + DECISION_MS / 1000.0 - 1e-9 <= second <= 2.4 + FRAME_S
    flow = "to-core"
    # Through gw1 while it served the terminal, through gw2 while that did, and through gw3 from
    # the second handover on, each packet going on to g0.
    assert {station for _, station in sent_between(run, flow, after_s=0.0, before_s=2.0)} == {"gw1"}
    assert {station for _, station in sent_between(run, flow, after_s=2.21, before_s=2.4)} == {
        "gw2"
    }
    after = [
        (station, delivered)
        for at_s, station, delivered in first_hops(run, flow)
        if at_s > second + FRAME_S
    ]
    assert after and set(after) == {("gw3", True)}
    assert delivered_after(run, flow, second + FRAME_S) >= len(after) > 0
    assert max(record.lineage.hop_id for record in run.records) <= 2
    extra = run.views["node:ue1"].extra
    assert (extra["serving_node_id"], extra["handover_count"]) == ("gw3", 2)
    # g0 is a gateway whose own serving station, gw1, was switched off: it was left alone.
    assert "node:g0" not in [action.target_id for _, action in run.actions]
