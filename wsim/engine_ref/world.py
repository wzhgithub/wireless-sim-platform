"""The simulation world of the reference engine: a deterministic discrete-event kernel.

One :class:`SimulationWorld` owns the complete, isolated state of one run. It advances virtual
time through an event heap whose entries are totally ordered by ``(time, priority, sequence)``,
so the same scenario, seed and control decisions always produce the same events, the same
packet records and the same RNG draws. Nothing here reads a clock or a global generator.

Event handlers live in focused modules, each taking the world as its first argument:
:mod:`~wsim.engine_ref.traffic` (flow packets, routing, lineage accounting),
:mod:`~wsim.engine_ref.mac` (TDMA and CSMA, transmission start and completion),
:mod:`~wsim.engine_ref.interference` (``Interference Coupling`` bookkeeping),
:mod:`~wsim.engine_ref.faults` (jammers, faults, ``DISCRETE_EVENT_STREAM`` events),
:mod:`~wsim.engine_ref.knob_runtime` (Control Knob commits),
:mod:`~wsim.engine_ref.measurements` (what a node measures of the stations around it) and
:mod:`~wsim.engine_ref.satellites` (``Satellite Node`` s, what the ground observes of them, and
when they couple; ADR-0015).
"""

from __future__ import annotations

import heapq
import math
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol

import numpy as np
import numpy.typing as npt

from wsim.compiler import target_level_of
from wsim.contracts import (
    BuildPlan,
    ChannelAuthorityMode,
    ControlKnobSpec,
    DataAlignmentPolicy,
    EngineExecutionError,
    FailureReasonCode,
    KnobTargetLevel,
    NodeRole,
    PacketEventRecord,
    PacketLineage,
    RadioInterfaceSpec,
    ResourceNotFoundError,
    ScenarioSpec,
    SimulationMetricsSummary,
    SimulationRunOutput,
    SimViewSnapshot,
    TrafficFlowSpec,
)
from wsim.contracts.twin import HandoverEventRecord, PrbAllocationEntry
from wsim.engine_ref import measurements, ntn_timing, prb, satellites
from wsim.engine_ref.adjudication import PhyConfig, UnifiedAdjudicationChain, WantedChannel
from wsim.engine_ref.channel import ChannelAuthority
from wsim.engine_ref.dual_graph import (
    CouplingEdge,
    InterferenceCouplingGraph,
    LogicalLink,
    LogicalLinkGraph,
)
from wsim.engine_ref.ir_readers import (
    AntennaGainGrid,
    ChannelTraceStore,
    EphemerisTraceStore,
    PerLookupTable,
    StreamEvent,
    TrajectoryTraceStore,
)
from wsim.engine_ref.ntn_timing import InterfaceTiming, SentTiming
from wsim.engine_ref.orbits import EARTH_RADIUS_M, SatelliteState
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS, InterfererInterval, unit_vectors
from wsim.engine_ref.primitives import (
    AntennaModel,
    CsmaParams,
    JammerWaveform,
    LinearMobility,
    MobilityModel,
    OrbitMobility,
    PrbOfdmaParams,
    RandomWaypointMobility,
    TdmaParams,
    TrafficModel,
    TrajectoryMobility,
    TxOnlyParams,
    UlGrantParams,
    WaypointMobility,
    build_antenna,
    build_mac,
    build_mobility,
)
from wsim.runtime.lineage import PacketLineageTracker
from wsim.runtime.trace import TraceEvent, packet_record_order
from wsim.store.rng import SeededRng

if TYPE_CHECKING:
    from wsim.engine_ref import inter_satellite

NDArrayF = npt.NDArray[np.float64]

#: Node roles that forward a packet between their Radio Interfaces, adjudicating a hop at each.
FORWARDING_ROLES = (NodeRole.RELAY, NodeRole.GATEWAY)
# Event priorities inside one timestamp: state changes, completions, the arrival of a signal,
# starts, traffic arrivals.
PRIORITY_STATE = 0
PRIORITY_COMPLETION = 1
PRIORITY_SIGNAL = 2
PRIORITY_START = 3
PRIORITY_ARRIVAL = 4

#: ``event_kind`` of the engine event that traces the arrival of a signal at the Radio Interface
#: it was sent to, when a scenario names a ``Constellation`` and the signal travels (ADR-0015).
SIGNAL_ARRIVED_EVENT = "signal_arrived"
#: Event kinds of the heap: a reception begins where the signal arrives, and ends where its
#: transmission ends moved by the same delay.
RX_BEGIN_EVENT = "rx_begin"
RX_END_EVENT = "rx_end"
#: The event kinds whose payload is a transmission.
TRANSMISSION_EVENTS = frozenset({"tx_end", RX_BEGIN_EVENT, RX_END_EVENT})


@dataclass(frozen=True)
class LoadedIrs:
    """Every ``Materialized IR`` of a ``BuildPlan``, loaded into its engine reader."""

    antenna_grids: dict[str, AntennaGainGrid] = field(default_factory=dict)
    per_tables: dict[str, PerLookupTable] = field(default_factory=dict)
    trace_stores: tuple[ChannelTraceStore, ...] = ()
    events: tuple[StreamEvent, ...] = ()
    trajectory_stores: dict[str, TrajectoryTraceStore] = field(default_factory=dict)
    ephemeris_stores: dict[str, EphemerisTraceStore] = field(default_factory=dict)


class PacketStore(Protocol):
    """What the engine needs of a Radio Interface's packets waiting for transmission.

    Packets join at the end and are taken in the order they queued. Most interfaces keep a list;
    one that schedules ``Physical Resource Blocks``, or that waits for a station to grant them,
    keeps :class:`~wsim.engine_ref.prb.LinkQueues`, which also hands out the first packet of one
    link without walking the rest.
    """

    def append(self, packet: QueuedPacket) -> None: ...

    def pop(self, index: int = 0) -> QueuedPacket: ...

    def clear(self) -> None: ...

    def extend(self, packets: Iterable[QueuedPacket]) -> None: ...

    def __len__(self) -> int: ...

    def __iter__(self) -> Iterator[QueuedPacket]: ...


