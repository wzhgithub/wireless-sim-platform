"""``PacketLineage`` across hops, ARQ attempts and multi-interface relays.

A flow packet keeps one ``flow_packet_id`` from its source to its final destination. Each hop
it traverses gets a new ``transmission_id`` and restarts ``attempt_id`` at 1; each ARQ
retransmission of the same hop keeps the ``transmission_id`` and increments ``attempt_id``:

    source --hop 0, tx T1, attempt 1--> relay --hop 1, tx T2, attempt 1--> destination (lost)
                                      --hop 1, tx T2, attempt 2--> destination (delivered)

End-to-end accounting is keyed by ``flow_packet_id``: a flow packet is counted as delivered on
its first arrival at the final destination and never again, however many hops, attempts or
duplicate deliveries preceded it.
"""

from __future__ import annotations

from wsim.contracts import PacketLineage


def format_flow_packet_id(flow_id: str, sequence_number: int) -> str:
    return f"{flow_id}#{sequence_number:06d}"


def format_transmission_id(flow_packet_id: str, hop_id: int) -> str:
    return f"{flow_packet_id}.h{hop_id}"


def _flow_id_of(flow_packet_id: str) -> str:
    """The flow a packet id names: everything before the ``#`` and the six digits that
    :func:`format_flow_packet_id` ends it with. A flow id may itself hold a ``#``, so the last one
    is the one that divides."""
    return flow_packet_id.rsplit("#", 1)[0]


class PacketLineageTracker:
    """Assigns and deduplicates ``PacketLineage`` for one simulation run.

    The tracker owns no clock: every time is a simulation time supplied by the engine. It is
    safe for one run only and is never shared between runs.
    """

    def __init__(self) -> None:
        self._sequence: dict[str, int] = {}
        self._generated_at: dict[str, float] = {}
        self._delivered_at: dict[str, float] = {}
        self._hops_delivered: set[tuple[str, int]] = set()
        self.hop_transmissions = 0

    @property
    def total_e2e_packets_sent(self) -> int:
        """Flow packets admitted at their source so far."""
        return len(self._generated_at)

    @property
    def total_e2e_packets_delivered(self) -> int:
        """Distinct flow packets that reached their final destination."""
        return len(self._delivered_at)

    @property
    def total_hop_successes(self) -> int:
        """Distinct ``(flow packet, hop)`` pairs delivered."""
        return len(self._hops_delivered)

    def open_packet(self, flow_id: str, generated_at_s: float) -> PacketLineage:
        """Lineage of a new flow packet at its source: hop 0, first transmission, attempt 1."""
        sequence_number = self._sequence.get(flow_id, 0) + 1
        self._sequence[flow_id] = sequence_number
        flow_packet_id = format_flow_packet_id(flow_id, sequence_number)
        self._generated_at[flow_packet_id] = generated_at_s
        return PacketLineage(
            flow_id=flow_id,
            flow_packet_id=flow_packet_id,
            hop_id=0,
            transmission_id=format_transmission_id(flow_packet_id, 0),
            attempt_id=1,
        )

    def next_hop(self, lineage: PacketLineage) -> PacketLineage:
        """Lineage of the same flow packet forwarded by a relay: next hop, new transmission."""
        return PacketLineage(
            flow_id=lineage.flow_id,
            flow_packet_id=lineage.flow_packet_id,
            hop_id=lineage.hop_id + 1,
            transmission_id=format_transmission_id(lineage.flow_packet_id, lineage.hop_id + 1),
            attempt_id=1,
        )

    def retry(self, lineage: PacketLineage) -> PacketLineage:
        """Lineage of an ARQ retransmission: same hop and transmission, next attempt."""
        return PacketLineage(
            flow_id=lineage.flow_id,
            flow_packet_id=lineage.flow_packet_id,
            hop_id=lineage.hop_id,
            transmission_id=lineage.transmission_id,
            attempt_id=lineage.attempt_id + 1,
        )

    def note_transmission(self) -> None:
        """Count one over-the-air hop attempt."""
        self.hop_transmissions += 1

    def note_hop_delivery(
        self, lineage: PacketLineage, *, final_destination: bool, at_s: float
    ) -> bool:
        """Record a hop delivery and return whether it completes the flow packet end-to-end.

        The flag is ``True`` only for the first arrival of a flow packet at its final
        destination. A repeated delivery of the same hop counts as no new success.
        """
        hop = (lineage.flow_packet_id, lineage.hop_id)
        self._hops_delivered.add(hop)
        if final_destination and lineage.flow_packet_id not in self._delivered_at:
            self._delivered_at[lineage.flow_packet_id] = at_s
            return True
        return False

    def mean_e2e_delay_ms(self) -> float:
        """Mean delay from generation to first end-to-end delivery, in milliseconds."""
        if not self._delivered_at:
            return 0.0
        delays = (
            self._delivered_at[flow_packet_id] - self._generated_at[flow_packet_id]
            for flow_packet_id in self._delivered_at
        )
        return float(1000.0 * sum(delays) / len(self._delivered_at))

    def outcomes_of_flows(self, flow_ids: frozenset[str]) -> tuple[tuple[float, float | None], ...]:
        """``(generated at, delivered at or ``None``)`` of every flow packet of the flows named,
        in the order they were generated. A caller measuring one node's traffic names the flows it
        is an end of and reads their packets from here."""
        return tuple(
            (self._generated_at[flow_packet_id], self._delivered_at.get(flow_packet_id))
            for flow_packet_id, generated_at in self._generated_at.items()
            if _flow_id_of(flow_packet_id) in flow_ids
        )
