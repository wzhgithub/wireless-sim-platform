"""What a scenario may declare of a ``Regenerative Payload`` and its ``Inter-Satellite Link`` s
(ADR-0015; Q44, Q45).

The contracts are extended by addition and with defaults: a constellation names its payload and,
with a ``Regenerative Payload``, may declare its links — their pattern, band, range limit and
antenna — and a scenario may name the cadence at which the rule of routing is read again. A
constellation or a scenario written before any of this keeps the digest it had. The compiler
refuses what does not hold: links under a transparent payload, a link between two satellites that
are not neighbours in the grid, and a cadence where no rule is read.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_engine_and_golden_phy.support import ScenarioBuilder, interface, profile

from wsim.contracts import NodeRole, SemanticValidationError
from wsim.contracts.constellation import Constellation, InterSatelliteLinks

from .regen_support import ISL_BAND, grid_constellation, isl_links, regenerative, satellite_node
from .support import orbiting_constellation
from .test_satellite_node import compile_satellite_plan


def links_scenario(
    sky: Constellation, pairs: tuple[tuple[tuple[int, int], tuple[int, int]], ...]
) -> Any:
    """A scenario under ``sky`` that declares the satellites of ``pairs`` — each a place in the
    plane — and one ``Inter-Satellite Link`` between the two of each pair, in both directions."""
    builder = ScenarioBuilder("declared-links", duration_s=0.1)
    builder.with_propagation("prop.log_distance.v1", exponent=3.0)
    builder.with_profiles(
        profile(
            "satellite",
            NodeRole.SATELLITE,
            interface("isl", ISL_BAND),
            mobility="mob.orbit.v1",
        )
    )
    for index, (first, second) in enumerate(pairs):
        for name, place in ((f"a{index}", first), (f"b{index}", second)):
            builder.nodes[name] = satellite_node(name, *place)
        for link in isl_links(f"a{index}", f"b{index}"):
            builder.links[link.link_id] = link
    return builder.build().model_copy(update={"constellation_ref": sky.ref})


# ---------------------------------------------------------------------------
# The contracts
# ---------------------------------------------------------------------------


def test_a_transparent_constellation_declares_no_links_and_keeps_its_digest() -> None:
    """A ``Transparent Payload`` uses no ``Inter-Satellite Link``: the contract refuses one that
    declares them, and one that declares none writes no word of them, so that a constellation
    written before the links keeps the digest it had."""
    transparent = orbiting_constellation()
    assert "inter_satellite_links" not in transparent.model_dump(mode="json")
    assert "inter_satellite_links" not in transparent.model_dump_json()

    with pytest.raises(ValueError, match="only with a Regenerative Payload"):
        Constellation.model_validate(
            {**transparent.model_dump(mode="json"), "inter_satellite_links": {"band": "Ka"}}
        )


def test_a_regenerative_constellation_declares_its_links_with_defaults() -> None:
    """A ``Regenerative Payload`` declares the grid by default, in Ka band, within five thousand
    kilometres, with an antenna of 40 dBi at each end — each a parameter of the document, and the
    last two assumptions of the contract."""
    links = regenerative(orbiting_constellation()).inter_satellite_links

    assert links is not None
    assert links.pattern == "grid"
    assert links.band == "Ka"
    assert links.range_limit_km == 5000.0
    assert links.antenna_gain_db == 40.0
    nearer = regenerative(orbiting_constellation(), range_limit_km=2500.0).inter_satellite_links
    assert nearer is not None and nearer.range_limit_km == 2500.0
    with pytest.raises(ValueError):
        InterSatelliteLinks(range_limit_km=0.0)


def test_a_scenario_names_the_cadence_of_the_rule_only_with_the_field_it_sets() -> None:
    """The cadence of the rule of routing is a field of the scenario with a default of one second
    in the engine: a scenario that names none writes no word of it, and one that names it must
    name a positive number of seconds."""
    from wsim.contracts import ScenarioSpec

    document = {
        "scenario_id": "plain",
        "duration_s": 1.0,
        "environment": {"propagation": {"type": "prop.free_space.v1", "version": "1.0.0"}},
    }
    plain = ScenarioSpec.model_validate(document)
    assert "satellite_routing_interval_s" not in plain.model_dump(mode="json")
    assert "satellite_routing_interval_s" not in plain.model_dump_json()
    with pytest.raises(ValueError):
        ScenarioSpec.model_validate({**document, "satellite_routing_interval_s": 0.0})
    named = ScenarioSpec.model_validate({**document, "satellite_routing_interval_s": 2.0})
    assert named.model_dump(mode="json")["satellite_routing_interval_s"] == 2.0


# ---------------------------------------------------------------------------
# What the compiler refuses
# ---------------------------------------------------------------------------


def test_the_compiler_refuses_a_link_under_a_transparent_payload() -> None:
    transparent = grid_constellation(with_a_regenerative_payload=False)
    spec = links_scenario(transparent, (((0, 0), (0, 1)),))

    with pytest.raises(SemanticValidationError, match="declares no inter_satellite links"):
        compile_satellite_plan(spec, constellation=transparent)


def test_the_compiler_refuses_a_link_between_satellites_that_are_not_neighbours_in_the_grid() -> (
    None
):
    """Two satellites two places apart along their plane, two planes apart at one place, in two
    shells, or at two places in two planes, are not neighbours of the grid; none may be joined."""
    sky = grid_constellation()
    far = (
        ((0, 0), (0, 2)),
        ((0, 0), (2, 0)),
        ((0, 0), (1, 1)),
    )
    for pair in far:
        with pytest.raises(SemanticValidationError, match="not neighbours in the grid"):
            compile_satellite_plan(links_scenario(sky, (pair,)), constellation=sky)


def test_the_compiler_accepts_a_link_between_neighbours_of_the_grid() -> None:
    """Next to one another in one plane — round the plane, whose last satellite stands next to its
    first — or at one place in two planes that stand next to one another: every such pair is a
    link of the grid, and a scenario declaring all of them compiles."""
    sky = grid_constellation(satellites_per_plane=22, plane_count=72)
    neighbours = (
        ((0, 0), (0, 1)),
        ((5, 20), (5, 21)),
        ((1, 0), (2, 0)),
        ((3, 4), (4, 4)),
        ((70, 5), (71, 5)),
    )
    for pairs in (neighbours, (((0, 0), (0, 21)),)):
        plan = compile_satellite_plan(links_scenario(sky, pairs), constellation=sky)
        assert plan.constellation is not None and plan.constellation.is_regenerative


def test_the_compiler_refuses_a_cadence_where_no_rule_of_routing_is_read() -> None:
    """A transparent constellation has no rule of routing, and a scenario under one that names the
    cadence of the rule is refused; under a ``Regenerative Payload`` the cadence is the scenario's
    to name, and is written on the plan."""
    transparent = grid_constellation(with_a_regenerative_payload=False)
    regen = grid_constellation()
    builder = ScenarioBuilder("cadence", duration_s=0.1)
    builder.with_node("ue", "terminal")
    builder.with_profiles(profile("terminal", NodeRole.TERMINAL, interface("rf0")))
    plain = builder.build().model_copy(update={"constellation_ref": transparent.ref})
    with_cadence = plain.model_copy(update={"satellite_routing_interval_s": 0.5})

    with pytest.raises(SemanticValidationError, match="satellite_routing_interval_s"):
        compile_satellite_plan(with_cadence, constellation=transparent)

    plan = compile_satellite_plan(
        with_cadence.model_copy(update={"constellation_ref": regen.ref}), constellation=regen
    )
    assert plan.expanded_scenario.satellite_routing_interval_s == 0.5
