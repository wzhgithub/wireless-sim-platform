"""The timing of the radio interface over a satellite link, as Release 17 prescribes it for a
non-terrestrial network (ADR-0015, "The timing of the radio interface"; N4).

The engine keeps this timing as timers and offsets, never as messages on the air: a HARQ feedback
is the instant at which the transmitter learns the verdict of its transport block, and nothing is
radiated for it. Nothing of it exists unless a scenario names a ``Constellation`` and the Radio
Interface declares it under ``ntn_timing`` of its MAC primitive: a scenario on the ground runs as
it did, and a satellite scenario that declares nothing reads none of this timing.

Where each number comes from
----------------------------

* **The timing advance.** A terminal served through a ``Transparent Payload`` starts uplink frame
  ``k`` ``(N_TA + N_TA,offset + N_TA,adjcommon + N_TA,adjUE)·T_c`` before the downlink frame ``k``
  it receives (TS 38.211 clause 4.3.1). The terminal derives ``N_TA,adjUE`` from the satellite's
  ephemeris and its own position — the two-way delay of its service link — and the network gives
  ``N_TA,adjcommon`` as the two-way delay between the uplink time synchronization reference point
  and the satellite, which for a transparent payload is the feeder link (TS 38.213 clause 4.2;
  TR 38.821 clause 6.3.4, Option 1 with the full timing advance). Both are computed here from the
  geometry of the instant; what remains after the terminal's compensation is the scenario's
  ``timing_advance_residual_s``. With the two right, the gateway hears every terminal of a beam in
  the same slot timing, however far from the point beneath the satellite it stands.
* **The scheduling offset.** A grant received in downlink slot ``n`` names uplink slot
  ``n + K2 + K_offset`` (TS 38.214, the clause on PUSCH timing), where ``K2`` is a row of Table
  6.1.2.1.1-2 — ``j`` to ``j+3``, and ``j`` is one slot at 15 kHz for a terminal of processing
  capability 1, which needs ten symbols (Table 6.4-1) — and ``K_offset`` is the scheduling offset of
  Release 17, ``cellSpecificKoffset-r17`` of TS 38.331, in slots of 15 kHz. The HARQ-ACK on a
  downlink transport block received in slot ``r`` is sent in slot ``r + K1 + K_offset`` (TS 38.213
  clause 9.1.2; TR 38.821 clause 6.2.1.2), with ``K1`` from ``dl-DataToUL-ACK`` (0 to 15)
  or ``dl-DataToUL-ACK-v1700`` (16 to 31), the two sets TS 38.331 keeps for a non-terrestrial
  network. The engine
  takes ``K_offset`` per beam, as the least number of slots that covers the round trip between the
  gateway and the reference point of the beam — the point where the axis of the beam meets the
  ground, the single reference point per beam of TR 38.821 clause 6.3.4 — and chooses the least
  ``K2`` and the least ``K1`` of the declared sets with which the terminal meets its preparation
  time: ``(K2 + K_offset)·T_slot ≥ 2·(d_service + d_feeder) + N2·T_symbol + N_TA,offset·T_c``, and
  the same with ``N1`` for ``K1``.
* **HARQ.** The gateway judges a transport block in the slot it arrived in, sends its feedback in
  the next slot, and the retransmission is granted for ``K2 + K_offset`` slots after that; the
  acknowledgement of a downlink transport block reaches the gateway in slot ``r + K1 + K_offset``
  and the retransmission follows in the next slot. A process is occupied from the slot its
  transport block was sent in until then. The counts are those of TS 38.331 —
  ``nrofHARQ-ProcessesForPDSCH`` with ``-v1700``, and ``nrofHARQ-ProcessesForPUSCH-r17`` — with the
  defaults of TS 38.214 clauses 5.1 and 6.1, eight on the downlink and sixteen on the uplink. The
  feedback may be switched off process by process (``downlinkHARQ-FeedbackDisabled-r17``; TR 38.821,
  the clause on HARQ): a transport block then holds its process no longer than its slot, and a lost
  one is asked for again by the radio link control after the round trip (TR 38.821 clauses 7.2.2
  and 7.2.1.4).
* **The guard.** A half-duplex terminal does not transmit and receive at once (TS 38.213 clause
  17.2): it begins no transmission within ``N_Rx-Tx·T_c`` after a reception ends and receives
  nothing within ``N_Tx-Rx·T_c`` after a transmission ends (TS 38.211 clause 4.3.2), both
  ``25600·T_c`` in FR1, or 13.0 µs (Table 4.3.2-3).

Nothing here reads a clock or draws a random number: every quantity is a function of the run's
state at one virtual time.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

import numpy as np

from wsim.contracts.constellation import (
    NTN_DEFAULT_K2_SLOTS,
    NTN_HARQ_PROCESS_COUNTS,
    NTN_K1_MAX_VALUES,
    NTN_K1_RANGE_SLOTS,
    NTN_K2_RANGE_SLOTS,
    NTN_K_OFFSET_RANGE_SLOTS,
    NTN_TIMING_PARAMETER,
    NTN_UPLINK_HARQ_PROCESS_COUNTS,
)
from wsim.contracts.enums import FailureReasonCode, LinkRole
from wsim.contracts.errors import SchemaValidationError
from wsim.engine_ref.beams import layout_of
from wsim.engine_ref.measurements import BASE_STATION_ROLES
from wsim.engine_ref.ntn_channel import ray_from_satellite
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS

if TYPE_CHECKING:
    from wsim.contracts.constellation import NtnTiming
    from wsim.engine_ref.world import InterfaceRuntime, QueuedPacket, SimulationWorld, Transmission

__all__ = [
    "DEFAULT_DOWNLINK_PROCESSES",
    "DEFAULT_K1_SLOTS",
    "DEFAULT_K2_SLOTS",
    "DEFAULT_UPLINK_PROCESSES",
    "HARQ_PROCESS_COUNTS",
    "K1_MAX_VALUES",
    "K1_RANGE_SLOTS",
    "K2_RANGE_SLOTS",
    "K_OFFSET_RANGE_SLOTS",
    "N_TA_OFFSET_TC",
    "NTN_TIMING",
    "PDSCH_DECODE_SYMBOLS",
    "PUSCH_PREPARE_SYMBOLS",
    "RX_TX_TRANSITION_TC",
    "SYMBOLS_PER_SLOT",
    "TC_S",
    "HarqProcess",
    "InterfaceTiming",
    "LinkTiming",
    "TimingDeclaration",
    "TimingParams",
    "TimingRoute",
    "tick",
    "admit",
    "attach",
    "blocks_receive",
    "blocks_transmit",
    "first_sendable",
    "k_offset_of",
    "measures_of",
    "next_slot_start",
    "node_view",
    "note_reception_end",
    "note_transmission_end",
    "on_verdict",
    "parse_timing",
    "route_of",
    "slot_index_at",
    "slot_shift_s",
    "take_process",
    "give_up_process",
    "is_repeated",
    "timing_advance_s",
]

#: The parameter of a MAC primitive that declares the timing: an object, or absent.
NTN_TIMING = NTN_TIMING_PARAMETER

# --- The numbers of Release 17 ---------------------------------------------------------

#: ``T_c``, the basic time unit of NR: ``1 / (Δf_max·N_f)`` with ``Δf_max = 480 kHz`` and
#: ``N_f = 4096`` (TS 38.211 clause 4.1).
TC_S = 1.0 / (480e3 * 4096.0)
#: ``N_TA,offset`` in FR1, in units of ``T_c`` (TS 38.211 clause 4.3.1): 13.0 µs.
N_TA_OFFSET_TC = 25600
#: The transition times ``N_Tx-Rx`` and ``N_Rx-Tx`` of a half-duplex terminal in FR1, in units of
#: ``T_c`` (TS 38.211 Table 4.3.2-3).
RX_TX_TRANSITION_TC = 25600
#: The symbols a slot has with a normal cyclic prefix (TS 38.211 Tables 4.3.2-1 and 4.3.2-2).
SYMBOLS_PER_SLOT = 14
#: The PDSCH decoding time ``N1`` and the PUSCH preparation time ``N2`` of processing capability 1
#: at 15 kHz, in symbols (TS 38.214 Tables 5.3-1 and 6.4-1).
PDSCH_DECODE_SYMBOLS = 8
PUSCH_PREPARE_SYMBOLS = 10
K_OFFSET_RANGE_SLOTS = NTN_K_OFFSET_RANGE_SLOTS
K1_RANGE_SLOTS = NTN_K1_RANGE_SLOTS
K1_MAX_VALUES = NTN_K1_MAX_VALUES
K2_RANGE_SLOTS = NTN_K2_RANGE_SLOTS
DEFAULT_K2_SLOTS = NTN_DEFAULT_K2_SLOTS
#: The HARQ-ACK timing of a terminal that declares none: the smallest offset of Release 17 that
#: follows the slot of the transport block. With ``K_offset`` covering the round trip, it is the one
#: that meets the decoding time.
DEFAULT_K1_SLOTS: tuple[int, ...] = (1,)
HARQ_PROCESS_COUNTS = NTN_HARQ_PROCESS_COUNTS
#: The HARQ processes of a downlink and of an uplink that declare none (TS 38.214 clauses 5.1
#: and 6.1).
DEFAULT_DOWNLINK_PROCESSES = 8
DEFAULT_UPLINK_PROCESSES = 16


# ---------------------------------------------------------------------------
# What an interface declares
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TimingParams:
    """The timing a MAC primitive declares under ``ntn_timing``, as the scenario wrote it: every
    field ``None`` where it declared nothing."""

    k_offset_slots: int | None = None
    k1_slots: tuple[int, ...] | None = None
    k2_slots: tuple[int, ...] | None = None
    harq_processes: int | None = None
    feedback_disabled_processes: tuple[int, ...] | None = None
    half_duplex_guard_s: float | None = None


_DECLARED_FIELDS = (
    "k_offset_slots",
    "k1_slots",
    "k2_slots",
    "harq_processes",
    "feedback_disabled_processes",
    "half_duplex_guard_s",
)


def _refused(parameter: str, value: Any, what: str) -> SchemaValidationError:
    return SchemaValidationError(
        f"parameter 'ntn_timing.{parameter}' {what}, found {value!r}",
        details={"reason": "invalid_parameter", "parameter": f"ntn_timing.{parameter}"},
    )


def _whole(value: Any, parameter: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _refused(parameter, value, "must be a whole number")
    if not low <= value <= high:
        raise _refused(parameter, value, f"must be from {low} to {high}")
    return int(value)


def _slots(
    value: Any, parameter: str, low: int, high: int, most: int, *, empty: bool = False
) -> tuple[int, ...]:
    if not isinstance(value, (list, tuple)):
        raise _refused(parameter, value, "must be a list of slot offsets")
    least = 0 if empty else 1
    if not least <= len(value) <= most:
        raise _refused(parameter, value, f"must hold {least} to {most} values")
    return tuple(_whole(item, parameter, low, high) for item in value)


def parse_timing(params: dict[str, Any]) -> TimingParams | None:
    """The timing a MAC primitive's ``params`` declare under :data:`NTN_TIMING`, or ``None`` when
    it declares none. Anything outside the sets of Release 17 is refused here, wherever the
    declaration reaches the engine from."""
    declared = params.get(NTN_TIMING)
    if declared is None:
        return None
    if not isinstance(declared, dict):
        raise SchemaValidationError(
            f"parameter '{NTN_TIMING}' must be an object, found {declared!r}",
            details={"reason": "invalid_parameter", "parameter": NTN_TIMING},
        )
    unknown = sorted(set(declared) - set(_DECLARED_FIELDS))
    if unknown:
        raise SchemaValidationError(
            f"parameter '{NTN_TIMING}' declares what Release 17 does not name:"
            f" {', '.join(unknown)}",
            details={"reason": "invalid_parameter", "parameter": NTN_TIMING, "unknown": unknown},
        )
    processes = declared.get("harq_processes")
    if processes is not None:
        processes = _whole(
            processes, "harq_processes", min(HARQ_PROCESS_COUNTS), max(HARQ_PROCESS_COUNTS)
        )
        if processes not in HARQ_PROCESS_COUNTS:
            raise _refused(
                "harq_processes",
                processes,
                "must be one of the counts of HARQ processes of TS 38.331:"
                f" {', '.join(str(count) for count in HARQ_PROCESS_COUNTS)}",
            )
    guard = declared.get("half_duplex_guard_s")
    if guard is not None:
        if (
            isinstance(guard, bool)
            or not isinstance(guard, (int, float))
            or not math.isfinite(guard)
        ):
            raise _refused("half_duplex_guard_s", guard, "must be a finite number")
        if guard < 0.0:
            raise _refused("half_duplex_guard_s", guard, "must be at least 0")
        guard = float(guard)
    k_offset = declared.get("k_offset_slots")
    k1 = declared.get("k1_slots")
    k2 = declared.get("k2_slots")
    disabled = declared.get("feedback_disabled_processes")
    return TimingParams(
        k_offset_slots=(
            None if k_offset is None else _whole(k_offset, "k_offset_slots", *K_OFFSET_RANGE_SLOTS)
        ),
        k1_slots=None if k1 is None else _slots(k1, "k1_slots", *K1_RANGE_SLOTS, K1_MAX_VALUES),
        k2_slots=None if k2 is None else _slots(k2, "k2_slots", *K2_RANGE_SLOTS, 16),
        harq_processes=processes,
        feedback_disabled_processes=(
            None
            if disabled is None
            else _slots(disabled, "feedback_disabled_processes", 0, 31, 32, empty=True)
        ),
        half_duplex_guard_s=guard,
    )


@dataclass(frozen=True)
class TimingDeclaration:
    """The timing that applies to one Radio Interface: what it declares, then what its
    constellation declares, then what Release 17 gives."""

    k_offset_slots: int | None
    """The declared ``K_offset``; ``None`` to take it from the beam."""
    k1_slots: tuple[int, ...]
    k2_slots: tuple[int, ...]
    downlink_processes: int
    uplink_processes: int
    feedback_disabled: frozenset[int]
    half_duplex_guard_s: float


def declaration_of(
    interface: InterfaceRuntime, declared: NtnTiming | None, *, downlink: bool = False
) -> TimingDeclaration:
    """Resolve the timing ``interface``'s MAC declares with the ``timing`` of its constellation
    (``declared``) and the defaults of Release 17.

    A count of HARQ processes declared on the interface is that of the direction it schedules: the
    downlink for a ``Base Station`` — a gateway or a relay — and the uplink for any other node. A
    constellation declares the two apart."""
    params = declared_params_of(interface)
    assert params is not None

    def resolved(name: str, *interface_names: str) -> Any:
        for interface_name in interface_names:
            value = getattr(params, interface_name)
            if value is not None:
                return value
        return getattr(declared, name, None)

    uplink = resolved("harq_processes_uplink", *(("harq_processes",) if not downlink else ()))
    if uplink is None:
        uplink = DEFAULT_UPLINK_PROCESSES
    elif uplink not in NTN_UPLINK_HARQ_PROCESS_COUNTS:
        raise SchemaValidationError(
            "the uplink has sixteen HARQ processes, or thirty-two by"
            f" nrofHARQ-ProcessesForPUSCH-r17, not {uplink}",
            details={"reason": "invalid_parameter", "parameter": "ntn_timing.harq_processes"},
        )
    count = resolved("harq_processes_downlink", *(("harq_processes",) if downlink else ()))
    if count is None:
        count = DEFAULT_DOWNLINK_PROCESSES
    elif count not in HARQ_PROCESS_COUNTS:
        raise SchemaValidationError(
            "the downlink has one of the counts of HARQ processes of TS 38.331 —"
            f" {', '.join(str(item) for item in HARQ_PROCESS_COUNTS)} — not {count}",
            details={"reason": "invalid_parameter", "parameter": "ntn_timing.harq_processes"},
        )
    guard = resolved("half_duplex_guard_s", "half_duplex_guard_s")
    return TimingDeclaration(
        k_offset_slots=resolved("k_offset_slots", "k_offset_slots"),
        k1_slots=resolved("k1_slots", "k1_slots") or DEFAULT_K1_SLOTS,
        k2_slots=resolved("k2_slots", "k2_slots") or DEFAULT_K2_SLOTS,
        downlink_processes=int(count),
        uplink_processes=int(uplink),
        feedback_disabled=frozenset(
            resolved("feedback_disabled_processes", "feedback_disabled_processes") or ()
        ),
        half_duplex_guard_s=RX_TX_TRANSITION_TC * TC_S if guard is None else float(guard),
    )


def declared_params_of(interface: InterfaceRuntime) -> TimingParams | None:
    """The timing ``interface``'s MAC declares, or ``None`` when it declares none."""
    return getattr(interface.mac, "timing", None)