@dataclass
class RunTally:
    """What a run produced before the checkpoint it was resumed from, counted.

    A run resumed from a checkpoint holds the packet records and engine events it made from the
    checkpoint on; the checkpoint keeps what came before as counts and sums, so that the results
    of the resumed run still describe the whole run without carrying its whole history.
    """

    packet_records: int = 0
    engine_events: int = 0
    failure_reasons: dict[str, int] = field(default_factory=dict)
    sinr_sum_db: float = 0.0
    sinr_count: int = 0
    packets_generated: int = 0
    packets_delivered: int = 0
    hop_successes: int = 0
    #: Sum over the delivered flow packets of the time from generation to delivery, in seconds.
    latency_sum_s: float = 0.0
    handovers: int = 0
    prb_allocations: int = 0

    @property
    def is_empty(self) -> bool:
        """True of the tally of a run that was never resumed: it counts nothing."""
        return not (
            self.packet_records
            or self.engine_events
            or self.failure_reasons
            or self.sinr_count
            or self.packets_generated
            or self.packets_delivered
            or self.hop_successes
            or self.handovers
            or self.prb_allocations
        )


def _make_ephemeris_sampler(
    store: EphemerisTraceStore, node_id: str
) -> Callable[[float], SatelliteState | None]:
    def _sample(at_s: float) -> SatelliteState | None:
        return store.state_at(node_id, at_s)

    return _sample


def _make_trajectory_sampler(
    store: TrajectoryTraceStore, node_id: str
) -> Callable[[float], tuple[NDArrayF, NDArrayF, tuple[float, float, float] | None] | None]:
    def _sample(
        at_s: float,
    ) -> tuple[NDArrayF, NDArrayF, tuple[float, float, float] | None] | None:
        return store.sample(node_id, at_s)

    return _sample


def _packet_list() -> list[QueuedPacket]:
    """An empty queue of waiting packets: a list, for every interface that is not a PRB one."""
    return []


@dataclass
class QueuedPacket:
    """A flow packet waiting at a node, carrying its lineage on the current hop."""

    lineage: PacketLineage
    dst_node_id: str
    size_bytes: int
    mcs: int
    generated_at_s: float
    link: LogicalLink | None = None
    #: The first slot of the transmitting Radio Interface's frame in which the packet may be sent,
    #: where the interface declares the timing of Release 17 (ADR-0015, "The timing of the radio
    #: interface"); ``None`` when any slot may carry it.
    earliest_slot: int | None = None

    def with_lineage(self, lineage: PacketLineage, link: LogicalLink | None = None) -> QueuedPacket:
        return replace(self, lineage=lineage, link=link)

    def with_earliest_slot(self, earliest_slot: int | None) -> QueuedPacket:
        """The packet bound for the slot it may next be sent in, under the timing of Release 17."""
        return replace(self, earliest_slot=earliest_slot)


@dataclass(eq=False)
class Transmission:
    """One over-the-air emission: a data packet or a jammer waveform.

    ``delay_s`` is the time its signal takes to reach the Radio Interface it is sent to: the range
    over the speed of light, summed over the legs of a ``Transparent Payload``. It is zero in a
    scenario that names no ``Constellation``, where a signal arrives as it is sent. The reception
    it causes begins at ``arrival_s`` and ends at ``arrival_end_s``.
    """

    kind: str  # "data" or "jam"
    src: InterfaceRuntime
    start_s: float
    end_s: float
    dst: InterfaceRuntime | None = None
    packet: QueuedPacket | None = None
    mcs: int = 0
    is_jammer: bool = False
    reception: Reception | None = None
    #: Set when the transmission was ended before its airtime was over. Its ``tx_end`` event
    #: may still be waiting in the queue, and does nothing when it fires.
    finished: bool = False
    delay_s: float = 0.0
    #: When its source stopped radiating it — the end of its airtime, or the instant it was cut
    #: short — and ``None`` while it is on the air. Where the signal travels, what it radiated
    #: keeps arriving for a delay after this.
    stopped_s: float | None = None
    #: The timing of Release 17 the transmission was sent under, where its source declares it: the
    #: slot it was sent in and what times a feedback or a retransmission from it.
    timing: SentTiming | None = None
    #: Opt-in sub-band OFDMA frequency allocation (``None`` for full interface bandwidth).
    subband_center_hz: float | None = None
    subband_bandwidth_hz: float | None = None

    @property
    def arrival_s(self) -> float:
        """When its signal reaches the Radio Interface it is sent to: its reception begins."""
        return self.start_s + self.delay_s

    @property
    def arrival_end_s(self) -> float:
        """When its signal has passed: the end of its transmission moved by its delay."""
        return self.end_s + self.delay_s


@dataclass(eq=False)
class Reception:
    """A receiver's view of one data transmission addressed to it.

    In a scenario that names a ``Constellation`` the reception begins when the signal arrives
    (:attr:`Transmission.arrival_s`), not when it is sent: until then ``mac_failure`` is undecided
    and ``receives`` is ``False``, and ``wanted`` holds the channel the packet was sent over, as it
    stood at the departure, for the day it is judged.
    """

    transmission: Transmission
    dst: InterfaceRuntime
    #: The MAC/topology condition that made reception impossible, if any.
    mac_failure: FailureReasonCode | None
    #: Whether the reception counts towards its receiver being busy.
    receives: bool = False
    interferers: dict[Transmission, InterfererInterval] = field(default_factory=dict)
    #: The wanted channel at the departure of the transmission, where the signal travels.
    wanted: WantedChannel | None = None


