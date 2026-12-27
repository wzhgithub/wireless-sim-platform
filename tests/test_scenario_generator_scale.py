"""Seam S1 — the scenario generator where it was breaking: many clusters, and rings of one.

The generated network is the mesh the gateway offers from a form, and the starting point of the
High-Speed Heterogeneous Network simulation, which asks for twenty base stations and a thousand
terminals. Two defects kept it from either:

* an alpha terminal was named ``a{cluster}{index}``, so from the eleventh cluster on two
  terminals could share one name — ``a115`` is the sixteenth terminal of the first cluster and
  the sixth of the eleventh — and the later one silently replaced the earlier;
* a terminal whose ring held nothing but itself was linked to itself as its own backup, which
  the Scenario Compiler refuses.

Every expectation below is written out by hand from the generator's layout, never derived by
running the generator.
"""

from __future__ import annotations

from typing import Any

import pytest

from plugins_examples.scenario_generator import MeshScenarioGenerator
from wsim.compiler import compile_scenario
from wsim.contracts import BuildPlan, ScenarioSpec, sha256_canonical
from wsim.engine_ref import reference_capability_manifest
from wsim.store import SeededRng

#: The canonical digest of the two-cluster network of the first test, made from the seed 42
#: without monitors.
SMALL_NETWORK_DIGEST = "cfea40d4bc30f1610ec3a4d6a069e481ecf03a28e95b2ff95b49a7aefb23abc9"
#: The digest of the same network as the generator made it before the defects were fixed, and
#: makes it still: the ``ScenarioSpec`` since gained one field with a default,
#: ``requires_sionna_rt`` (ADR-0016), and the digest of every scenario moved by that field alone.
#: Without it the network digests to what it always did.
SMALL_NETWORK_DIGEST_BEFORE_REQUIRES_SIONNA_RT = (
    "396f92b81696969c082d96c03e035d46b5b5aa6bc899855bcdf59d4523d36573"
)


def generated(**settings: Any) -> ScenarioSpec:
    """The network the generator makes of ``settings`` from the seed 42, without monitors."""
    return MeshScenarioGenerator().generate({"monitors": 0, **settings}, SeededRng(42, "scenario"))


def self_loops(spec: ScenarioSpec) -> list[str]:
    return [
        link.link_id for link in spec.logical_links.values() if link.src_node_id == link.dst_node_id
    ]


def dangling_links(spec: ScenarioSpec) -> list[str]:
    return [
        link.link_id
        for link in spec.logical_links.values()
        if link.src_node_id not in spec.nodes or link.dst_node_id not in spec.nodes
    ]


# --------------------------------------------------------------------------
# What the generator made before is what it makes now
# --------------------------------------------------------------------------


def test_a_small_network_keeps_the_ids_the_places_and_the_links_it_always_had() -> None:
    """Up to ten clusters of ten terminals a terminal is ``a{cluster}{index}``: ``a10`` is the
    first terminal of the second cluster. Nothing of such a network changes with the fix."""
    spec = generated(clusters=2, terminals_per_cluster=4, bravo_terminals=8, gateways=2)

    alpha = {node_id for node_id in spec.nodes if node_id.startswith("a")}
    assert alpha == {"a00", "a01", "a02", "a03", "a10", "a11", "a12", "a13"}
    assert sha256_canonical(spec) == SMALL_NETWORK_DIGEST
    # The network itself is what the generator made before the fix: apart from the one field every
    # scenario gained since, it digests to what it always did.
    without_the_new_field = {
        field: value
        for field, value in spec.model_dump(mode="json").items()
        if field != "requires_sionna_rt"
    }
    assert sha256_canonical(without_the_new_field) == SMALL_NETWORK_DIGEST_BEFORE_REQUIRES_SIONNA_RT


@pytest.mark.parametrize(
    ("settings", "cluster", "first", "last"),
    [
        ({}, 0, "a00", "a07"),  # the defaults: four clusters of eight
        ({"clusters": 10, "terminals_per_cluster": 10}, 9, "a90", "a99"),
        ({"clusters": 20, "terminals_per_cluster": 50}, 13, "a13_0", "a13_49"),
        ({"clusters": 11, "terminals_per_cluster": 1}, 10, "a10_0", "a10_0"),
        ({"clusters": 2, "terminals_per_cluster": 11}, 0, "a0_0", "a0_10"),
    ],
)
def test_a_terminal_is_named_by_its_cluster_and_its_place_without_running_into_another(
    settings: dict[str, Any], cluster: int, first: str, last: str
) -> None:
    """Beyond ten clusters or ten terminals in a cluster the two numbers are parted by an
    underscore, so that no two terminals can spell the same name."""
    spec = generated(**settings)

    assert {first, last} <= set(spec.nodes)
    expected_count = settings.get("clusters", 4) * settings.get("terminals_per_cluster", 8)
    assert len([node_id for node_id in spec.nodes if node_id.startswith("a")]) == expected_count
    assert f"{first}-up" in spec.logical_links
    if first != last:
        assert f"{last}-up" in spec.logical_links