# ---------------------------------------------------------------------------
# The state of one transmitting interface
# ---------------------------------------------------------------------------


@dataclass
class HarqProcess:
    """One HARQ process of one link of a transmitting interface."""

    index: int
    #: The first slot of the transmitter's frame in which the process may carry a transport block
    #: other than the one it holds; ``None`` while it holds one that is in flight.
    free_at_slot: int | None = 0
    #: The flow packet whose transport block the process holds, in flight or waiting to be
    #: repeated; ``None`` for a free process.
    holding: str | None = None

    def free_in(self, slot: int) -> bool:
        """Whether the process may carry a new transport block in ``slot``."""
        return self.holding is None and self.free_at_slot is not None and self.free_at_slot <= slot


@dataclass
class LinkTiming:
    """The HARQ processes a transmitting interface keeps for the transport blocks it sends to one
    final destination, and the time it waited for their feedback."""

    uplink: bool
    processes: list[HarqProcess] = field(default_factory=list)
    #: The slots, in seconds, in which the interface held a transport block of the destination,
    #: queued or in flight.
    has_packets_s: float = 0.0
    #: The slots, in seconds, in which one was ready to send and no process could carry it.
    wait_s: float = 0.0


@dataclass(frozen=True)
class TimingRoute:
    """Which nodes a radio path over a ``Transparent Payload`` joins, as the timing reads it: the
    satellite, the terminal on its ``Service Link`` and the gateway on its ``Feeder Link``."""

    uplink: bool
    satellite_id: str
    terminal_id: str
    gateway_id: str


