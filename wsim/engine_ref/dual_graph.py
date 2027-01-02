"""Dual-graph separation (ADR-0004): ``Logical Link`` graph vs. ``Interference Coupling`` graph.

The two graphs answer different questions and share nothing but the Radio Interfaces:

* :class:`LogicalLinkGraph` — the ``~2N`` planned communication edges. It serves access, routing
  and relay and carries the MAC/topology failure codes. It never limits who interferes with whom.
* :class:`InterferenceCouplingGraph` — the physical co-channel couplings between every
  transmitting entity (communication node or jammer) and every receiving Radio Interface whose
  in-band power passes the scenario's :class:`~wsim.contracts.InterferencePruningPolicy`
  (``min_i_over_n_db``, ``min_rx_interference_dbm``, ``max_distance_m``). It is built
  independently of the logical graph and recomputed incrementally when a Control Knob marks it
  dirty.

Both graphs are pure data structures over a snapshot supplied by the simulation world: they read
no clock and draw no random numbers.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

import numpy as np
import numpy.typing as npt

from wsim.compute.backend import ComputeBackend
from wsim.compute.kernels.coupling import coupling_prune_mask
from wsim.contracts import InterferencePruningPolicy, LinkRole

NDArrayF = npt.NDArray[np.float64]
NDArrayB = npt.NDArray[np.bool_]
InterfaceKey = tuple[str, str]  # (node_id, interface_id)
RouteKey = tuple[str, str]  # (source node, final destination node)


# ---------------------------------------------------------------------------
# Logical Link graph
# ---------------------------------------------------------------------------


@dataclass
class LogicalLink:
    """One directed ``Logical Link`` between two Radio Interfaces."""

    link_id: str
    src_node_id: str
    src_interface_id: str
    dst_node_id: str
    dst_interface_id: str
    link_role: LinkRole
    outage: bool = False

    @property
    def source(self) -> InterfaceKey:
        return self.src_node_id, self.src_interface_id

    @property
    def target(self) -> InterfaceKey:
        return self.dst_node_id, self.dst_interface_id


class LogicalLinkGraph:
    """The logical communication graph and the shortest-path routes derived from it.

    A route counts one hop per ``Logical Link`` and may pass through a node only when that node
    forwards and is active. Routes are rebuilt lazily after :meth:`mark_dirty`, which every
    change to an outage flag, a node failure or the knob-owned routing state must call.
    """

    def __init__(self, links: list[LogicalLink]) -> None:
        self.links: dict[str, LogicalLink] = {link.link_id: link for link in links}
        ordered = sorted(links, key=lambda item: item.link_id)
        self._outgoing: dict[str, list[LogicalLink]] = {}
        self._by_source: dict[InterfaceKey, list[LogicalLink]] = {}
        self._by_target: dict[InterfaceKey, list[LogicalLink]] = {}
        adjacent: dict[str, dict[str, None]] = {}
        for link in ordered:
            self._outgoing.setdefault(link.src_node_id, []).append(link)
            self._by_source.setdefault(link.source, []).append(link)
            self._by_target.setdefault(link.target, []).append(link)
            adjacent.setdefault(link.src_node_id, {})[link.dst_node_id] = None
            if link.dst_node_id != link.src_node_id:
                adjacent.setdefault(link.dst_node_id, {})[link.src_node_id] = None
        self._adjacent_by_node: dict[str, tuple[str, ...]] = {
            node_id: tuple(peers) for node_id, peers in adjacent.items()
        }
        self._routes: dict[bool, dict[RouteKey, LogicalLink]] = {}
        self._dirty = True
        self.recomputations = 0

    def adjacent_nodes(self, node_id: str) -> tuple[str, ...]:
        """Peer nodes linked to ``node_id`` in either direction, in first-seen ``link_id`` order."""
        return self._adjacent_by_node.get(node_id, ())

    @property
    def node_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._outgoing))

    def mark_dirty(self) -> None:
        """Invalidate the routes; they are rebuilt on the next lookup."""
        self._dirty = True

    def outgoing_from(self, interface: InterfaceKey) -> tuple[LogicalLink, ...]:
        return tuple(self._by_source.get(interface, ()))

    def incoming_to(self, interface: InterfaceKey) -> tuple[LogicalLink, ...]:
        return tuple(self._by_target.get(interface, ()))

    def links_to(self, src_node_id: str, dst_node_id: str) -> tuple[LogicalLink, ...]:
        """Active links from ``src_node_id`` to ``dst_node_id``, in ``link_id`` order."""
        return tuple(
            link
            for link in self._outgoing.get(src_node_id, ())
            if link.dst_node_id == dst_node_id and not link.outage
        )

    def routes(
        self,
        *,
        can_forward: Callable[[str], bool],
        is_active: Callable[[str], bool],
        respect_outages: bool = True,
    ) -> dict[RouteKey, LogicalLink]:
        """First ``Logical Link`` of every shortest path, by ``(source node, destination)``.

        With ``respect_outages`` (the default) links in outage are left out. Without it they
        count as usable, which tells a caller whether a blocked destination would be reachable
        once its links are back in service.
        """
        if self._dirty:
            self._routes.clear()
            self._dirty = False
            self.recomputations += 1
        if respect_outages not in self._routes:
            self._routes[respect_outages] = self._compute_routes(
                can_forward, is_active, respect_outages
            )
        return self._routes[respect_outages]

    def _compute_routes(
        self,
        can_forward: Callable[[str], bool],
        is_active: Callable[[str], bool],
        respect_outages: bool,
    ) -> dict[RouteKey, LogicalLink]:
        routes: dict[RouteKey, LogicalLink] = {}
        for source in sorted(self._outgoing):
            hops: dict[str, int] = {source: 0}
            first_hop: dict[str, LogicalLink] = {}
            queue: deque[str] = deque([source])
            while queue:
                node_id = queue.popleft()
                if node_id != source and not can_forward(node_id):
                    continue
                # A node that forwards may still have no link of its own: the last hop of every
                # route that reaches it.
                for link in self._outgoing.get(node_id, ()):
                    peer = link.dst_node_id
                    if (respect_outages and link.outage) or peer in hops or not is_active(peer):
                        continue
                    hops[peer] = hops[node_id] + 1
                    first_hop[peer] = link if node_id == source else first_hop[node_id]
                    queue.append(peer)
            for destination, link in first_hop.items():
                routes[(source, destination)] = link
        return routes


# ---------------------------------------------------------------------------
# Interference Coupling graph
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CouplingEdge:
    """A physical coupling from a transmitting Radio Interface into a receiving one.

    ``coupling_db`` shifts the source's transmit PSD to the destination's antenna port
    (transmit antenna gain minus coupling loss); ``rx_gain_db`` is the receive antenna gain
    towards the source. The interference occupies ``[low_hz, high_hz)``, the bands' overlap.
    """

    src_id: str
    dst_id: str
    coupling_db: float
    rx_gain_db: float
    low_hz: float
    high_hz: float

    @property
    def overlap_hz(self) -> float:
        return self.high_hz - self.low_hz


@dataclass(frozen=True)
class CouplingSnapshot:
    """Everything the pruning rules need about every ordered pair of Radio Interfaces.

    Arrays are indexed by Radio Interface, matrices by ``[source, destination]``. ``candidate``
    already excludes pairs that can never couple: the same node, a transmit-only receiver, a
    receive-only transmitter, or two Radio Interfaces sharing no bandwidth.
    """

    ids: tuple[str, ...]
    tx_psd_dbm_hz: NDArrayF
    noise_dbm: NDArrayF
    coupling_db: NDArrayF
    rx_gain_db: NDArrayF
    low_hz: NDArrayF
    high_hz: NDArrayF
    distance_m: NDArrayF
    candidate: NDArrayB

    @property
    def overlap_hz(self) -> NDArrayF:
        return self.high_hz - self.low_hz

    def index_of(self, interface_id: str) -> int:
        return self.ids.index(interface_id)


@dataclass(frozen=True)
class GraphDelta:
    """What one (re)computation of the coupling graph changed."""

    added: tuple[tuple[str, str], ...] = ()
    removed: tuple[tuple[str, str], ...] = ()
    edge_count: int = 0
    pairs_evaluated: int = 0


@dataclass
class InterferenceCouplingGraph:
    """The pruned physical interference couplings between Radio Interfaces.

    :meth:`rebuild` recomputes every edge from a snapshot. :meth:`recompute` evaluates only the
    pairs incident to the given Radio Interfaces and keeps every other edge as it is, which is
    what a Control Knob commit with ``dirty_graphs=(INTERFERENCE_GRAPH,)`` triggers. Edges are
    indexed by receiver and by transmitter for O(1) lookup in both directions.
    """

    _into: dict[str, dict[str, CouplingEdge]] = field(default_factory=dict)
    _out_of: dict[str, dict[str, CouplingEdge]] = field(default_factory=dict)
    _into_sorted: dict[str, tuple[CouplingEdge, ...]] = field(default_factory=dict, repr=False)
    evaluations: int = 0
    """Candidate pairs evaluated since the graph was created (full rebuilds and refreshes)."""

    @property
    def edge_count(self) -> int:
        return sum(len(edges) for edges in self._into.values())

    def edges(self) -> tuple[CouplingEdge, ...]:
        """Every edge, ordered by ``(receiver, transmitter)``."""
        return tuple(
            self._into[dst_id][src_id]
            for dst_id in sorted(self._into)
            for src_id in sorted(self._into[dst_id])
        )

    def edges_into(self, dst_id: str) -> tuple[CouplingEdge, ...]:
        """Couplings whose receiver is ``dst_id``, ordered by transmitter id."""
        cached = self._into_sorted.get(dst_id)
        if cached is not None:
            return cached
        incoming = self._into.get(dst_id)
        if not incoming:
            return ()
        ordered = tuple(incoming[src_id] for src_id in sorted(incoming))
        self._into_sorted[dst_id] = ordered
        return ordered

    def edges_out_of(self, src_id: str) -> dict[str, CouplingEdge]:
        """Couplings whose transmitter is ``src_id``, keyed by receiver id."""
        return self._out_of.get(src_id, {})

    def edge(self, src_id: str, dst_id: str) -> CouplingEdge | None:
        return self._into.get(dst_id, {}).get(src_id)

    def has_edge(self, src_id: str, dst_id: str) -> bool:
        return src_id in self._into.get(dst_id, {})

    def rebuild(self, snapshot: CouplingSnapshot, policy: InterferencePruningPolicy) -> GraphDelta:
        """Recompute every edge from ``snapshot``."""
        before = self._keys()
        self._into.clear()
        self._out_of.clear()
        self._into_sorted.clear()
        src_indices, dst_indices = np.nonzero(_keep_mask(snapshot, policy))
        if len(src_indices):
            ids = snapshot.ids
            into = self._into
            out_of = self._out_of
            for src, dst, coupling_db, rx_gain_db, low_hz, high_hz in zip(
                src_indices.tolist(),
                dst_indices.tolist(),
                snapshot.coupling_db[src_indices, dst_indices].tolist(),
                snapshot.rx_gain_db[src_indices, dst_indices].tolist(),
                snapshot.low_hz[src_indices, dst_indices].tolist(),
                snapshot.high_hz[src_indices, dst_indices].tolist(),
                strict=True,
            ):
                src_id = ids[src]
                dst_id = ids[dst]
                edge = CouplingEdge(src_id, dst_id, coupling_db, rx_gain_db, low_hz, high_hz)
                bucket_in = into.get(dst_id)
                if bucket_in is None:
                    into[dst_id] = {src_id: edge}
                else:
                    bucket_in[src_id] = edge
                bucket_out = out_of.get(src_id)
                if bucket_out is None:
                    out_of[src_id] = {dst_id: edge}
                else:
                    bucket_out[dst_id] = edge
        count = len(snapshot.ids)
        self.evaluations += count * count
        return self._delta(before, pairs_evaluated=count * count)

    def recompute(
        self,
        snapshot: CouplingSnapshot,
        policy: InterferencePruningPolicy,
        interfaces: tuple[str, ...],
    ) -> GraphDelta:
        """Re-evaluate the pairs whose transmitter or receiver is one of ``interfaces``."""
        rows = [snapshot.index_of(item) for item in interfaces if item in snapshot.ids]
        if not rows:
            return GraphDelta(edge_count=self.edge_count)
        before: set[tuple[str, str]] = set()
        for interface_id in (snapshot.ids[row] for row in rows):
            before.update((interface_id, peer) for peer in self._out_of.get(interface_id, {}))
            before.update((peer, interface_id) for peer in self._into.get(interface_id, {}))
        selection = np.asarray(rows, dtype=np.intp)
        keep = _keep_mask(snapshot, policy, rows=selection)
        keep |= _keep_mask(snapshot, policy, columns=selection)
        kept: dict[tuple[str, str], CouplingEdge] = {}
        src_indices, dst_indices = np.nonzero(keep)
        if len(src_indices):
            ids = snapshot.ids
            for src, dst, coupling_db, rx_gain_db, low_hz, high_hz in zip(
                src_indices.tolist(),
                dst_indices.tolist(),
                snapshot.coupling_db[src_indices, dst_indices].tolist(),
                snapshot.rx_gain_db[src_indices, dst_indices].tolist(),
                snapshot.low_hz[src_indices, dst_indices].tolist(),
                snapshot.high_hz[src_indices, dst_indices].tolist(),
                strict=True,
            ):
                src_id = ids[src]
                dst_id = ids[dst]
                kept[(src_id, dst_id)] = CouplingEdge(
                    src_id, dst_id, coupling_db, rx_gain_db, low_hz, high_hz
                )
        for key in before - kept.keys():
            self._remove(*key)
        for key, edge in kept.items():
            if key not in before or self.edge(*key) != edge:
                self._insert(edge)
        size = len(snapshot.ids)
        evaluated = 2 * len(rows) * size - len(rows) ** 2  # their rows and columns, once
        self.evaluations += evaluated
        # Only the touched pairs are reported: untouched edges did not change.
        return GraphDelta(
            added=tuple(sorted(kept.keys() - before)),
            removed=tuple(sorted(before - kept.keys())),
            edge_count=self.edge_count,
            pairs_evaluated=evaluated,
        )

    def replace_edges(self, edges: Iterable[CouplingEdge]) -> None:
        """Make ``edges`` the whole graph, in the order given.

        This is how a checkpoint puts back the graph a run had: the edges carry the couplings
        computed at the last refresh, which a recomputation at another instant would not give.
        """
        self._into.clear()
        self._out_of.clear()
        self._into_sorted.clear()
        for edge in edges:
            self._insert(edge)

    def _insert(self, edge: CouplingEdge) -> None:
        self._into.setdefault(edge.dst_id, {})[edge.src_id] = edge
        self._out_of.setdefault(edge.src_id, {})[edge.dst_id] = edge
        self._into_sorted.pop(edge.dst_id, None)

    def _remove(self, src_id: str, dst_id: str) -> None:
        self._into.get(dst_id, {}).pop(src_id, None)
        self._out_of.get(src_id, {}).pop(dst_id, None)
        self._into_sorted.pop(dst_id, None)

    def _keys(self) -> set[tuple[str, str]]:
        return {(src_id, dst_id) for dst_id, edges in self._into.items() for src_id in edges}

    def _delta(self, before: set[tuple[str, str]], *, pairs_evaluated: int) -> GraphDelta:
        after = self._keys()
        return GraphDelta(
            added=tuple(sorted(after - before)),
            removed=tuple(sorted(before - after)),
            edge_count=len(after),
            pairs_evaluated=pairs_evaluated,
        )


def _keep_mask(
    snapshot: CouplingSnapshot,
    policy: InterferencePruningPolicy,
    *,
    rows: npt.NDArray[np.intp] | None = None,
    columns: npt.NDArray[np.intp] | None = None,
) -> NDArrayB:
    """Which ordered pairs pass every pruning rule, as a full-size boolean matrix.

    Unrestricted, every pair is evaluated. With ``rows`` (transmitters) or ``columns``
    (receivers), only the selected rows and columns are evaluated and every other entry is
    ``False`` — an incremental refresh of the pairs a Control Knob can have changed.
    """
    size = len(snapshot.ids)
    everything = np.arange(size, dtype=np.intp)
    keep = np.zeros((size, size), dtype=np.bool_)
    if rows is None and columns is None:
        keep[:] = _passes(snapshot, policy, everything, everything)
        return keep
    if rows is not None:
        keep[rows, :] = _passes(snapshot, policy, rows, everything)
    if columns is not None:
        keep[:, columns] = _passes(snapshot, policy, everything, columns)
    return keep


def _passes(
    snapshot: CouplingSnapshot,
    policy: InterferencePruningPolicy,
    transmitters: npt.NDArray[np.intp],
    receivers: npt.NDArray[np.intp],
    *,
    backend: ComputeBackend | None = None,
) -> NDArrayB:
    """Evaluate the pruning rules on the cross product ``transmitters x receivers``."""
    tx_rows = transmitters[:, None]
    rx_columns = receivers[None, :]
    return coupling_prune_mask(
        snapshot.candidate[tx_rows, rx_columns],
        snapshot.overlap_hz[tx_rows, rx_columns],
        snapshot.tx_psd_dbm_hz[transmitters],
        snapshot.noise_dbm[receivers],
        snapshot.coupling_db[tx_rows, rx_columns],
        snapshot.rx_gain_db[tx_rows, rx_columns],
        snapshot.distance_m[tx_rows, rx_columns],
        min_i_over_n_db=policy.min_i_over_n_db,
        min_rx_interference_dbm=policy.min_rx_interference_dbm,
        max_distance_m=policy.max_distance_m,
        backend=backend,
    )
