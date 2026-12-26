"""A scenario names a ``Constellation`` and declares ``Satellite Node`` s: Seam S1 accepts them.

What the compiler checks for any node it checks for a satellite — its profile, its Radio
Interfaces, the links that reach it — and three things more, because a satellite's place is not
its own to give (ADR-0015): it claims one satellite of the constellation it names, by a place that
exists; it mounts the mobility of an orbit, and no other node mounts it; and its links of the
roles a satellite has reach a satellite at the right end. The ``Constellation`` the scenario names
is resolved — from those the platform ships, or from one given to the compiler — and written on
the ``BuildPlan``, so that the plan a run is made from names the sky it was made under.

A scenario written before satellites keeps its digest: the fields added here are left out of what
such a scenario writes, which ``test_documents_written_before_satellites`` holds.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_engine_and_golden_phy.support import profile

from wsim.compiler import compile_scenario
from wsim.contracts import (
    BuildPlan,
    EngineCapabilityManifest,
    LinkRole,
    NodeRole,
    ScenarioSpec,
    SemanticValidationError,
    sha256_canonical,
)
from wsim.contracts.constellation import Constellation
from wsim.engine_ref import reference_capability_manifest

from .support import (
    ANTIPODE_PHASE_DEG,
    TEST_CONSTELLATION_REF,
    orbiting_constellation,
    satellite_node,
    satellite_profile,
    single_pass_scenario,
)

ROOT = Path(__file__).resolve().parents[2]


def compile_satellite(
    spec: ScenarioSpec,
    *constellations: Constellation,
    capability: EngineCapabilityManifest | None = None,
) -> BuildPlan:
    """Compile ``spec`` against ``capability`` — the reference engine's manifest by default —
    given the constellations it may name."""
    named = {item.ref: item for item in (constellations or (orbiting_constellation(),))}
    return compile_scenario(
        spec,
        capability if capability is not None else reference_capability_manifest(),
        constellations={(item.constellation_id, item.version): item for item in named.values()},
    )


def refused(spec: ScenarioSpec, *constellations: Constellation) -> SemanticValidationError:
    with pytest.raises(SemanticValidationError) as refused:
        compile_satellite(spec, *constellations)
    return refused.value


# ---------------------------------------------------------------------------
# Accepted, and pinned on the plan
# ---------------------------------------------------------------------------


def test_a_satellite_node_compiles_and_the_plan_carries_the_constellation_it_names() -> None:
    constellation = orbiting_constellation()

    plan = compile_satellite(single_pass_scenario(), constellation)

    assert plan.constellation == constellation
    assert plan.expanded_scenario.constellation_ref == constellation.ref
    node = plan.expanded_scenario.nodes["sat-1"]
    assert node.orbit is not None
    assert (node.orbit.shell_id, node.orbit.plane_index, node.orbit.satellite_index) == (
        "polar",
        0,
        0,
    )


def test_a_scenario_names_one_of_the_constellations_the_platform_ships_without_being_given_it() -> (
    None
):
    """``constellation_ref`` is all a scenario needs to name a preset: the compiler finds the four
    constellations the platform ships, as it finds no other."""
    from presets_examples.constellations import build_starlink_gen1_constellation

    spec = single_pass_scenario(
        constellation_ref="starlink-gen1@1.0.0",
        satellite=satellite_node(shell_id="shell-550-53", plane_index=66, satellite_index=5),
    )

    plan = compile_scenario(spec, reference_capability_manifest())

    assert plan.constellation == build_starlink_gen1_constellation()


def test_a_constellation_given_to_the_compiler_is_pinned_on_the_plan_and_names_the_run() -> None:
    """Two constellations under one name make two plans: the sky a run was made under is part of
    what identifies the plan."""
    overhead = compile_satellite(single_pass_scenario(), orbiting_constellation())
    antipode = compile_satellite(single_pass_scenario(), orbiting_constellation(ANTIPODE_PHASE_DEG))

    assert overhead.constellation is not None and antipode.constellation is not None
    assert overhead.constellation.ref == antipode.constellation.ref
    assert overhead.build_plan_digest != antipode.build_plan_digest
    assert overhead.scenario_canonical_digest == antipode.scenario_canonical_digest


def test_a_terrestrial_scenario_compiles_to_a_plan_that_names_no_constellation() -> None:
    from test_engine_and_golden_phy.support import single_link_scenario

    plan = compile_scenario(single_link_scenario(), reference_capability_manifest())

    assert plan.constellation is None
    assert "constellation" not in plan.model_dump(mode="json")
    assert plan.expanded_scenario.constellation_ref is None
    assert "constellation_ref" not in plan.expanded_scenario.model_dump(mode="json")
    assert "ground_origin" not in plan.expanded_scenario.model_dump(mode="json")


def test_a_scenario_may_say_where_its_frame_stands_on_earth() -> None:
    from wsim.contracts.models import GroundOrigin

    spec = single_pass_scenario().model_copy(
        update={"ground_origin": GroundOrigin(latitude_deg=45.0, longitude_deg=7.0)}
    )

    plan = compile_satellite(spec)

    assert plan.expanded_scenario.ground_origin is not None
    assert plan.expanded_scenario.ground_origin.latitude_deg == 45.0


def test_the_scenario_schema_the_console_reads_accepts_a_satellite_node_and_its_constellation() -> (
    None
):
    import jsonschema

    schema = json.loads(
        (ROOT / "schemas" / "scenario_spec.schema.json").read_text(encoding="utf-8")
    )

    document = single_pass_scenario().model_dump(mode="json")

    jsonschema.validate(document, schema)


# ---------------------------------------------------------------------------
# What a satellite node must be
# ---------------------------------------------------------------------------


def test_a_satellite_node_naming_a_shell_the_constellation_lacks_is_refused() -> None:
    error = refused(single_pass_scenario(satellite=satellite_node(shell_id="no-such-shell")))

    assert "no-such-shell" in error.args[0]
    assert error.details["shell_id"] == "no-such-shell"


def test_a_satellite_node_claiming_a_place_its_shell_does_not_have_is_refused() -> None:
    constellation = orbiting_constellation()
    for place in ({"plane_index": 1}, {"satellite_index": 3}):
        spec = single_pass_scenario(satellite=satellite_node(**place))  # type: ignore[arg-type]

        error = refused(spec, constellation)

        assert "sat-1" in error.args[0], place
        assert error.details["node_id"] == "sat-1"


def test_two_nodes_may_not_claim_one_satellite() -> None:
    spec = single_pass_scenario()
    spec.nodes["sat-2"] = satellite_node("sat-2")

    error = refused(spec)

    assert "sat-1" in error.args[0] and "sat-2" in error.args[0]


def test_a_node_of_another_role_may_not_claim_a_satellite() -> None:
    from wsim.contracts.models import HeterogeneousNodeSpec

    spec = single_pass_scenario()
    spec.nodes["ue"] = HeterogeneousNodeSpec(
        node_id="ue", profile_id="terminal", orbit=satellite_node().orbit
    )

    error = refused(spec)

    assert "ue" in error.args[0]


def test_a_satellite_node_mounts_the_mobility_of_an_orbit_and_no_other_node_mounts_it() -> None:
    still = single_pass_scenario()
    still.node_profiles["satellite"] = satellite_profile().model_copy(
        update={"mobility": still.node_profiles["terminal"].mobility}
    )
    error = refused(still)
    assert "mob.orbit.v1" in error.args[0] and "satellite" in error.args[0]

    orbiting_terminal = single_pass_scenario()
    orbiting_terminal.node_profiles["terminal"] = profile(
        "terminal",
        NodeRole.TERMINAL,
        orbiting_terminal.node_profiles["terminal"].interfaces[0],
        mobility="mob.orbit.v1",
    )
    error = refused(orbiting_terminal)
    assert "mob.orbit.v1" in error.args[0] and "terminal" in error.args[0]


def test_a_satellite_node_is_refused_a_position_because_its_place_is_its_orbits() -> None:
    node = satellite_node().model_copy(update={"position_m": (10.0, 0.0, 0.0)})
    spec = single_pass_scenario(satellite=node)

    error = refused(spec)

    assert "position_m" in error.args[0]


def test_a_scenario_with_a_satellite_node_must_name_a_constellation() -> None:
    error = refused(single_pass_scenario(constellation_ref=None))

    assert "constellation_ref" in error.args[0]


def test_a_scenario_naming_a_constellation_the_platform_does_not_ship_is_refused() -> None:
    spec = single_pass_scenario(constellation_ref="no-such-sky@1.0.0")

    with pytest.raises(Exception, match="no-such-sky@1.0.0"):
        compile_scenario(spec, reference_capability_manifest())


def test_a_constellation_named_at_another_version_than_it_is_known_is_refused() -> None:
    spec = single_pass_scenario(constellation_ref="test-orbit@2.0.0")

    with pytest.raises(Exception, match="test-orbit@2.0.0"):
        compile_satellite(spec, orbiting_constellation())


# ---------------------------------------------------------------------------
# The links that reach a satellite
# ---------------------------------------------------------------------------


def test_the_links_that_join_a_satellite_reach_it_at_the_right_end() -> None:
    def links(role: LinkRole, *, satellite_source: bool) -> ScenarioSpec:
        spec = single_pass_scenario(link_role=role)
        link = spec.logical_links["service-up"]
        if satellite_source:
            spec.logical_links["service-up"] = link.model_copy(
                update={
                    "src_node_id": "sat-1",
                    "src_interface_id": "service",
                    "dst_node_id": "ue",
                    "dst_interface_id": "rf0",
                }
            )
        return spec

    for role in (LinkRole.SERVICE, LinkRole.FEEDER):
        compile_satellite(links(role, satellite_source=False))
        compile_satellite(links(role, satellite_source=True))

    both = single_pass_scenario(link_role=LinkRole.INTER_SATELLITE)
    error = refused(both)
    assert "inter_satellite" in error.args[0]


def test_an_access_link_may_still_join_a_terminal_to_a_satellite_as_any_two_nodes() -> None:
    """A link of a terrestrial role is checked as it always was: the compiler does not read the
    roles of the nodes it joins."""
    plan = compile_satellite(single_pass_scenario(link_role=LinkRole.ACCESS))

    assert plan.expanded_scenario.logical_links["service-up"].link_role is LinkRole.ACCESS


def test_a_service_link_whose_two_ends_are_on_the_ground_is_refused() -> None:
    from test_engine_and_golden_phy.support import ScenarioBuilder, interface, profile

    builder = ScenarioBuilder("ground-service")
    builder.with_profiles(
        profile("a", NodeRole.TERMINAL, interface("rf0")),
        profile("b", NodeRole.TERMINAL, interface("rf0")),
    )
    builder.with_node("a", "a")
    builder.with_node("b", "b")
    builder.with_link("a", "rf0", "b", "rf0", role=LinkRole.SERVICE)
    spec = builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})

    error = refused(spec)

    assert "service" in error.args[0]
    assert error.details["link_role"] == "service"


# ---------------------------------------------------------------------------
# What a satellite scenario writes
# ---------------------------------------------------------------------------


def test_a_satellite_scenario_writes_the_fields_it_names_and_no_other() -> None:
    written = single_pass_scenario().model_dump(mode="json")

    assert written["constellation_ref"] == TEST_CONSTELLATION_REF
    assert "ground_origin" not in written
    assert written["nodes"]["sat-1"]["orbit"] == {
        "shell_id": "polar",
        "plane_index": 0,
        "satellite_index": 0,
    }
    assert "orbit" not in written["nodes"]["ue"]
    assert sha256_canonical(single_pass_scenario()) == sha256_canonical(
        ScenarioSpec.model_validate(written)
    )


def test_an_engine_without_the_mobility_of_an_orbit_refuses_a_satellite_scenario_at_compile() -> (
    None
):
    """The containerized engine declares no ``mob.orbit.v1``: a scenario with a ``Satellite Node``
    is refused for it before any compute starts, as the terrestrial engine it is (ADR-0015)."""
    from wsim.contracts import CapabilityMismatchError

    reference = reference_capability_manifest()
    terrestrial = EngineCapabilityManifest.model_validate(
        {
            **reference.model_dump(mode="json"),
            "primitives": [
                item
                for item in reference.model_dump(mode="json")["primitives"]
                if item["primitive_id"] != "mob.orbit.v1"
            ],
        }
    )

    with pytest.raises(CapabilityMismatchError, match="mob.orbit.v1"):
        compile_satellite(single_pass_scenario(), capability=terrestrial)