@dataclass(frozen=True)
class TimingPath:
    """A route with the delay of each of its links at one instant."""

    route: TimingRoute
    service_delay_s: float
    feeder_delay_s: float

    @property
    def uplink(self) -> bool:
        return self.route.uplink

    @property
    def round_trip_s(self) -> float:
        return 2.0 * (self.service_delay_s + self.feeder_delay_s)


@dataclass
class InterfaceTiming:
    """The timing of one Radio Interface that declares it: its declaration, the HARQ processes it
    keeps for each destination, the route of its traffic, and the instants its last transmission
    and its last reception ended, for the guard."""

    declaration: TimingDeclaration
    #: The run the interface is part of: the geometry is read from it at every instant.
    world: SimulationWorld
    links: dict[str, LinkTiming] = field(default_factory=dict)
    #: The route of the interface's traffic, read where its queued packets go.
    route: TimingRoute | None = None
    last_tx_end_s: float = -math.inf
    last_rx_end_s: float = -math.inf
    #: The ``K_offset`` of the beam read last: for which satellite, beam and gateway, at what
    #: instant; and the shift of the frame read last, for the same instant.
    _k_offset: tuple[tuple[str, int | None, str, float], int] | None = None
    _shift: tuple[TimingRoute, float, float] | None = None

    def link_of(self, destination: str, uplink: bool) -> LinkTiming:
        """The processes kept for ``destination``, made on first use: as many as the interface
        declares for the direction."""
        found = self.links.get(destination)
        if found is None:
            count = (
                self.declaration.uplink_processes if uplink else self.declaration.downlink_processes
            )
            found = LinkTiming(
                uplink=uplink, processes=[HarqProcess(index) for index in range(count)]
            )
            self.links[destination] = found
        return found