# --------------------------------------------------------------------------
# Twenty clusters of fifty terminals
# --------------------------------------------------------------------------


def test_twenty_clusters_of_fifty_terminals_keep_every_terminal_and_every_link() -> None:
    """A thousand alpha terminals, each on its own ring around its own relay and each with its
    own two links: none replaced by another, none named by a link that has no such node."""
    spec = generated(clusters=20, terminals_per_cluster=50, bravo_terminals=20, gateways=4)

    alpha = {f"a{cluster}_{index}" for cluster in range(20) for index in range(50)}
    assert alpha <= set(spec.nodes)
    # 1,000 alpha terminals, 20 relays, 4 gateways and 20 bravo terminals.
    assert len(spec.nodes) == 1044
    # 1,000 access links and 1,000 ring links to the relays; 20 bravo access links and, as each
    # gateway serves five bravo terminals, 20 bravo ring links; 20 relays to 4 gateways; and
    # 3 pairs of gateways joined both ways.
    assert len(spec.logical_links) == 1000 + 1000 + 20 + 20 + 20 * 4 + 3 * 2
    assert dangling_links(spec) == []
    assert self_loops(spec) == []


def test_a_terminal_of_a_large_network_is_joined_to_its_own_relay_and_its_own_neighbour() -> None:
    """``a13_7`` is the eighth terminal of the fourteenth cluster: its relay is ``r13`` and the
    terminal after it on the ring is ``a13_8``. Where two terminals had shared a name, the link
    kept under that name led to whichever relay was placed last."""
    spec = generated(clusters=20, terminals_per_cluster=50, bravo_terminals=20, gateways=4)

    up = spec.logical_links["a13_7-up"]
    assert (up.src_node_id, up.dst_node_id) == ("a13_7", "r13")
    ring = spec.logical_links["a13_7-ring"]
    assert (ring.src_node_id, ring.dst_node_id) == ("a13_7", "a13_8")
    # The last terminal of a ring closes it.
    closing = spec.logical_links["a13_49-ring"]
    assert (closing.src_node_id, closing.dst_node_id) == ("a13_49", "a13_0")


# --------------------------------------------------------------------------
# Rings of one
# --------------------------------------------------------------------------


def test_a_relay_with_a_single_terminal_links_it_without_a_backup_to_itself() -> None:
    """One terminal on a ring has no neighbour to fall back on, so it gets no ring link at all."""
    spec = generated(clusters=3, terminals_per_cluster=1, bravo_terminals=2, gateways=2)

    assert set(spec.nodes) == {"g0", "g1", "r0", "r1", "r2", "a00", "a10", "a20", "b00", "b01"}
    assert self_loops(spec) == []
    assert spec.logical_links["a10-up"].dst_node_id == "r1"
    alpha_ring_links = [
        link_id
        for link_id in spec.logical_links
        if link_id.startswith("a") and link_id.endswith("-ring")
    ]
    assert alpha_ring_links == []


def test_a_gateway_serving_a_single_bravo_terminal_leaves_it_without_a_backup_to_itself() -> None:
    """The only bravo terminal is served by ``g0`` and has no second one on its ring to fall
    back on."""
    spec = generated(bravo_terminals=1, gateways=2)

    assert self_loops(spec) == []
    assert spec.logical_links["g0-b00"].dst_node_id == "b00"
    assert "b00-ring" not in spec.logical_links


def test_a_gateway_serving_two_bravo_terminals_joins_them_as_each_others_backup() -> None:
    """Two bravo terminals behind one gateway are each other's neighbour: both ring links stay."""
    spec = generated(bravo_terminals=2, gateways=1)

    assert self_loops(spec) == []
    assert spec.logical_links["b00-ring"].dst_node_id == "b01"
    assert spec.logical_links["b01-ring"].dst_node_id == "b00"


# --------------------------------------------------------------------------
# The Scenario Compiler accepts what the generator makes
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "settings",
    [
        {"clusters": 2, "terminals_per_cluster": 4, "bravo_terminals": 8, "gateways": 2},
        {"clusters": 20, "terminals_per_cluster": 50, "bravo_terminals": 20, "gateways": 4},
        {"clusters": 3, "terminals_per_cluster": 1, "bravo_terminals": 2, "gateways": 2},
        {"clusters": 1, "terminals_per_cluster": 1, "bravo_terminals": 1, "gateways": 1},
        {"bravo_terminals": 1, "gateways": 2},
        {"clusters": 11, "terminals_per_cluster": 12, "bravo_terminals": 3, "gateways": 4},
        {"bravo_terminals": 0, "gateways": 2},
    ],
    ids=lambda settings: ",".join(f"{key}={value}" for key, value in settings.items()),
)
def test_the_compiler_accepts_what_the_generator_makes(settings: dict[str, Any]) -> None:
    """A generated network compiles against the Python engine's capability: every link joins
    two Radio Interfaces that exist and are not the same one."""
    spec = generated(**settings)

    plan = compile_scenario(spec, reference_capability_manifest())

    assert isinstance(plan, BuildPlan)
    assert plan.expanded_scenario == spec