@dataclass
class JammerRuntime:
    """A ``JAMMER`` emission on one Radio Interface, inside its ``[start_s, stop_s)`` window."""

    jammer_id: str
    interface: InterfaceRuntime
    waveform: JammerWaveform
    start_s: float
    stop_s: float
    transmission: Transmission | None = None
    window_open: bool = False
    forced_enabled: bool | None = None
    #: Active stop deadline for reactive/follower EW profiles.
    ew_active_until_s: float = -1.0


@dataclass
class FlowRuntime:
    """A traffic flow; ``model`` is ``None`` when a Materialized Plugin supplies its packets."""

    spec: TrafficFlowSpec
    model: TrafficModel | None
    rng: SeededRng
    emitted: int = 0
    on_off_schedule: tuple[float, ...] = ()


@dataclass
class NodeRuntime:
    node_id: str
    role: NodeRole
    origin_m: NDArrayF
    mobility: MobilityModel
    interfaces: dict[str, InterfaceRuntime] = field(default_factory=dict)
    failed: bool = False
    #: ``node.enabled``: ``False`` keeps the node out of service, as a fault does.
    enabled: bool = True
    #: ``routing.next_hop`` overrides: final destination (or ``"*"`` for every destination) ->
    #: next-hop node (``None``: cleared).
    next_hop_overrides: dict[str, str | None] = field(default_factory=dict)
    #: ``Cell Handover`` the node has had: changes of its ``Serving Base Station``.
    handover_count: int = 0
    #: Virtual time until which this node pauses transmissions after a Satellite Handover.
    handover_resume_s: float = 0.0
    #: ``True`` for a ``Satellite Node`` of a constellation whose payload is transparent: it
    #: forwards a packet to the ground without judging it, and a route may pass through it.
    transparent_payload: bool = False
    #: ``True`` for a ``Satellite Node`` of a constellation whose payload is regenerative: it
    #: carries the ``Base Station`` on board, judges a packet where it arrives and forwards it
    #: on to its next leg by the rule of the constellation (ADR-0015;
    #: :mod:`wsim.engine_ref.inter_satellite`).
    regenerative_payload: bool = False

    @property
    def forwards(self) -> bool:
        # A Regenerative Payload is a Base Station: it forwards a packet between its Radio
        # Interfaces, judging a hop at each, as a relay on the ground does.
        return self.role in FORWARDING_ROLES or self.regenerative_payload

    @property
    def is_satellite(self) -> bool:
        """``True`` for a node whose place is the closed form of an ``Orbit``."""
        return isinstance(self.mobility, OrbitMobility)

    @property
    def in_service(self) -> bool:
        """``False`` while a fault or the ``node.enabled`` knob keeps the node out of service."""
        return not self.failed and self.enabled

    def position_at(self, sim_time_s: float) -> NDArrayF:
        return self.mobility.position_m(self.origin_m, sim_time_s)

    def velocity_at(self, sim_time_s: float) -> NDArrayF:
        """The node's velocity vector at ``sim_time_s``, in metres per second."""
        return self.mobility.velocity_at(self.origin_m, sim_time_s)


@dataclass
class InterfaceRuntime:
    """One mounted ``Radio Interface`` and its run state."""

    node: NodeRuntime
    interface_id: str
    spec: RadioInterfaceSpec
    antenna: AntennaModel
    mac: TdmaParams | CsmaParams | TxOnlyParams | PrbOfdmaParams | UlGrantParams
    channel_mode: ChannelAuthorityMode
    center_freq_hz: float
    tx_power_dbm: float
    # knob-owned state
    mcs_override: int | None = None
    pointing_az_deg: float = 0.0
    pointing_el_deg: float = 0.0
    tx_slots: tuple[int, ...] = ()
    # derived at build
    may_transmit: bool = False
    can_receive: bool = False
    noise_dbm: float = 0.0
    per_table: PerLookupTable | None = None
    chain: UnifiedAdjudicationChain | None = None
    policy: DataAlignmentPolicy = field(default_factory=DataAlignmentPolicy)
    jammer: JammerRuntime | None = None
    # run state
    queue: PacketStore = field(default_factory=_packet_list)
    current_tx: Transmission | None = None
    #: Active concurrent sub-band transmissions when ``ofdma_mode == "subband_concurrent"``.
    concurrent_txs: list[Transmission] = field(default_factory=list)
    receptions: int = 0
    opportunity_pending: bool = False
    #: Bumped whenever the TDMA slot table changes, to disarm opportunities armed on the
    #: previous grid.
    slot_table_epoch: int = 0
    busy_wait_s: float = 0.0
    #: Binary exponential backoff stage for CSMA when ``enable_beb`` is enabled.
    backoff_stage: int = 0
    #: Opt-in HARQ soft-combining buffer keyed by ``flow_packet_id`` -> ``(linear_sinr, attempts)``.
    harq_buffer: dict[str, tuple[float, int]] = field(default_factory=dict)
    rng: SeededRng | None = None
    #: Scheduler state of an interface that plans slots of blocks — one mounting
    #: ``mac.prb_ofdma.v1``, or a station mounting ``mac.ul_grant.v1``; ``None`` on every other.
    prb: prb.PrbState | None = None
    #: The timing of the radio interface of Release 17, where the interface declares it under
    #: ``ntn_timing`` of its MAC and the scenario names a ``Constellation`` (ADR-0015, "The timing
    #: of the radio interface"); ``None`` otherwise.
    timing: InterfaceTiming | None = None
    # observability of the most recent adjudication
    last_sinr_db: float | None = None
    last_interference_dbm: float | None = None
    last_noise_dbm: float | None = None
    last_rx_power_dbm: float | None = None
    last_sinr_time_s: float = -1.0
    adjudicated: int = 0
    failed_adjudications: int = 0

    @property
    def target_id(self) -> str:
        return f"iface:{self.node.node_id}:{self.interface_id}"

    @property
    def bandwidth_hz(self) -> float:
        return self.spec.bandwidth_hz

    @property
    def busy(self) -> bool:
        """True while the Radio Interface is transmitting (it can then not receive)."""
        return self.current_tx is not None or bool(self.concurrent_txs)

    @property
    def idle(self) -> bool:
        """True while the Radio Interface is neither transmitting nor receiving."""
        return self.current_tx is None and not self.concurrent_txs and self.receptions == 0

    @property
    def tx_psd_dbm_hz(self) -> float:
        return self.tx_power_dbm - 10.0 * math.log10(self.bandwidth_hz)

    @property
    def max_tx_attempts(self) -> int:
        if isinstance(self.mac, (TdmaParams, CsmaParams, PrbOfdmaParams, UlGrantParams)):
            return self.mac.max_tx_attempts
        return 1