def attach(world: SimulationWorld) -> None:
    """Give every Radio Interface that declares the timing its state, once the world has its links.

    Each interface's declaration is resolved with the constellation the scenario names, and is
    refused if it cannot time a transport block over the satellites the interface is linked to
    (:func:`refuse_what_cannot_time_the_path`). Nothing is built where the world has no
    constellation: the compiler refuses the declaration there."""
    constellation = world.plan.constellation
    if constellation is None:
        return
    for interface in world.interfaces:
        if declared_params_of(interface) is not None:
            downlink = interface.node.role in BASE_STATION_ROLES
            declaration = declaration_of(interface, constellation.timing, downlink=downlink)
            refuse_what_cannot_time_the_path(world, interface, declaration, downlink=downlink)
            interface.timing = InterfaceTiming(declaration, world)


def _satellites_linked_to(world: SimulationWorld, interface: InterfaceRuntime) -> list[str]:
    """The ``Satellite Node`` s a ``Logical Link`` of ``interface`` joins it to, in id order: over
    its ``Service Link`` s or its ``Feeder Link`` s alike."""
    mine = (interface.node.node_id, interface.interface_id)
    found: set[str] = set()
    for link in world.logical.links.values():
        ends = (
            (link.src_node_id, link.src_interface_id),
            (link.dst_node_id, link.dst_interface_id),
        )
        for end, other in (ends, ends[::-1]):
            if end == mine and world.nodes[other[0]].is_satellite:
                found.add(other[0])
    return sorted(found)


def _cannot_time(
    interface: InterfaceRuntime,
    satellite_id: str,
    altitude_km: float,
    parameter: str,
    least: int,
    k_offset: int,
    round_trip_s: float,
    symbols: int,
    slot: float,
) -> SchemaValidationError:
    """The refusal of a declaration that cannot time a block over ``satellite_id``: it names the
    orbit, what the declaration gives and what the path and the processing time need."""
    needs_ms = (round_trip_s + symbols / SYMBOLS_PER_SLOT * slot + N_TA_OFFSET_TC * TC_S) * 1e3
    return SchemaValidationError(
        f"the timing declared on interface '{interface.target_id}' cannot time a transport block"
        f" over satellite '{satellite_id}' at {altitude_km:g} km: {parameter} at most {least}"
        f" with the scheduling offset K_offset = {k_offset} gives {least + k_offset} slots, where"
        f" the round trip of {round_trip_s * 1e3:.3f} ms and {symbols} symbols of processing"
        f" need {needs_ms:.3f} ms",
        details={"reason": "invalid_parameter", "parameter": f"ntn_timing.{parameter}"},
    )


def refuse_what_cannot_time_the_path(
    world: SimulationWorld,
    interface: InterfaceRuntime,
    declaration: TimingDeclaration,
    *,
    downlink: bool,
) -> None:
    """Refuse a declaration that no transport block can be timed under over the satellites the
    interface is linked to, before the run starts.

    A block is timed by an offset and the scheduling offset together: the HARQ-ACK timing ``K1``
    for a block the interface sends down, the PUSCH timing ``K2`` for a block it sends up, each
    with ``K_offset`` (TS 38.213 clause 9.1.2; TS 38.214, the clauses on PUSCH timing). The
    greatest of the declared set, with the scheduling offset — the declared one, or the one the
    round trip at the reference point of a beam gives — must let the terminal meet its processing
    time over that beam; a declaration that gives less leaves a block that no grant can name, and
    the run could neither send nor repeat it. The beams are those of the satellites linked to the
    interface, read where the world stands when it is built."""
    slot = slot_s(interface)
    parameter = "k1_slots" if downlink else "k2_slots"
    symbols = PDSCH_DECODE_SYMBOLS if downlink else PUSCH_PREPARE_SYMBOLS
    declared = declaration.k1_slots if downlink else declaration.k2_slots
    constellation = world.plan.constellation
    assert constellation is not None
    for satellite_id in _satellites_linked_to(world, interface):
        gateway_id = gateway_of(world, satellite_id)
        if gateway_id is None:
            continue  # the satellite has no Feeder Link: no block takes a path over it
        altitude_km = world.satellites.altitude_of(satellite_id)
        layout = layout_of(constellation, altitude_km, band=constellation.service_band)
        feeder_delay_s = _delay_s(world, satellite_id, gateway_id, world.now)
        for boresight in layout.boresights:
            u, v = (float(value) for value in boresight)
            slant_range_m, _ = ray_from_satellite(u, v, altitude_km * 1000.0)
            round_trip_s = 2.0 * (slant_range_m / SPEED_OF_LIGHT_MPS + feeder_delay_s)
            if declaration.k_offset_slots is not None:
                k_offset = declaration.k_offset_slots
            else:
                k_offset = min(
                    max(math.ceil(round_trip_s / slot - 1e-9), K_OFFSET_RANGE_SLOTS[0]),
                    K_OFFSET_RANGE_SLOTS[1],
                )
            if (max(declared) + k_offset) * slot < (
                round_trip_s + symbols / SYMBOLS_PER_SLOT * slot + N_TA_OFFSET_TC * TC_S
            ):
                raise _cannot_time(
                    interface,
                    satellite_id,
                    altitude_km,
                    parameter if declaration.k_offset_slots is None else "k_offset_slots",
                    max(declared),
                    k_offset,
                    round_trip_s,
                    symbols,
                    slot,
                )


