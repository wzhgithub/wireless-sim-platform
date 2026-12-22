"""Routes of the ``Logical Link`` graph: a node that forwards but never sends must be harmless.

A ``RELAY`` or a ``GATEWAY`` can be the last hop of every route that reaches it — a gateway every
relay reports to, say. It then has no outgoing ``Logical Link``, and computing the routes must stop
there instead of failing.
"""

from __future__ import annotations

from collections.abc import Callable

from wsim.contracts import LinkRole
from wsim.engine_ref.dual_graph import LogicalLink, LogicalLinkGraph


def link(link_id: str, source: str, target: str) -> LogicalLink:
    return LogicalLink(
        link_id=link_id,
        src_node_id=source,
        src_interface_id="rf0",
        dst_node_id=target,
        dst_interface_id="rf0",
        link_role=LinkRole.ACCESS,
    )


def forwards(*node_ids: str) -> Callable[[str], bool]:
    return lambda node_id: node_id in node_ids


def test_a_forwarding_node_that_is_only_a_destination_ends_the_routes_that_reach_it() -> None:
    graph = LogicalLinkGraph([link("t0>r0", "t0", "r0"), link("t1>r0", "t1", "r0")])

    routes = graph.routes(can_forward=forwards("r0"), is_active=lambda node_id: True)

    assert routes == {
        ("t0", "r0"): graph.links["t0>r0"],
        ("t1", "r0"): graph.links["t1>r0"],
    }


def test_a_forwarding_node_reached_through_another_node_ends_the_search_there() -> None:
    graph = LogicalLinkGraph([link("t0>r0", "t0", "r0"), link("r0>g0", "r0", "g0")])

    routes = graph.routes(can_forward=forwards("r0", "g0"), is_active=lambda node_id: True)

    assert routes == {
        ("t0", "r0"): graph.links["t0>r0"],
        ("t0", "g0"): graph.links["t0>r0"],  # the first hop of the path t0 > r0 > g0
        ("r0", "g0"): graph.links["r0>g0"],
    }