class SimulationWorld:
    """The isolated state of one simulation run and the event loop that advances it."""

    def __init__(
        self,
        plan: BuildPlan,
        *,
        irs: LoadedIrs,
        seed: int,
        phy: PhyConfig,
        knobs: dict[str, ControlKnobSpec],
        coupling_refresh_interval_s: float,
        measurement_interval_s: float | None = None,
    ) -> None:
        self.plan = plan
        self.scenario: ScenarioSpec = plan.expanded_scenario
        self.phy = phy
        self.seed = seed
        self.knobs = knobs
        self.coupling_refresh_interval_s = coupling_refresh_interval_s
        #: Period of the neighbour measurements, or ``None`` to measure on demand.
        self.measurement_interval_s = measurement_interval_s
        #: The neighbour measurements taken so far (see :mod:`wsim.engine_ref.measurements`).
        self.measurements = measurements.MeasurementRun()
        #: Bumped whenever a Control Knob or a node's service state changes, so that nothing
        #: derived from the state (a measurement) outlives the state it was derived from.
        self.state_epoch = 0
        #: What the run produced before the checkpoint it was resumed from; nothing otherwise.
        self.resume_tally = RunTally()
        #: Every ``Cell Handover`` of the run, in virtual-time order.
        self.handovers: list[HandoverEventRecord] = []
        #: Every PRB allocation of the run, in slot order.
        self.prb_allocations: list[PrbAllocationEntry] = []
        self.now = 0.0
        self.tracker = PacketLineageTracker()
        self.records: list[PacketEventRecord] = []
        self.events: list[TraceEvent] = []
        self.nodes: dict[str, NodeRuntime] = {}
        self.interfaces: list[InterfaceRuntime] = []
        self.by_target: dict[str, InterfaceRuntime] = {}
        self.jammers: list[JammerRuntime] = []
        self.flows: dict[str, FlowRuntime] = {}
        self.active: list[Transmission] = []
        self.receptions: list[Reception] = []
        #: Where the signal travels: the transmissions whose source has stopped radiating them
        #: and whose radiation has not finished arriving everywhere, by the ``target_id`` of
        #: their source. A carrier sense hears them, and a reception that begins meanwhile takes
        #: them as interferers, until their radiation has arrived (ADR-0015, "Delay and Doppler").
        self.travelling: dict[str, list[Transmission]] = {}
        #: Set at build: see :meth:`_longest_delay`.
        self.longest_delay_s = 0.0
        self.knob_waiters: list[Any] = []
        self.edges_evaluated = 0
        self.logical = LogicalLinkGraph([])
        self.coupling = InterferenceCouplingGraph()
        self.channel: ChannelAuthority
        #: The ``Satellite Node`` s of the world and what the ground observes of them (see
        #: :mod:`wsim.engine_ref.satellites`); empty for a scenario on the ground.
        self.satellites: satellites.SatelliteGeometry
        #: The rule of routing over the ``Inter-Satellite Link`` s of a ``Regenerative Payload``
        #: (:mod:`wsim.engine_ref.inter_satellite`); ``None`` for a transparent constellation and
        #: for a scenario on the ground.
        self.satellite_routing: inter_satellite.InterSatelliteRouting | None = None
        self.irs = irs
        self._queue: list[tuple[float, int, int, str, Any]] = []
        self._sequence = 0
        self._needs_refresh = False
        self._build()

    # -- build --------------------------------------------------------------

    def _build(self) -> None:
        from wsim.engine_ref import faults, traffic

        self._build_nodes()
        self.longest_delay_s = self._longest_delay()
        self.satellites = satellites.SatelliteGeometry(self)
        self.channel = satellites.channel_authority(self)
        for store in self.irs.trace_stores:
            self.channel.add_trace_store(store)
        for interface in self.interfaces:
            interface.noise_dbm = self.channel.noise_dbm(
                interface.bandwidth_hz, interface.spec.noise_figure_db
            )
            interface.can_receive = not isinstance(interface.mac, TxOnlyParams)
            interface.policy = self.channel.policy_for(interface)
            iface_phy = self.phy
            if isinstance(
                interface.mac, (TdmaParams, CsmaParams, PrbOfdmaParams, UlGrantParams)
            ) and (
                interface.mac.eesm_beta_profile != self.phy.eesm_beta_profile
                or interface.mac.use_nr_mcs_table != self.phy.use_nr_mcs_table
            ):
                iface_phy = replace(
                    self.phy,
                    eesm_beta_profile=interface.mac.eesm_beta_profile,
                    use_nr_mcs_table=interface.mac.use_nr_mcs_table,
                    nr_reference_bandwidth_hz=interface.bandwidth_hz,
                )
            interface.chain = UnifiedAdjudicationChain(
                phy=iface_phy,
                per_table=interface.per_table,
                out_of_range_policy=interface.policy.out_of_range_policy,
                seed=self.seed,
            )
            if isinstance(interface.mac, CsmaParams):
                interface.rng = SeededRng(
                    self.seed, f"csma/{interface.node.node_id}/{interface.interface_id}"
                )
        self._build_links()
        # The two parts of the satellite line, joined: the timing of the radio interface is declared
        # on an interface and read over its links (Release 17), and the rule of routing of a
        # ``Regenerative Payload`` is read from the same links. Neither reads the other's state.
        ntn_timing.attach(self)
        self._build_routing()
        self._assign_tdma_slots()
        faults.build_jammers(self)
        traffic.build_flows(self)
        faults.build_faults(self)
        faults.build_event_stream(self)
        self._needs_refresh = bool(self.irs.trace_stores) or any(
            isinstance(
                node.mobility,
                (
                    LinearMobility,
                    WaypointMobility,
                    OrbitMobility,
                    TrajectoryMobility,
                    RandomWaypointMobility,
                ),
            )
            for node in self.nodes.values()
        )
        self._validate_channel_authority()
        from wsim.engine_ref import interference

        interference.refresh_coupling(self, None)
        if self._needs_refresh:
            self.schedule(self.coupling_refresh_interval_s, PRIORITY_STATE, "graph_refresh")
        if self.satellites.is_sampled:
            self.schedule(0.0, PRIORITY_STATE, satellites.GEOMETRY_EVENT)
        if self.measurement_interval_s is not None:
            self.schedule(0.0, PRIORITY_STATE, measurements.MEASUREMENT_EVENT)

    def _build_nodes(self) -> None:
        spec = self.scenario
        per_tables = self.irs.per_tables
        default_per = next(iter(per_tables.values())) if len(per_tables) == 1 else None
        asset_ids = {asset.asset_id for asset in self.plan.resolved_assets}
        for node_id in sorted(spec.nodes):
            node_spec = spec.nodes[node_id]
            profile = spec.node_profiles[node_spec.profile_id]
            if profile.role is NodeRole.SATELLITE:
                # A Satellite Node's place is its orbit's, computed at every instant it is asked
                # for from the constellation the plan carries (ADR-0015): it starts from nowhere.
                orbit_model_raw = str(profile.mobility.params.get("orbit_model", "circular"))
                eph_asset_id = profile.mobility.params.get("ephemeris_asset_id")
                eph_store: EphemerisTraceStore | None = None
                if isinstance(eph_asset_id, str) and eph_asset_id in self.irs.ephemeris_stores:
                    eph_store = self.irs.ephemeris_stores[eph_asset_id]
                elif eph_asset_id is None and len(self.irs.ephemeris_stores) == 1:
                    eph_store = next(iter(self.irs.ephemeris_stores.values()))
                eph_fn: Callable[[float], SatelliteState | None] | None = None
                if eph_store is not None and eph_store.has_satellite(node_id):
                    eph_fn = _make_ephemeris_sampler(eph_store, node_id)
                mobility: MobilityModel = satellites.orbit_mobility(
                    node_id,
                    node_spec,
                    self.plan.constellation,
                    satellites.ground_origin_of(spec),
                    orbit_model="j2" if orbit_model_raw == "j2" else "circular",
                    ephemeris_state=eph_fn,
                )
                origin_m = np.zeros(3, dtype=np.float64)
            else:
                mobility = build_mobility(profile.mobility)
                origin_m = np.asarray(node_spec.position_m, dtype=np.float64)
                if isinstance(mobility, TrajectoryMobility):
                    traj_store: TrajectoryTraceStore | None = None
                    if (
                        mobility.asset_id is not None
                        and mobility.asset_id in self.irs.trajectory_stores
                    ):
                        traj_store = self.irs.trajectory_stores[mobility.asset_id]
                    elif mobility.asset_id is None and len(self.irs.trajectory_stores) == 1:
                        traj_store = next(iter(self.irs.trajectory_stores.values()))
                    if traj_store is not None and traj_store.has_node(node_id):
                        mobility = mobility.with_sampler(
                            _make_trajectory_sampler(traj_store, node_id)
                        )
                elif isinstance(mobility, RandomWaypointMobility):
                    rwp_rng = SeededRng(self.seed, f"rwp/{node_id}")
                    mobility = mobility.bind_rng(rwp_rng.random, origin_m, spec.duration_s)
            node = NodeRuntime(
                node_id=node_id,
                role=profile.role,
                origin_m=origin_m,
                mobility=mobility,
                # A Transparent Payload forwards what it receives to the ground, judged once
                # there; a Regenerative Payload carries the Base Station (ADR-0015).
                transparent_payload=(
                    profile.role is NodeRole.SATELLITE
                    and self.plan.constellation is not None
                    and self.plan.constellation.payload == "transparent"
                ),
                regenerative_payload=(
                    profile.role is NodeRole.SATELLITE
                    and self.plan.constellation is not None
                    and self.plan.constellation.is_regenerative
                ),
            )
            self.nodes[node_id] = node
            for interface_spec in sorted(profile.interfaces, key=lambda item: item.interface_id):
                interface = InterfaceRuntime(
                    node=node,
                    interface_id=interface_spec.interface_id,
                    spec=interface_spec,
                    antenna=build_antenna(interface_spec.antenna, self.irs.antenna_grids),
                    mac=build_mac(interface_spec.protocol_stack),
                    channel_mode=interface_spec.channel_mode,
                    center_freq_hz=interface_spec.band_center_hz,
                    tx_power_dbm=interface_spec.tx_power_dbm,
                    pointing_az_deg=float(
                        interface_spec.antenna.params.get("pointing_az_deg", 0.0)
                    ),
                    pointing_el_deg=float(
                        interface_spec.antenna.params.get("pointing_el_deg", 0.0)
                    ),
                )
                reference = interface_spec.per_table_ref
                table = default_per if reference is None else per_tables.get(reference, default_per)
                if (
                    reference is not None
                    and reference not in per_tables
                    and reference not in asset_ids
                ):
                    raise ResourceNotFoundError(
                        f"per_table_ref '{reference}' of Radio Interface '{interface.target_id}'"
                        " names neither a PER_LOOKUP_TABLE nor a Collected Data Asset of the"
                        " BuildPlan",
                        details={"per_table_ref": reference, "target_id": interface.target_id},
                    )
                interface.per_table = table
                if isinstance(interface.mac, (PrbOfdmaParams, UlGrantParams)):
                    prb.attach(interface)
                node.interfaces[interface.interface_id] = interface
        self.interfaces = sorted(
            (item for node in self.nodes.values() for item in node.interfaces.values()),
            key=lambda item: item.target_id,
        )
        self.by_target = {item.target_id: item for item in self.interfaces}

    def _build_links(self) -> None:
        self.logical = LogicalLinkGraph(
            [
                LogicalLink(
                    link_id=link.link_id,
                    src_node_id=link.src_node_id,
                    src_interface_id=link.src_interface_id,
                    dst_node_id=link.dst_node_id,
                    dst_interface_id=link.dst_interface_id,
                    link_role=link.link_role,
                )
                for link in self.scenario.logical_links.values()
            ]
        )
        for link in self.logical.links.values():
            source = self.interface(link.source)
            self.interface(link.target)
            if isinstance(source.mac, TxOnlyParams):
                raise EngineExecutionError(
                    f"Logical Link '{link.link_id}' originates on transmit-only Radio Interface"
                    f" '{source.target_id}'",
                    details={"link_id": link.link_id},
                )
        for interface in self.interfaces:
            interface.may_transmit = bool(
                self.logical.outgoing_from((interface.node.node_id, interface.interface_id))
            )

    def _build_routing(self) -> None:
        """Read the rule of routing of a ``Regenerative Payload`` for this world, and its table
        at the start of the run; arm the cadence the scenario names.

        The table is the rule read at an instant — a function of the ephemerides, the links the
        scenario declares and the time — so it is state of this run alone and a run that resumes
        reads it again where the checkpoint stood (ADR-0015, "Inter-satellite links and their
        routing")."""
        from wsim.engine_ref.inter_satellite import (
            SATELLITE_ROUTING_EVENT,
            InterSatelliteRouting,
            next_routing_instant,
        )

        constellation = self.plan.constellation
        if constellation is None or not constellation.is_regenerative:
            return
        routing = InterSatelliteRouting(self)
        routing.update(self.now)
        self.satellite_routing = routing
        self.schedule(
            next_routing_instant(self.now, routing.interval_s),
            PRIORITY_STATE,
            SATELLITE_ROUTING_EVENT,
            None,
        )

    def _assign_tdma_slots(self) -> None:
        """Automatic TX slots: each TDMA Radio Interface takes its rank modulo the frame."""
        automatic = [
            interface
            for interface in self.interfaces
            if isinstance(interface.mac, TdmaParams) and interface.mac.tx_slots is None
        ]
        for rank, interface in enumerate(automatic):
            params = interface.mac
            assert isinstance(params, TdmaParams)
            interface.tx_slots = (rank % params.slots_per_frame,)
        for interface in self.interfaces:
            params = interface.mac
            if isinstance(params, TdmaParams) and params.tx_slots is not None:
                interface.tx_slots = tuple(params.tx_slots)

    def _validate_channel_authority(self) -> None:
        from wsim.engine_ref.channel import validate_channel_authority

        validate_channel_authority(self)

    # -- geometry ------------------------------------------------------------

    def interface_positions(self) -> NDArrayF:
        return np.asarray(
            [item.node.position_at(self.now) for item in self.interfaces], dtype=np.float64
        )

    def interface_indices(self, node_id: str, interface_id: str) -> list[InterfaceRuntime]:
        """Radio Interfaces of ``node_id``; an empty ``interface_id`` selects all of them."""
        node = self.nodes.get(node_id)
        if node is None:
            return []
        if interface_id:
            interface = node.interfaces.get(interface_id)
            return [] if interface is None else [interface]
        return list(node.interfaces.values())

    def distance_m(
        self, src: InterfaceRuntime, dst: InterfaceRuntime, at_s: float | None = None
    ) -> float:
        """Distance between two Radio Interfaces at ``at_s`` (now when omitted)."""
        time_s = self.now if at_s is None else at_s
        return float(np.linalg.norm(dst.node.position_at(time_s) - src.node.position_at(time_s)))

    @property
    def delays_propagation(self) -> bool:
        """``True`` in a scenario that names a ``Constellation``: there every link carries its
        delay of propagation, and a reception begins when its signal arrives. A scenario on the
        ground keeps the engine's present behaviour (ADR-0015, "Delay and Doppler")."""
        return self.plan.constellation is not None

    def propagation_delay_s(
        self, src: InterfaceRuntime, dst: InterfaceRuntime, at_s: float | None = None
    ) -> float:
        """The time a signal takes from ``src`` to ``dst``: the range between the two at ``at_s``
        over the speed of light, and zero in a scenario that names no ``Constellation``."""
        if not self.delays_propagation:
            return 0.0
        return self.distance_m(src, dst, at_s) / SPEED_OF_LIGHT_MPS

    def _longest_delay(self) -> float:
        """How long after a Radio Interface stops radiating its signal may still be arriving at
        another one, for as long as the run lasts.

        No two Radio Interfaces of the world stand further apart than twice the Earth's radius
        and the highest orbit of its constellation, and the farthest a node on the ground stands
        from the origin as it is built. The bound is what lets a transmission that has left the
        air go once its radiation has arrived everywhere; zero in a scenario that names no
        ``Constellation``, where nothing travels.
        """
        constellation = self.plan.constellation
        if constellation is None:
            return 0.0
        highest_m = 1000.0 * max(shell.altitude_km for shell in constellation.shells)
        spread_m = max(
            (
                float(np.linalg.norm(node.origin_m))
                for node in self.nodes.values()
                if not node.is_satellite
            ),
            default=0.0,
        )
        return (2.0 * EARTH_RADIUS_M + 2.0 * highest_m + 2.0 * spread_m) / SPEED_OF_LIGHT_MPS

    def gains(
        self, src: InterfaceRuntime, dst: InterfaceRuntime, at_s: float | None = None
    ) -> tuple[float, float]:
        """``(transmit gain of src towards dst, receive gain of dst towards src)`` in dB."""
        time_s = self.now if at_s is None else at_s
        forward = unit_vectors(src.node.position_at(time_s), dst.node.position_at(time_s))
        tx_gain = src.antenna.gain_db(src.pointing_az_deg, src.pointing_el_deg, forward[None, :])
        rx_gain = dst.antenna.gain_db(dst.pointing_az_deg, dst.pointing_el_deg, -forward[None, :])
        return float(tx_gain[0]), float(rx_gain[0])

    def interface(self, key: tuple[str, str]) -> InterfaceRuntime:
        interface = self.by_target.get(f"iface:{key[0]}:{key[1]}")
        if interface is None:
            raise ResourceNotFoundError(
                f"unknown Radio Interface '{key[0]}/{key[1]}'",
                details={"node_id": key[0], "interface_id": key[1]},
            )
        return interface

    def interfaces_under(self, target_id: str) -> list[InterfaceRuntime]:
        """The Radio Interfaces a canonical target id covers (in target id order)."""
        level = target_level_of(target_id)
        if level is KnobTargetLevel.GLOBAL:
            return list(self.interfaces)
        if level is KnobTargetLevel.INTERFACE:
            interface = self.by_target.get(target_id)
            found = [] if interface is None else [interface]
        elif level is KnobTargetLevel.NODE:
            node = self.nodes.get(target_id[len("node:") :])
            found = [] if node is None else list(node.interfaces.values())
        elif level is KnobTargetLevel.SUBNET:
            subnet_id = target_id[len("subnet:") :]
            found = [
                item
                for node_id, node in sorted(self.nodes.items())
                if subnet_id in self.scenario.nodes[node_id].subnet_ids
                for item in node.interfaces.values()
            ]
        else:
            found = []
        if not found:
            raise ResourceNotFoundError(
                f"unknown control target '{target_id}'", details={"target_id": target_id}
            )
        return sorted(found, key=lambda item: item.target_id)

    # -- event loop ----------------------------------------------------------

    def schedule(self, time_s: float, priority: int, kind: str, payload: Any = None) -> None:
        """Enqueue an event; scheduling in the past is an engine defect and fails loudly."""
        if time_s < self.now - 1e-9:
            raise EngineExecutionError(
                f"engine defect: event '{kind}' scheduled at {time_s} before the current virtual"
                f" time {self.now}",
                details={"event_kind": kind, "time_s": time_s, "current_time_s": self.now},
            )
        heapq.heappush(self._queue, (time_s, priority, self._sequence, kind, payload))
        self._sequence += 1

    def run_until(self, target_time_s: float) -> None:
        """Advance virtual time to ``target_time_s``, settling every event due by then."""
        if target_time_s <= self.now:
            return
        handlers = _handlers()
        while self._queue and self._queue[0][0] <= target_time_s:
            time_s, _, _, kind, payload = heapq.heappop(self._queue)
            self.now = time_s
            handlers[kind](self, payload)
        if self.now < target_time_s:
            self.now = target_time_s

    def emit(self, event_kind: str, target_id: str, **payload: Any) -> None:
        self.events.append(TraceEvent(self.now, event_kind, target_id, payload))

    def touch(self) -> None:
        """Note that state a Control Policy reads through its views has changed."""
        self.state_epoch += 1

    # -- results -------------------------------------------------------------

    def results(self) -> SimulationRunOutput:
        """The run's output: metrics plus every packet record in canonical order.

        The records are those the run made itself. For a run resumed from a checkpoint they start
        at the checkpoint, while the metrics count the whole run: the records are summed with what
        the checkpoint kept of the part before it (:attr:`resume_tally`).
        """
        records = tuple(sorted(self.records, key=packet_record_order))
        tally = self.resume_tally
        sent = self.tracker.total_e2e_packets_sent + tally.packets_generated
        delivered = self.tracker.total_e2e_packets_delivered + tally.packets_delivered
        failures = Counter(tally.failure_reasons)
        failures.update(
            record.failure_reason.value for record in records if record.failure_reason is not None
        )
        sinrs = [
            record.effective_sinr_db for record in records if record.effective_sinr_db is not None
        ]
        if tally.is_empty:
            mean_latency_ms = self.tracker.mean_e2e_delay_ms()
            mean_sinr_db = float(np.mean(sinrs)) if sinrs else None
        else:
            # The tracker reports the mean over the deliveries it saw; with what the checkpoint
            # kept, the mean covers the whole run.
            seen = self.tracker.total_e2e_packets_delivered
            delay_s = tally.latency_sum_s + self.tracker.mean_e2e_delay_ms() / 1000.0 * seen
            mean_latency_ms = 1000.0 * delay_s / delivered if delivered else 0.0
            sinr_count = tally.sinr_count + len(sinrs)
            mean_sinr_db = (
                None if sinr_count == 0 else (tally.sinr_sum_db + float(np.sum(sinrs))) / sinr_count
            )
        metrics = SimulationMetricsSummary(
            total_e2e_packets_sent=sent,
            total_e2e_packets_delivered=delivered,
            e2e_delivery_ratio=delivered / sent if sent else 0.0,
            total_hop_transmissions=self.tracker.hop_transmissions,
            total_hop_successes=self.tracker.total_hop_successes + tally.hop_successes,
            mean_e2e_delay_ms=mean_latency_ms,
            mean_sinr_db=mean_sinr_db,
            failure_reason_counts=dict(sorted(failures.items())),
            interference_edges_evaluated=self.edges_evaluated,
        )
        return SimulationRunOutput(
            metrics_summary=metrics,
            packet_records=records,
            termination_reason="completed",
            terminal_service=self.satellites.terminal_service_records(),
        )

    def coupling_edges(self) -> tuple[CouplingEdge, ...]:
        """Every ``Interference Coupling`` edge, ordered by ``(receiver, transmitter)``."""
        return self.coupling.edges()

    # -- observability -------------------------------------------------------

    def snapshot(self, target_id: str) -> SimViewSnapshot:
        """A read-only view of one canonical target for a ``Control Policy Plugin``."""
        interfaces = self.interfaces_under(target_id)
        latest = max(
            (item for item in interfaces if item.last_sinr_time_s >= 0.0),
            key=lambda item: (item.last_sinr_time_s, item.target_id),
            default=None,
        )
        adjudicated = sum(item.adjudicated for item in interfaces)
        failed = sum(item.failed_adjudications for item in interfaces)
        metrics: dict[str, float] = {
            "queue_depth": float(sum(len(item.queue) for item in interfaces)),
            "logical_neighbors": float(len(self._neighbors_of(interfaces))),
            "interference_couplings": float(
                len(
                    {
                        edge.src_id
                        for item in interfaces
                        for edge in self.coupling.edges_into(item.target_id)
                    }
                )
            ),
        }
        if latest is not None:
            for name, value in (
                ("sinr_db", latest.last_sinr_db),
                ("interference_dbm", latest.last_interference_dbm),
                ("noise_dbm", latest.last_noise_dbm),
                ("rx_power_dbm", latest.last_rx_power_dbm),
            ):
                if value is not None:
                    metrics[name] = value
        if adjudicated:
            metrics["packet_error_ratio"] = failed / adjudicated
        if len(interfaces) == 1:
            metrics["center_freq_hz"] = interfaces[0].center_freq_hz
            metrics["tx_power_dbm"] = interfaces[0].tx_power_dbm
        owners = {item.node.node_id for item in interfaces}
        extra: dict[str, Any] = {
            "roles": sorted({self.nodes[node_id].role.value for node_id in owners})
        }
        extra.update(measurements.node_view(self, owners))
        extra.update(measurements.neighbor_view(self, owners))
        extra.update(self.satellites.node_view(owners))
        # The timing advance and the scheduling offset, for an interface that declares the timing
        # of Release 17 (ADR-0015, "The timing of the radio interface").
        extra.update(ntn_timing.node_view(self, owners))
        if self.satellite_routing is not None and self.satellite_routing.has_inter_satellite_links:
            extra["isl_edges"] = self.satellite_routing.isl_edges_snapshot(self.now)
        # The residual of the Carrier Doppler Shift after the terminal's compensation is read
        # beside the shift: the scenario's parameter, zero unless it sets one (ADR-0015).
        shift = extra.get("satellite_carrier_doppler_shift_hz")
        if isinstance(shift, dict):
            residual = self.scenario.doppler_residual_hz
            extra["satellite_carrier_doppler_residual_hz"] = {
                satellite_id: 0.0 if residual is None else residual for satellite_id in shift
            }
        # The blocks the interfaces of the view that schedule slots allocated in the slot each
        # planned last.
        used, total, share = prb.utilization(interfaces)
        extra.update({"prb_used": used, "prb_total": total, "prb_utilization": share})
        if total:
            metrics["prb_used"] = float(used)
            metrics["prb_utilization"] = share
        return SimViewSnapshot(
            sim_time_s=self.now,
            target_id=target_id,
            node_metrics={name: float(value) for name, value in sorted(metrics.items())},
            interface_state={
                "interfaces": [item.target_id for item in interfaces],
                "transmitting": [item.target_id for item in interfaces if item.busy],
                "node_failed": sorted(
                    node_id for node_id in owners if not self.nodes[node_id].in_service
                ),
            },
            queue_depth=sum(len(item.queue) for item in interfaces),
            recent_sinr_db=None if latest is None else latest.last_sinr_db,
            recent_interference_dbm=None if latest is None else latest.last_interference_dbm,
            active_neighbors=self._neighbors_of(interfaces),
            extra=extra,
        )

    def _neighbors_of(self, interfaces: list[InterfaceRuntime]) -> tuple[str, ...]:
        peers: set[str] = set()
        for item in interfaces:
            key = (item.node.node_id, item.interface_id)
            for link in self.logical.outgoing_from(key):
                peers.add(link.dst_node_id)
            for link in self.logical.incoming_to(key):
                peers.add(link.src_node_id)
        return tuple(sorted(peers))