# ---------------------------------------------------------------------------
# The path and its geometry
# ---------------------------------------------------------------------------


def _delay_s(world: SimulationWorld, satellite_id: str, ground_id: str, at_s: float) -> float:
    """The delay of the link between the satellite and the node on the ground at ``at_s``."""
    satellite = world.satellites.satellite_state(satellite_id, at_s).position_m
    ground = world.satellites.ground_position_m(ground_id, at_s)
    return float(np.linalg.norm(satellite - ground)) / SPEED_OF_LIGHT_MPS


def route_of(
    world: SimulationWorld,
    legs: tuple[Any, Any],
    *,
    uplink: bool,
) -> TimingRoute:
    """The route of a radio path over a ``Transparent Payload`` whose two legs are ``legs``, in the
    order the signal travels them."""
    first, second = legs
    satellite_id = first.receiver.node.node_id
    if uplink:
        return TimingRoute(
            True, satellite_id, first.transmitter.node.node_id, second.receiver.node.node_id
        )
    return TimingRoute(
        False, satellite_id, second.receiver.node.node_id, first.transmitter.node.node_id
    )


def path_at(world: SimulationWorld, route: TimingRoute, at_s: float) -> TimingPath:
    """The route with the delay of each of its links at ``at_s``."""
    feeder_delay = (
        0.0
        if route.gateway_id == route.satellite_id
        else _delay_s(world, route.satellite_id, route.gateway_id, at_s)
    )
    return TimingPath(
        route,
        service_delay_s=_delay_s(world, route.satellite_id, route.terminal_id, at_s),
        feeder_delay_s=feeder_delay,
    )


def path_of_departure(
    world: SimulationWorld, interface: InterfaceRuntime, packet: QueuedPacket, at_s: float
) -> TimingRoute | None:
    """The route a transmission of ``packet`` from ``interface`` takes, when it goes over a
    ``Transparent Payload``; ``None`` when it takes none or the path is down."""
    from wsim.engine_ref.mac import departure_of

    departure = departure_of(world, interface, packet)
    if isinstance(departure, FailureReasonCode) or departure.legs is None:
        return None
    link = packet.link
    uplink = link is not None and link.link_role is LinkRole.SERVICE
    return route_of(world, departure.legs, uplink=uplink)


def timing_advance_s(
    service_delay_s: float, feeder_delay_s: float, residual_s: float
) -> tuple[float, float, float]:
    """``(the advance, its common component, the terminal's own)``, in seconds, by TS 38.211 clause
    4.3.1 and TS 38.213 clause 4.2: twice the service link for the terminal, twice the feeder link
    for the network, ``N_TA,offset`` and the residual besides."""
    specific = 2.0 * service_delay_s
    common = 2.0 * feeder_delay_s
    # The residual is the part of the round trip the terminal's compensation leaves out: its uplink
    # reaches the gateway that much after the frame instead of on it.
    return specific + common + N_TA_OFFSET_TC * TC_S - residual_s, common, specific


def residual_of(world: SimulationWorld) -> float:
    """What remains of the timing advance after the terminal's compensation: the scenario's."""
    residual = world.scenario.timing_advance_residual_s
    return 0.0 if residual is None else residual


def k_offset_of(
    world: SimulationWorld,
    interface: InterfaceRuntime,
    path: TimingPath,
    at_s: float,
) -> int:
    """The scheduling offset ``K_offset`` of the beam the terminal of ``path`` stands in: the
    declared one, or the least number of slots that covers the round trip between the gateway and
    the reference point of the beam (TR 38.821 clause 6.3.4)."""
    timing = interface.timing
    assert timing is not None
    if timing.declaration.k_offset_slots is not None:
        return timing.declaration.k_offset_slots
    route = path.route
    beam = world.satellites.beam_of(route.satellite_id, route.terminal_id, at_s)
    key = (route.satellite_id, None if beam is None else beam.index, route.gateway_id, at_s)
    if timing._k_offset is not None and timing._k_offset[0] == key:
        return timing._k_offset[1]
    if beam is None:
        # The terminal stands in no beam the satellite lays out: its own round trip is the
        # reference, until a beam holds it.
        round_trip_s = path.round_trip_s
    else:
        constellation = world.plan.constellation
        assert constellation is not None
        altitude_km = world.satellites.altitude_of(route.satellite_id)
        sat_state = world.satellites.satellite_state(route.satellite_id, at_s)
        steered = world.satellites._layout_at(route.satellite_id, sat_state)
        layout = (
            steered
            if steered is not None
            else layout_of(constellation, altitude_km, band=constellation.service_band)
        )
        u, v = (float(value) for value in layout.boresights[beam.index])
        slant_range_m, _ = ray_from_satellite(u, v, altitude_km * 1000.0)
        round_trip_s = 2.0 * (slant_range_m / SPEED_OF_LIGHT_MPS + path.feeder_delay_s)
    k_offset = math.ceil(round_trip_s / slot_s(interface) - 1e-9)
    k_offset = min(max(k_offset, K_OFFSET_RANGE_SLOTS[0]), K_OFFSET_RANGE_SLOTS[1])
    timing._k_offset = (key, k_offset)
    return k_offset


def _least_of(
    values: tuple[int, ...], round_trip_s: float, k_offset: int, symbols: int, slot: float
) -> int | None:
    """The least declared offset with which the terminal meets ``symbols`` of processing over the
    path, or ``None`` when none does."""
    return next(
        (
            value
            for value in sorted(values)
            if (value + k_offset) * slot
            >= round_trip_s + symbols / SYMBOLS_PER_SLOT * slot + N_TA_OFFSET_TC * TC_S
        ),
        None,
    )


def k2_of(
    declaration: TimingDeclaration, path: TimingPath, k_offset: int, slot: float
) -> int | None:
    """The PUSCH timing of a grant to the terminal of ``path`` (TS 38.214 Table 6.1.2.1.1-2)."""
    return _least_of(declaration.k2_slots, path.round_trip_s, k_offset, PUSCH_PREPARE_SYMBOLS, slot)


