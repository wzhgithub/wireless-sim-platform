"""Routing over a snapshot of ``Inter-Satellite Link`` s, as a pure function of the snapshot
(M4-T02).

A caller who holds the links of a constellation at one instant — as ``IslEdge`` s, each with the
time a signal takes over it and the capacity it carries — asks here for the best route from one
node to another (:func:`solve_isl_route`), or for the next hop of every node towards each of a set
of destinations (:func:`isl_routing_table`). The two objectives are the least delay, and the rule of
the constellation as :class:`wsim.engine_ref.inter_satellite.InterSatelliteRouting` reads it: the
path with the fewest hops and, among those of equal count, the one of least delay. In both a tie is
broken by the identifiers along the path, read from the source, so that the same snapshot gives the
same routes whatever order its links were declared in.

The search is the one the engine runs for its own table: from the destination over the links
reversed, so that one pass gives every node's route there. The first label settled for a node is
the best, and a node is never entered twice, so every route is simple. This module reads neither
the ephemerides nor the scenario, keeps no table between two calls and traces nothing: it is the
rule read for a snapshot the caller supplies, beside the engine's own routing and not in its place.

Nothing here reads a clock or draws a number.
"""

from __future__ import annotations

import heapq
import itertools
import math
import numbers
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

__all__ = ["IslEdge", "IslObjective", "IslRoute", "isl_routing_table", "solve_isl_route"]

#: What a route is chosen for: the least delay over its links, or the fewest hops and — among
#: routes of as many — the least delay.
IslObjective = Literal["min_hops", "min_delay"]

#: The two objectives, by name.
_OBJECTIVES: tuple[IslObjective, ...] = ("min_hops", "min_delay")

#: A link as the search reads it: the time a signal takes over it and the capacity it carries.
_Link = tuple[float, float]

#: A label of the search: the count of hops and the delay — or, by the least delay, the delay and
#: nought — and then the identifiers along the path, from the node the label is for towards the
#: destination. The first two never fall along a path, so the first label settled for a node is the
#: best, and among labels equal in both the path orders the heap.
_Label = tuple[float, float, tuple[str, ...]]


@dataclass(frozen=True)
class IslEdge:
    """One directed ``Inter-Satellite Link`` of a snapshot, from ``src_id`` to ``dst_id``: the time
    a signal takes over it, the capacity it carries, and whether it stands. A link that is down is
    declared but carries nothing."""

    src_id: str
    dst_id: str
    delay_s: float
    capacity_mbps: float
    link_up: bool = True


@dataclass(frozen=True)
class IslRoute:
    """A route over a snapshot: the nodes it passes, ``src_id`` first and ``dst_id`` last; the sum
    of the delays of its links; and the least capacity among them."""

    src_id: str
    dst_id: str
    hops: tuple[str, ...]
    total_delay_s: float
    min_capacity_mbps: float


def _real(name: str, value: float) -> float:
    """``value`` as a plain float. A boolean, a number that is not finite and anything that is not
    a real number are refused."""
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueError(f"{name} is a real number, not {value!r}")
    if not math.isfinite(value):
        raise ValueError(f"{name} is finite, not {value!r}")
    return float(value)


