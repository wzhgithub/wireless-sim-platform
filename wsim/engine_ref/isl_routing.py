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

By the fewest hops the search is the one the engine runs for its own table: from the destination
over the links reversed, so that one pass gives every node's route there. By the least delay it
runs from the source, over the links forwards: a link without delay lets two paths tie, and the
tie is broken by the identifiers read from the source — which a search from the destination cannot
read in time, because it compares two labels at their first node. In both searches the first label
settled for a node is the best, and a node is never entered twice, so every route is simple.

The delay of a path is the exact sum of the delays of its links, each taken as the exact fraction
the float of it holds. Added exactly, the delays do not depend on the order they are added in, so a
path is never delayed less than a path it extends, and two whole paths are ordered as their parts
are. Added as floats they fail both ways: 0.2 and 0.1 come to more than 0.3, though 0.2, 0.1 and
0.2 come to as little as 0.3 and 0.2. A search that settles a node once could not honour such an
order, so it does not read one. A route reports its delay rounded to a float.

This module reads neither the ephemerides nor the scenario, keeps no table between two calls and
traces nothing: it is the rule read for a snapshot the caller supplies, beside the engine's own
routing and not in its place.

Nothing here reads a clock or draws a number.
"""

from __future__ import annotations

import heapq
import itertools
import math
import numbers
from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

__all__ = ["IslEdge", "IslObjective", "IslRoute", "isl_routing_table", "solve_isl_route"]

#: What a route is chosen for: the least delay over its links, or the fewest hops and — among
#: routes of as many — the least delay.
IslObjective = Literal["min_hops", "min_delay"]

#: The two objectives, by name.
_OBJECTIVES: tuple[IslObjective, ...] = ("min_hops", "min_delay")

#: A link as the search reads it: the time a signal takes over it, the capacity it carries, and
#: that time as the exact fraction the float of it holds.
_Link = tuple[float, float, Fraction]

#: A label of the search by the least delay: the exact delay of the path — the sum of the delays
#: of its links, each the exact fraction its float holds — nought, and the identifiers along the
#: path from its source. Among labels of equal delay the path orders the heap.
_LeastDelayLabel = tuple[Fraction, float, tuple[str, ...]]

#: A label of the search by the fewest hops: the count of links, the exact delay of the path, and
#: the identifiers along the path from its first node towards the destination. Among labels equal
#: in the first two the path orders the heap.
_FewestHopsLabel = tuple[float, Fraction, tuple[str, ...]]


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
    """A route over a snapshot: the nodes it passes, ``src_id`` first and ``dst_id`` last; the delay
    of its links, being their exact sum rounded to a float; and the least capacity among them."""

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
            kept[src_id] = (delay_s, capacity_mbps, Fraction(delay_s))
    return links


def _routes_to(
    links: dict[str, dict[str, _Link]], destination: str, *, stop: str | None = None
) -> dict[str, tuple[str, ...]]:
    """For every node that reaches ``destination`` over ``links`` — which are read backwards — the
    path there with the fewest links and, among those of as many, the least delay; the search ends
    once ``stop`` is settled, when a node is named.

    The search starts at ``destination`` and walks the links backwards. A label is ``(hops, delay,
    path)``: the count of links, the exact sum of the delays of the links, and the identifiers from
    the first node of the path towards ``destination``. A label of fewer hops sorts before every
    label of more, whatever the delays, so the label of a path without its last link is always
    settled before it; among labels of as many hops the heap takes the least delay and then the
    path. The first label settled for a node is therefore its best, and a node is settled once, so
    no path enters a node twice — also where links have no delay of their own.

    The delays are added exactly, so their sum does not depend on the end from which they are
    added: a label carries the sum of its path as a running total.
    """
    settled: dict[str, tuple[str, ...]] = {}
    heap: list[_FewestHopsLabel] = [(0.0, Fraction(0), (destination,))]
    while heap:
        hops, delay, path = heapq.heappop(heap)
        node = path[0]
        if node in settled:
            continue
        settled[node] = path
        if node == stop:
            break
        for source, (_leg_s, _capacity_mbps, leg) in links.get(node, {}).items():
            if source in settled:
                continue
            heapq.heappush(heap, (hops + 1.0, delay + leg, (source, *path)))
    return settled


def _forwards(links: dict[str, dict[str, _Link]]) -> dict[str, dict[str, _Link]]:
    """The links of ``links``, which are read backwards, read forwards: by the node they leave, then
    by the node they lead to."""
    forwards: dict[str, dict[str, _Link]] = {}
    for node, sources in links.items():
        for source, link in sources.items():
            forwards.setdefault(source, {})[node] = link
    return forwards


def _routes_from(
    links: dict[str, dict[str, _Link]], source: str, *, stop: frozenset[str] = frozenset()
) -> dict[str, tuple[str, ...]]:
    """For every node that ``source`` reaches over ``links`` — which are read forwards — the path
    of least delay from it and, among those of equal delay, the lexicographically smallest; the
    search ends once every node of ``stop`` is settled, when any is named.

    The search starts at ``source`` and walks the links forwards. A label is ``(delay, path)``:
    the exact sum of the delays of the links read from ``source``, and the identifiers in that
    order. The label of a path sorts before that of any path extending it: added exactly, the
    longer path has no less delay and, at an equal delay, reads after the path it begins with. This
    holds when a link has no delay of its own, and it is why the least delay is not searched from
    the destination: there two labels are compared at their first node, and one is settled before
    the label that would have read smaller in front of it is settled. So the first label settled
    for a node is its best — and the search may stop there — and a node is settled once, so no path
    enters a node twice.

    The delays are added exactly because, added as floats, a path can come to less than a path it
    extends: 0.2 and 0.1 come to more than 0.3, though 0.2, 0.1 and 0.2 come to as little as 0.3
    and 0.2. A node would then be settled on a sum that its whole path does not keep.
    """
    settled: dict[str, tuple[str, ...]] = {}
    remaining = set(stop)
    heap: list[_LeastDelayLabel] = [(Fraction(0), 0.0, (source,))]
    while heap:
        delay, _nought, path = heapq.heappop(heap)
        node = path[-1]
        if node in settled:
            continue
        settled[node] = path
        remaining.discard(node)
        if stop and not remaining:
            break
        for target, (_leg_s, _capacity_mbps, leg) in links.get(node, {}).items():
            if target in settled:
                continue
            heapq.heappush(heap, (delay + leg, 0.0, (*path, target)))
    return settled


def _best_path(
    links: dict[str, dict[str, _Link]], src_id: str, dst_id: str, objective: IslObjective
) -> tuple[str, ...] | None:
    """The best path from ``src_id`` to ``dst_id`` by ``objective``, or ``None`` when there is none:
    by the search each objective is read with, which :func:`_routes_to` and :func:`_routes_from`
    describe."""
    if objective == "min_hops":
        return _routes_to(links, dst_id, stop=src_id).get(src_id)
    return _routes_from(_forwards(links), src_id, stop=frozenset({dst_id})).get(dst_id)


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

    By ``min_delay`` the route is the one of least delay; by ``min_hops`` the one with the fewest
    links and, among those of as many, the one of least delay — the rule of the constellation. A
    route's delay is the exact sum of the ``delay_s`` of its links, each taken as the exact fraction
    its float holds, so that the order in which they are added counts for nothing. In both a tie
    is broken by the identifiers along the path, read from ``src_id``: the lexicographically
    smallest path is taken. The route's capacity is the least capacity of its links, and a link
    whose capacity is below the floor is not taken (one exactly at it still is).

    ``total_delay_s`` is the delay of the route rounded to the nearest float — the correctly
    rounded sum, as ``math.fsum`` gives it — or ``inf`` when the exact sum is beyond what a float
    holds. Two routes that are ordered differently may therefore report the same delay.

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
    path = _best_path(links, src_id, dst_id, objective)
    if path is None:
        return None
    legs = [links[after][before] for before, after in itertools.pairwise(path)]
    try:
        total_delay_s = math.fsum(delay_s for delay_s, _capacity, _exact in legs)
    except OverflowError:
        # The exact sum is beyond what a float holds.
        total_delay_s = math.inf
    return IslRoute(
        src_id,
        dst_id,
        path,
        total_delay_s,
        min(capacity for _delay, capacity, _exact in legs),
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
    :func:`solve_isl_route` gives it for that pair with the same objective and floor. The routes
    are ordered by the exact sum of the delays of their links — each ``delay_s`` taken as the exact
    fraction its float holds — and a tie is broken by the identifiers along the path from the
    source, so the table names the same next hop whichever order the links were declared in.

    A destination holds no entry towards itself, and a destination nothing reaches holds none. The
    entries come in a fixed order — by destination for the fewest hops, by source for the least
    delay — the same for a snapshot declared in any order. By the fewest hops one search from each
    destination gives every node's route to it; by the least delay the search runs from the source,
    as :func:`_routes_from` says, so it runs once for each node that has a link leaving it.

    The edges are checked as :func:`solve_isl_route` checks them, and a destination that is empty
    or not a string is refused the same way.
    """
    links = _links(edges, objective, min_capacity_mbps)
    destinations = sorted({_identifier("a destination", node) for node in destinations})
    table: dict[tuple[str, str], str] = {}
    if objective == "min_hops":
        for destination in destinations:
            for node, path in _routes_to(links, destination).items():
                if node != destination:
                    table[(node, destination)] = path[1]
        return table
    forwards = _forwards(links)
    for source in sorted(forwards):
        paths = _routes_from(forwards, source, stop=frozenset(destinations) - {source})
        for destination in destinations:
            reached = paths.get(destination)
            if reached is not None and reached != (source,):
                table[(source, destination)] = reached[1]
    return table