def k1_of(
    declaration: TimingDeclaration, path: TimingPath, k_offset: int, slot: float
) -> int | None:
    """The HARQ-ACK timing of the terminal of ``path`` (TS 38.213 clause 9.1.2)."""
    return _least_of(declaration.k1_slots, path.round_trip_s, k_offset, PDSCH_DECODE_SYMBOLS, slot)


def slot_s(interface: InterfaceRuntime) -> float:
    """The length of the interface's slot."""
    return interface.mac.slot_duration_s  # type: ignore[union-attr]


def slot_shift_s(world: SimulationWorld, interface: InterfaceRuntime, at_s: float) -> float:
    """Where the frame of ``interface``'s transmissions stands against the gateway's, in seconds:
    zero for a gateway, and for a terminal the downlink frame at it less its timing advance — its
    uplink slot ``k`` begins at ``k·T_slot`` in the gateway's frame, less ``N_TA,offset·T_c`` and
    the residual (TS 38.211 clause 4.3.1)."""
    timing = interface.timing
    route = None if timing is None else timing.route
    if timing is None or route is None or not route.uplink:
        return 0.0
    cached = timing._shift
    if cached is not None and cached[0] == route and cached[1] == at_s:
        return cached[2]
    path = path_at(world, route, at_s)
    advance, _, _ = timing_advance_s(path.service_delay_s, path.feeder_delay_s, residual_of(world))
    shift = path.service_delay_s + path.feeder_delay_s - advance
    timing._shift = (route, at_s, shift)
    return shift


def next_slot_start(
    world: SimulationWorld, interface: InterfaceRuntime, not_before_s: float
) -> float:
    """The start of the first slot of ``interface``'s frame at or after ``not_before_s``, on the
    nanosecond grid."""
    length = slot_s(interface)
    index = math.ceil((not_before_s - slot_shift_s(world, interface, not_before_s)) / length - 1e-9)

    def start_of(slot: int) -> float:
        return slot * length + slot_shift_s(world, interface, slot * length)

    start = start_of(index)
    if start < not_before_s - 1e-12:
        index += 1
        start = start_of(index)
    from wsim.engine_ref.traffic import grid_instant

    return grid_instant(start)


def slot_index_at(world: SimulationWorld, interface: InterfaceRuntime, at_s: float) -> int:
    """The slot of ``interface``'s frame whose start is the instant ``at_s`` falls in."""
    return round((at_s - slot_shift_s(world, interface, at_s)) / slot_s(interface))


# ---------------------------------------------------------------------------
# Admission, transmission, verdict
# ---------------------------------------------------------------------------


def _cannot_time_path(
    world: SimulationWorld,
    interface: InterfaceRuntime,
    route: TimingRoute,
    path: TimingPath,
    k_offset: int,
    *,
    downlink: bool,
) -> SchemaValidationError:
    """The refusal of a declaration that cannot time a block over ``path``, for a run that finds
    it after the world was built: the geometry has moved since."""
    timing = interface.timing
    assert timing is not None
    declaration = timing.declaration
    parameter = "k1_slots" if downlink else "k2_slots"
    return _cannot_time(
        interface,
        route.satellite_id,
        world.satellites.altitude_of(route.satellite_id),
        parameter if declaration.k_offset_slots is None else "k_offset_slots",
        max(declaration.k1_slots if downlink else declaration.k2_slots),
        k_offset,
        path.round_trip_s,
        PDSCH_DECODE_SYMBOLS if downlink else PUSCH_PREPARE_SYMBOLS,
        slot_s(interface),
    )


def admit(
    world: SimulationWorld, interface: InterfaceRuntime, packet: QueuedPacket
) -> QueuedPacket:
    """Give a packet just queued at ``interface`` the first slot of the interface's frame it may be
    sent in, as Release 17 times it: a request for an uplink grant reaches the gateway one delay
    after the packet is queued, the grant is made in the gateway's next slot, and it names the
    uplink slot ``K2 + K_offset`` after that. A downlink packet may go at once. A packet that
    takes no path over a satellite, or none that stands up, is sent as the engine sent it
    before."""
    timing = interface.timing
    if timing is None:
        return packet
    route = path_of_departure(world, interface, packet, world.now)
    if route is None:
        return replace(packet, earliest_slot=None)
    timing.route = route
    if not route.uplink:
        return replace(packet, earliest_slot=None)
    path = path_at(world, route, world.now)
    length = slot_s(interface)
    k_offset = k_offset_of(world, interface, path, world.now)
    k2 = k2_of(timing.declaration, path, k_offset, length)
    if k2 is None:
        # No declared K2 lets the terminal prepare its transmission over this path, so no grant can
        # be made: the declaration cannot time a block here. The world refused it where it could
        # (refuse_what_cannot_time_the_path); the geometry has moved since.
        raise _cannot_time_path(world, interface, route, path, k_offset, downlink=False)
    request_arrives_s = world.now + path.round_trip_s / 2.0
    grant_slot = math.ceil(request_arrives_s / length - 1e-12)
    return replace(packet, earliest_slot=grant_slot + k2 + k_offset)


def _process_for(timing: InterfaceTiming, packet: QueuedPacket, slot: int) -> HarqProcess | None:
    """The process that may carry ``packet`` in ``slot``: the one that holds it and waits to repeat
    it, or a free one."""
    link = packet.link
    if packet.earliest_slot is not None and packet.earliest_slot > slot:
        return None
    processes = timing.link_of(
        packet.dst_node_id, link is not None and link.link_role is LinkRole.SERVICE
    ).processes
    for process in processes:
        if process.holding == packet.lineage.flow_packet_id:
            if process.free_at_slot is not None and process.free_at_slot <= slot:
                return process
            return None
    return next((process for process in processes if process.free_in(slot)), None)


def process_for(
    interface: InterfaceRuntime, packet: QueuedPacket, slot: int | None = None
) -> HarqProcess | None:
    """The HARQ process that may carry ``packet`` in the slot ``slot`` of the interface's frame —
    the one now, when ``slot`` is not given — or ``None``: the packet's slot has not come, or every
    process of its link holds a transport block whose feedback has not come back."""
    timing = interface.timing
    if timing is None:
        return None
    world = timing.world
    if slot is None:
        slot = slot_index_at(world, interface, world.now)
    return _process_for(timing, packet, slot)