def _identifier(name: str, value: str) -> str:
    """``value`` as the identifier of a node: a string that is not empty."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} is a non-empty string, not {value!r}")
    return value


def _links(
    edges: Iterable[IslEdge], objective: IslObjective, min_capacity_mbps: float
) -> dict[str, dict[str, _Link]]:
    """The edges that stand and carry ``min_capacity_mbps``, read backwards: by the node they lead
    to, then by the node they leave.

    Where several links join the same two nodes in the same direction, the one of least delay is
    kept and, among those of equal delay, the one of greatest capacity. No objective here trades
    delay for capacity beyond the floor, so the others are never taken, and which of them was
    declared first changes nothing.

    Every edge is checked, also one that stands on no route asked for.
    """
    if objective not in _OBJECTIVES:
        raise ValueError(f"objective is one of {', '.join(_OBJECTIVES)}, not {objective!r}")
    floor = _real("min_capacity_mbps", min_capacity_mbps)
    if floor < 0.0:
        raise ValueError(f"a floor of capacity is not negative, not {floor!r}")
    links: dict[str, dict[str, _Link]] = {}
    for edge in edges:
        if not isinstance(edge, IslEdge):
            raise ValueError(f"every edge is an IslEdge, not {edge!r}")
        src_id = _identifier("the src_id of an edge", edge.src_id)
        dst_id = _identifier("the dst_id of an edge", edge.dst_id)
        name = f"the link {src_id} -> {dst_id}"
        delay_s = _real(f"the delay_s of {name}", edge.delay_s)
        capacity_mbps = _real(f"the capacity_mbps of {name}", edge.capacity_mbps)
        if delay_s < 0.0 or capacity_mbps < 0.0:
            raise ValueError(f"neither the delay nor the capacity of {name} is negative")
        if not isinstance(edge.link_up, bool):
            raise ValueError(f"link_up is a boolean, not {edge.link_up!r}")
        if not edge.link_up or capacity_mbps < floor:
            continue
        kept = links.setdefault(dst_id, {})
        best = kept.get(src_id)
        if best is None or (delay_s, -capacity_mbps) < (best[0], -best[1]):
            kept[src_id] = (delay_s, capacity_mbps)
    return links


def _routes_to(
    links: dict[str, dict[str, _Link]],
    destination: str,
    objective: IslObjective,
    *,
    stop: str | None = None,
) -> dict[str, tuple[str, ...]]:
    """For every node that reaches ``destination`` over ``links``, the best of its paths there; the
    search ends once ``stop`` is settled, when a node is named.

    The search starts at ``destination`` and walks the links backwards. A label is ``(hops, delay,
    path)`` by the fewest hops and ``(delay, 0, path)`` by the least delay, the path being the
    identifiers from the label's node towards the destination: a tie in the first two is ordered by
    it. A node is settled once, so no path enters a node twice.
    """
    fewest_hops_first = objective == "min_hops"
    settled: dict[str, tuple[str, ...]] = {}
    heap: list[_Label] = [(0.0, 0.0, (destination,))]
    while heap:
        first, second, path = heapq.heappop(heap)
        node = path[0]
        if node in settled:
            continue
        settled[node] = path
        if node == stop:
            break
        for source, (leg_s, _capacity_mbps) in links.get(node, {}).items():
            if source in settled:
                continue
            extended = (source, *path)
            if fewest_hops_first:
                heapq.heappush(heap, (first + 1.0, second + leg_s, extended))
            else:
                heapq.heappush(heap, (first + leg_s, 0.0, extended))
    return settled


def solve_isl_route(
    edges: Iterable[IslEdge],
    src_id: str,
    dst_id: str,
    *,
    objective: IslObjective = "min_delay",
    min_capacity_mbps: float = 0.0,
) -> IslRoute | None:
    """The best route from ``src_id`` to ``dst_id`` over a snapshot of directed links, or ``None``
    when no route made of the links that stand and carry ``min_capacity_mbps`` reaches it.

    By ``min_delay`` the route is the one of least total delay; by ``min_hops`` the one with the
    fewest links and, among those of as many, the one of least delay — the rule of the
    constellation. In both a tie is broken by the identifiers along the path, read from ``src_id``:
    the lexicographically smallest path is taken. The route's capacity is the least capacity of its
    links, and a link whose capacity is below the floor is not taken (one exactly at it still is).

    From a node to itself the route is that node alone, with no delay and no limit on the capacity.

    An edge with a negative, a non-finite or a boolean delay or capacity, an edge that is not an
    ``IslEdge``, an objective other than the two, an identifier that is empty or not a string and a
    floor of capacity that is negative or not finite are refused with a ``ValueError``.
    """
    links = _links(edges, objective, min_capacity_mbps)
    src_id = _identifier("src_id", src_id)
    dst_id = _identifier("dst_id", dst_id)
    if src_id == dst_id:
        return IslRoute(src_id, dst_id, (src_id,), 0.0, math.inf)
    path = _routes_to(links, dst_id, objective, stop=src_id).get(src_id)
    if path is None:
        return None
    legs = [links[after][before] for before, after in itertools.pairwise(path)]
    return IslRoute(
        src_id,
        dst_id,
        path,
        sum(delay_s for delay_s, _capacity in legs),
        min(capacity for _delay, capacity in legs),
    )


def isl_routing_table(
    edges: Iterable[IslEdge],
    destinations: Iterable[str],
    *,
    objective: IslObjective = "min_delay",
    min_capacity_mbps: float = 0.0,
) -> dict[tuple[str, str], str]:
    """The next hop of every node of a snapshot towards each of ``destinations``: ``(src_id,
    dst_id) -> next_hop_id``, one entry for each pair a route reaches, as
    :func:`solve_isl_route` gives it for that pair with the same objective and floor.

    A destination holds no entry towards itself, a destination nothing reaches holds none, and the
    entries come in the order of the destinations and then of the nodes settling — the same for a
    snapshot declared in any order.

    The edges are checked as :func:`solve_isl_route` checks them, and a destination that is empty
    or not a string is refused the same way.
    """
    links = _links(edges, objective, min_capacity_mbps)
    table: dict[tuple[str, str], str] = {}
    for destination in sorted({_identifier("a destination", node) for node in destinations}):
        for node, path in _routes_to(links, destination, objective).items():
            if node != destination:
                table[(node, destination)] = path[1]
    return table
