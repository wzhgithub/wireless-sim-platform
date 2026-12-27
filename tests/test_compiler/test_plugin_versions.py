"""A plugin binding names a version exactly or by a range, and the registry decides what is served.

A plugin whose manifest changes takes a version of its own: the two channel tracers went from
``1.0.0`` to ``1.1.0`` when a traced link learned to follow an end that walks, and the registry
offers ``1.1.0`` of them alone. A scenario written before that may name the plugin by a range, as
``^1.0.0``. The compiler resolves the range to the newest version the registry offers inside it and
pins that version into the plan, so that what is locked is what runs. A scenario that names a
version the registry does not offer is answered as the platform answers a plugin it cannot resolve
— not found, and saying which versions it does serve — whatever a store still holds under that
version.

The registry is the ``plugins`` mapping a compilation is given: the host's ``PluginCatalog`` where
``RunExecutor.compile`` passes it. ``tests/test_gateway_and_cli/test_campus_walk.py`` runs a store
kept from an earlier build through the command line.
"""

from __future__ import annotations

import pytest

from wsim.compiler import compile_scenario
from wsim.contracts import (
    BuildPlan,
    PluginManifest,
    ResourceNotFoundError,
    ScenarioSpec,
    SchemaValidationError,
)

from .support import (
    BACKBONE_PRESET_ID,
    BACKBONE_PRESET_VERSION,
    OCCUPANCY_TOPIC,
    POWER_PLUGIN_ID,
    SENSING_PLUGIN_ID,
    assert_error,
    backbone_preset,
    control_binding,
    control_manifest,
    engine_manifest,
    happy_plugins,
    happy_scenario,
)


def registry(*sensing_versions: str) -> dict[tuple[str, str], PluginManifest]:
    """The happy path's plugins, the sensing policy offered under ``sensing_versions`` alone."""
    others = {key: item for key, item in happy_plugins().items() if key[0] != SENSING_PLUGIN_ID}
    offered = {
        (SENSING_PLUGIN_ID, version): control_manifest(
            SENSING_PLUGIN_ID,
            stage="sensing",
            version=version,
            writes_blackboard_topics=(OCCUPANCY_TOPIC,),
            requires_observables=("interference_dbm", "sinr_db"),
        )
        for version in sensing_versions
    }
    return {**others, **offered}


def sensing_bound_by(version: str) -> ScenarioSpec:
    """The happy path's scenario, its sensing policy bound under ``version``."""
    scenario = happy_scenario()
    return scenario.model_copy(
        update={
            "plugin_bindings": {
                **scenario.plugin_bindings,
                "sensing": control_binding("sensing", SENSING_PLUGIN_ID, version=version),
            }
        }
    )


def compile_with(spec: ScenarioSpec, plugins: dict[tuple[str, str], PluginManifest]) -> BuildPlan:
    return compile_scenario(
        spec,
        engine_manifest(),
        presets={(BACKBONE_PRESET_ID, BACKBONE_PRESET_VERSION): backbone_preset()},
        plugins=plugins,
    )


def locked(plan: BuildPlan) -> list[tuple[str, str]]:
    return sorted((item.plugin_id, item.version) for item in plan.resolved_plugins)


def test_a_range_resolves_to_the_newest_version_the_registry_offers() -> None:
    """``^1.0.0`` names every 1.x. Of the two the registry offers, the newer is taken, and the plan
    carries that version where a run reads it: in the binding of the expanded scenario and among
    the plugins the plan locks. The plan is the plan of a scenario that names that version outright,
    so the two make one run."""
    offered = registry("1.0.0", "1.1.0")

    plan = compile_with(sensing_bound_by("^1.0.0"), offered)

    assert plan.expanded_scenario.plugin_bindings["sensing"].plugin_version == "1.1.0"
    assert locked(plan) == [(POWER_PLUGIN_ID, "1.0.0"), (SENSING_PLUGIN_ID, "1.1.0")]
    assert (
        plan.build_plan_digest == compile_with(sensing_bound_by("1.1.0"), offered).build_plan_digest
    )
    # The newest is read off the versions, not off the order the registry lists them in.
    listed_the_other_way = dict(reversed(list(offered.items())))
    assert compile_with(sensing_bound_by("^1.0.0"), listed_the_other_way) == plan


@pytest.mark.parametrize(
    ("offered", "named", "resolved"),
    [
        # A caret on 0.x holds within 0.x, as a caret on 1.x holds within 1.x.
        (("0.2.3", "0.3.0", "1.0.0"), "^0.2.3", "0.2.3"),
        (("1.1.0", "1.2.3", "2.0.0"), "^1.1.0", "1.2.3"),
        # A range in the engine's own spelling resolves the same way.
        (("1.1.0", "1.2.3", "2.0.0"), ">=1.1.0,<1.2.0", "1.1.0"),
    ],
)
def test_what_a_caret_and_a_range_name(offered: tuple[str, ...], named: str, resolved: str) -> None:
    plan = compile_with(sensing_bound_by(named), registry(*offered))

    assert plan.expanded_scenario.plugin_bindings["sensing"].plugin_version == resolved


def test_a_range_asks_for_no_more_than_what_the_registry_offers() -> None:
    """A range asks for what lies inside it: where the registry offers ``1.0.0`` alone, ``^1.0.0``
    is ``1.0.0``."""
    plan = compile_with(sensing_bound_by("^1.0.0"), registry("1.0.0"))

    assert locked(plan) == [(POWER_PLUGIN_ID, "1.0.0"), (SENSING_PLUGIN_ID, "1.0.0")]


def test_a_range_no_offered_version_satisfies_is_unresolved_and_says_what_is_offered() -> None:
    with pytest.raises(ResourceNotFoundError) as exc_info:
        compile_with(sensing_bound_by("^2.0.0"), registry("1.0.0", "1.1.0"))

    error = assert_error(exc_info, "RESOURCE_NOT_FOUND", 404)
    assert f"{SENSING_PLUGIN_ID}@^2.0.0" in error.message
    assert "1.0.0" in error.message and "1.1.0" in error.message
    assert error.details["offered_versions"] == ["1.1.0", "1.0.0"]


def test_an_exact_version_the_registry_does_not_offer_is_unresolved_and_says_what_is() -> None:
    """The answer to a version the host no longer serves is the answer to a plugin it cannot
    resolve: not found, with the versions it does serve. It is never a fault of the store."""
    with pytest.raises(ResourceNotFoundError) as exc_info:
        compile_with(happy_scenario(), registry("1.1.0"))

    error = assert_error(exc_info, "RESOURCE_NOT_FOUND", 404)
    assert f"{SENSING_PLUGIN_ID}@1.0.0" in error.message
    assert "1.1.0" in error.message
    assert error.details == {
        "plugin_id": SENSING_PLUGIN_ID,
        "version": "1.0.0",
        "offered_versions": ["1.1.0"],
    }


def test_a_version_that_is_neither_a_version_nor_a_range_is_refused_as_malformed() -> None:
    with pytest.raises(SchemaValidationError) as exc_info:
        compile_with(sensing_bound_by("latest"), registry("1.0.0"))

    error = assert_error(exc_info, "SCHEMA_VALIDATION_ERROR", 400)
    assert "latest" in error.message
    assert error.details["instance_id"] == "sensing"