def first_sendable(interface: InterfaceRuntime) -> int | None:
    """The position in ``interface``'s queue of the first packet it may send now, or ``None``."""
    for position, packet in enumerate(interface.queue):
        if process_for(interface, packet) is not None:
            return position
    return None


def take_process(interface: InterfaceRuntime, packet: QueuedPacket) -> HarqProcess:
    """Let a HARQ process carry ``packet``, which is going on the air now.

    The process is occupied until the verdict comes back, unless its feedback is switched off:
    the terminal then learns nothing of the block, and the process is free for the next slot as soon
    as the block has left (TR 38.821, the clause on HARQ)."""
    timing = interface.timing
    assert timing is not None
    process = process_for(interface, packet)
    assert process is not None, "a transmission was started that no HARQ process can carry"
    if process.index in timing.declaration.feedback_disabled:
        process.holding = None
        process.free_at_slot = slot_index_at(timing.world, interface, timing.world.now) + 1
        return process
    process.free_at_slot = None
    process.holding = packet.lineage.flow_packet_id
    return process


def give_up_process(interface: InterfaceRuntime, packet: QueuedPacket) -> None:
    """Free the process that held ``packet``, which is abandoned: its attempts are exhausted."""
    timing = interface.timing
    assert timing is not None
    for link in timing.links.values():
        for process in link.processes:
            if process.holding == packet.lineage.flow_packet_id:
                process.holding = None
                world = timing.world
                process.free_at_slot = slot_index_at(world, interface, world.now) + 1


def on_verdict(
    world: SimulationWorld, interface: InterfaceRuntime, tx: Transmission, delivered: bool
) -> int | None:
    """A verdict came on the transport block ``tx`` sent: keep the process it occupied as Release 17
    times it, and give the slot in which its retransmission may be sent, when there is one.

    With the feedback on, the process stays occupied until the retransmission's slot, whether the
    verdict was an acknowledgement or not: an acknowledged block frees it there, and a negative one
    leaves it repeating on the same process. With the feedback off no process waits for the verdict
    (:func:`take_process` freed it as the block left), and a lost block is asked for again by the
    radio link control after the round trip (TR 38.821 clause 7.2.2)."""
    timing = interface.timing
    assert timing is not None
    packet = tx.packet
    assert packet is not None and tx.timing is not None
    sent = tx.timing
    if delivered:
        if not sent.feedback_off:
            process = _held_by(timing, packet)
            if process is not None:
                process.holding = None
                process.free_at_slot = sent.slot + 1 + sent.offset + sent.k_offset
        return None
    if sent.feedback_off:
        # The radio link control asks for the block again once the receiver's status report has
        # reached the transmitter: a round trip after the verdict, then a grant as for a new packet.
        asked_again_s = world.now + sent.round_trip_s / 2.0
        grant_slot = math.ceil(asked_again_s / slot_s(interface) - 1e-12)
        return grant_slot + sent.offset + sent.k_offset if sent.uplink else grant_slot
    process = _held_by(timing, packet)
    if process is None:
        return None
    free_at = sent.slot + 1 + sent.offset + sent.k_offset
    process.free_at_slot = free_at
    return free_at


def _held_by(timing: InterfaceTiming, packet: QueuedPacket) -> HarqProcess | None:
    """The HARQ process that holds ``packet``, if any."""
    return next(
        (
            process
            for link in timing.links.values()
            for process in link.processes
            if process.holding == packet.lineage.flow_packet_id
        ),
        None,
    )


@dataclass(frozen=True)
class SentTiming:
    """What the timing was when a transport block went on the air: the slot it was sent in, the
    offset and the ``K_offset`` that time a feedback or a retransmission from it, and the round trip
    of its path."""

    slot: int
    offset: int
    k_offset: int
    round_trip_s: float
    uplink: bool
    #: Whether the feedback on the block is switched off: no process waits for it.
    feedback_off: bool = False


def timing_of_departure(
    world: SimulationWorld, interface: InterfaceRuntime, route: TimingRoute, slot: int, at_s: float
) -> SentTiming:
    """The timing of a transport block that leaves ``interface`` in ``slot`` over ``route``."""
    timing = interface.timing
    assert timing is not None
    path = path_at(world, route, at_s)
    length = slot_s(interface)
    k_offset = k_offset_of(world, interface, path, at_s)
    offset = (
        k2_of(timing.declaration, path, k_offset, length)
        if route.uplink
        else k1_of(timing.declaration, path, k_offset, length)
    )
    if offset is None:
        # No declared offset lets the terminal meet its processing time over this path, so the
        # block can neither be acknowledged nor repeated: the declaration cannot time a block
        # here. The world refused it where it could; the geometry has moved since.
        raise _cannot_time_path(world, interface, route, path, k_offset, downlink=not route.uplink)
    return SentTiming(slot, offset, k_offset, path.round_trip_s, route.uplink)


# -- the measures ------------------------------------------------------------------------


def tick(interface: InterfaceRuntime, period_s: float) -> None:
    """Count one slot — or one frame, for an interface that transmits in slots of its own among
    others — of the interface's frame in its measures, for each destination it sends to.

    A slot counts for a destination when the interface holds a transport block of it in flight, or
    has one ready — the slot of its grant come. It counts as waiting for a feedback when one was
    ready and no HARQ process could carry it: every one held a block whose feedback had not come
    back, or whose slot to repeat in had not come."""
    timing = interface.timing
    if timing is None:
        return
    if not interface.queue and not timing.links:
        return
    world = timing.world
    slot = slot_index_at(world, interface, world.now)
    pending: dict[str, list[QueuedPacket]] = {}
    for packet in interface.queue:
        pending.setdefault(packet.dst_node_id, []).append(packet)
    for destination in sorted(set(pending) | set(timing.links)):
        packets = pending.get(destination, ())
        link = timing.link_of(destination, _is_uplink(packets[0]) if packets else False)
        ready = [
            packet
            for packet in packets
            if packet.earliest_slot is None or packet.earliest_slot <= slot
        ]
        # Active: a transport block in flight, or one ready — the slot of its grant has come. A
        # block still waiting for the slot of its grant is not counted: it waits for the grant,
        # not for a feedback.
        if not ready and not any(process.holding is not None for process in link.processes):
            continue
        link.has_packets_s += period_s
        if ready and not any(_process_for(timing, packet, slot) for packet in ready):
            link.wait_s += period_s