def _handlers() -> dict[str, Callable[[SimulationWorld, Any], None]]:
    """Event kind -> handler, resolved lazily to keep module imports acyclic."""
    from wsim.engine_ref import faults, inter_satellite, interference, knob_runtime, mac, traffic

    return {
        "tx_end": mac.on_tx_end,
        RX_BEGIN_EVENT: mac.on_rx_begin,
        RX_END_EVENT: mac.on_rx_end,
        "tx_opportunity": mac.on_tx_opportunity,
        "csma_attempt": mac.on_csma_attempt,
        "traffic_arrival": traffic.on_traffic_arrival,
        "jammer_edge": faults.on_jammer_edge,
        "ew_sweep_step": faults.on_ew_sweep_step,
        "fault_edge": faults.on_fault_edge,
        "ir_event": faults.on_ir_event,
        "knob_due": knob_runtime.on_knob_due,
        "knob_frame": knob_runtime.on_knob_frame,
        "graph_refresh": interference.on_graph_refresh,
        measurements.MEASUREMENT_EVENT: measurements.on_measure,
        satellites.GEOMETRY_EVENT: satellites.on_geometry_sample,
        inter_satellite.SATELLITE_ROUTING_EVENT: inter_satellite.on_routing_update,
        prb.SLOT_EVENT: prb.on_prb_slot,
        prb.GRANT_EVENT: prb.on_prb_grant,
    }