def is_repeated(interface: InterfaceRuntime, packet: QueuedPacket) -> bool:
    """Whether a HARQ process holds ``packet``, waiting to repeat its transport block."""
    timing = interface.timing
    return timing is not None and _holds(timing, packet)


def _holds(timing: InterfaceTiming, packet: QueuedPacket) -> bool:
    """Whether a HARQ process holds ``packet``, waiting to repeat it."""
    return any(
        process.holding == packet.lineage.flow_packet_id
        for link in timing.links.values()
        for process in link.processes
    )


def _is_uplink(packet: QueuedPacket) -> bool:
    link = packet.link
    return link is not None and link.link_role is LinkRole.SERVICE


def measures_of(world: SimulationWorld, node_id: str) -> dict[str, float]:
    """The figures of the timing for the terminal ``node_id``: the time and the share of it during
    which its uplink waited for a HARQ feedback, and the same for the downlink the gateway sends
    it. Both are zero for a terminal whose Radio Interface declares no timing."""
    up_wait = up_has = down_wait = down_has = 0.0
    for interface in world.interfaces:
        timing = interface.timing
        if timing is None:
            continue
        for destination, link in timing.links.items():
            if interface.node.node_id == node_id and link.uplink:
                up_wait += link.wait_s
                up_has += link.has_packets_s
            elif destination == node_id and not link.uplink:
                down_wait += link.wait_s
                down_has += link.has_packets_s
    return {
        "uplink_harq_active_s": up_has,
        "uplink_harq_wait_s": up_wait,
        "uplink_harq_wait_share": up_wait / up_has if up_has > 0.0 else 0.0,
        "downlink_harq_active_s": down_has,
        "downlink_harq_wait_s": down_wait,
        "downlink_harq_wait_share": down_wait / down_has if down_has > 0.0 else 0.0,
    }


def node_view(world: SimulationWorld, owners: set[str]) -> dict[str, Any]:
    """The observables of the timing for a view whose nodes are ``owners``: by satellite id, the
    timing advance a terminal computes over that satellite, its two components, the residual the
    scenario declares and the scheduling offset of the beam it stands in; and, for a view of one
    node, how many of its uplink HARQ processes hold a transport block awaiting its feedback, and
    the seconds it has waited for one."""
    advances: dict[str, float] = {}
    commons: dict[str, float] = {}
    specifics: dict[str, float] = {}
    residuals: dict[str, float] = {}
    offsets: dict[str, int] = {}
    busy = 0
    waited = 0.0
    found = False
    for node_id in sorted(owners):
        node = world.nodes.get(node_id)
        if node is None or not any(item.timing is not None for item in node.interfaces.values()):
            continue
        found = True
        interface = next(item for item in node.interfaces.values() if item.timing is not None)
        timing = interface.timing
        assert timing is not None
        for link in timing.links.values():
            busy += sum(1 for process in link.processes if process.holding is not None)
            waited += link.wait_s
        for served in world.satellites.links_of(node_id):
            satellite_id = served.satellite_node_id
            gateway_id = gateway_of(world, satellite_id) or node_id
            path = path_at(
                world,
                TimingRoute(True, satellite_id, node_id, gateway_id),
                world.now,
            )
            advance, common, specific = timing_advance_s(
                path.service_delay_s, path.feeder_delay_s, residual_of(world)
            )
            advances[satellite_id] = advance
            commons[satellite_id] = common
            specifics[satellite_id] = specific
            residuals[satellite_id] = residual_of(world)
            offsets[satellite_id] = k_offset_of(world, interface, path, world.now)
    if not found:
        return {}
    view: dict[str, Any] = {
        "satellite_timing_advance_s": advances,
        "satellite_timing_advance_common_s": commons,
        "satellite_timing_advance_specific_s": specifics,
        "satellite_timing_advance_residual_s": residuals,
        "satellite_k_offset_slots": offsets,
    }
    if len(owners) == 1:
        view["harq_processes_busy"] = busy
        view["harq_feedback_wait_s"] = waited
    return view


def gateway_of(world: SimulationWorld, satellite_id: str) -> str | None:
    """The node on the ground whose ``Feeder Link`` joins it to ``satellite_id``: the gateway that
    serves the satellite, the first in id order."""
    cache: dict[str, str | None] | None = getattr(world, "_gateway_of_cache", None)
    if cache is None:
        cache = {}
        for link in sorted(world.logical.links.values(), key=lambda item: item.link_id):
            if link.link_role is not LinkRole.FEEDER:
                continue
            src_sat = world.nodes[link.src_node_id].is_satellite
            dst_sat = world.nodes[link.dst_node_id].is_satellite
            if src_sat and not dst_sat:
                cache.setdefault(link.src_node_id, link.dst_node_id)
            elif dst_sat and not src_sat:
                cache.setdefault(link.dst_node_id, link.src_node_id)
        world._gateway_of_cache = cache  # type: ignore[attr-defined]
    return cache.get(satellite_id)


# -- the guard ---------------------------------------------------------------------------


def blocks_transmit(world: SimulationWorld, interface: InterfaceRuntime) -> bool:
    """Whether ``interface`` may not begin a transmission now: a signal is arriving at it, or one
    ended within the transition time (TS 38.211 clause 4.3.2)."""
    timing = interface.timing
    if timing is None:
        return False
    guard = timing.declaration.half_duplex_guard_s
    return interface.receptions > 0 or world.now < timing.last_rx_end_s + guard


def blocks_receive(world: SimulationWorld, interface: InterfaceRuntime) -> bool:
    """Whether ``interface`` may not begin a reception now: it is transmitting, or stopped within
    the transition time (TS 38.211 clause 4.3.2)."""
    timing = interface.timing
    if timing is None:
        return False
    guard = timing.declaration.half_duplex_guard_s
    return interface.busy or world.now < timing.last_tx_end_s + guard


def note_transmission_end(interface: InterfaceRuntime, end_s: float) -> None:
    """A transmission of ``interface`` ended, or was cut, at ``end_s``."""
    timing = interface.timing
    if timing is not None:
        timing.last_tx_end_s = end_s


def note_reception_end(interface: InterfaceRuntime, end_s: float) -> None:
    """A reception at ``interface`` that began ended at ``end_s``."""
    timing = interface.timing
    if timing is not None:
        timing.last_rx_end_s = end_s
