"""Scenario Preset composition: strict ID-keyed merge/override and explicit ``remove_ids``.

Composition is layered, lowest precedence first:

1. every referenced ``ScenarioPreset`` in ``preset_refs`` order (a later preset overrides an
   earlier one by ID);
2. the scenario's own sections, which override every preset by ID.

Within one layer ``remove_ids`` is applied *before* that layer's own definitions are merged, so
``remove_ids`` + a same-ID definition is an explicit full replacement. Removing an ID that is
not present, or naming an unknown section, is an error rather than a silent no-op. Lists are
never concatenated positionally: an override replaces the whole object with the same ID.

A preset's ``default_analyzers`` are ``PluginBinding`` instances too. ``ScenarioSpec`` has no
separate analyzer section, so they join the expanded ``plugin_bindings`` namespace as a
lower-precedence "default" tier: a scenario may drop one through
``remove_ids: {plugin_bindings: [...]}``, while a collision with a preset's own binding id is
ambiguous and rejected.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from wsim.compiler._canonical import canonical_scenario
from wsim.compiler.capability import validate_against_schema
from wsim.contracts.errors import PresetMergeError, ResourceNotFoundError, SchemaValidationError
from wsim.contracts.models import PluginBinding, ScenarioPreset, ScenarioSpec
from wsim.contracts.protocols import ArtifactStore

# Sections of a ScenarioSpec that a scenario-level remove_ids entry may prune.
_SCENARIO_SECTIONS = (
    "faults",
    "jammers",
    "logical_links",
    "node_profiles",
    "nodes",
    "plugin_bindings",
    "traffic_flows",
)
# Sections of a ScenarioPreset that a preset-level remove_ids entry may prune.
_PRESET_SECTIONS = ("default_analyzers", "node_profiles", "plugin_bindings")
# Stable ID attribute of the entry stored in each preset section.
_PRESET_ENTRY_ID_FIELD = {
    "default_analyzers": "instance_id",
    "node_profiles": "profile_id",
    "plugin_bindings": "instance_id",
}
_YAML_SUFFIXES = frozenset({".yaml", ".yml"})
_JSON_SUFFIX = ".json"


def load_preset_file(path: str | Path) -> ScenarioPreset:
    """Load a YAML (``.yaml``/``.yml``) or JSON (``.json``) Scenario Preset bundle.

    The document is checked against the frozen ``ScenarioPreset`` JSON Schema before the model is
    constructed, so a value Pydantic would silently coerce (``"100"`` → ``100.0``) is rejected.
    """
    file = Path(path)
    if not file.is_file():
        raise ResourceNotFoundError(
            f"Scenario Preset file not found: {file}", details={"path": str(file)}
        )
    document = _read_preset_document(file)
    validate_against_schema(
        document, ScenarioPreset.model_json_schema(), subject=f"Scenario Preset file '{file}'"
    )
    try:
        preset = ScenarioPreset.model_validate(document)
    except ValidationError as exc:
        raise SchemaValidationError(
            f"Scenario Preset file '{file}' is not a valid ScenarioPreset",
            details={
                "path": str(file),
                "errors": [
                    {"loc": [str(part) for part in error["loc"]], "msg": error["msg"]}
                    for error in exc.errors()
                ],
            },
        ) from exc
    check_preset_keying(preset)
    return preset


def _read_preset_document(file: Path) -> dict[Any, Any]:
    suffix = file.suffix.lower()
    if suffix not in _YAML_SUFFIXES and suffix != _JSON_SUFFIX:
        raise SchemaValidationError(
            f"unsupported Scenario Preset file type '{suffix}' (expected .yaml, .yml or .json)",
            details={"path": str(file)},
        )
    try:
        text = file.read_text(encoding="utf-8")
        document = json.loads(text) if suffix == _JSON_SUFFIX else yaml.safe_load(text)
    except (UnicodeDecodeError, json.JSONDecodeError, yaml.YAMLError) as exc:
        raise SchemaValidationError(
            f"Scenario Preset file '{file}' could not be parsed: {exc}",
            details={"path": str(file)},
        ) from exc
    if not isinstance(document, dict):
        raise SchemaValidationError(
            f"Scenario Preset file '{file}' must contain a single mapping document",
            details={"path": str(file)},
        )
    return document


def check_preset_keying(preset: ScenarioPreset) -> None:
    """Reject a preset whose mapping keys are not exactly the stable IDs of their entries."""
    label = f"preset '{preset.preset_id}@{preset.version}'"
    for section, field in _PRESET_ENTRY_ID_FIELD.items():
        for key, entry in getattr(preset, section).items():
            entry_id: str = getattr(entry, field)
            if entry_id != key:
                raise PresetMergeError(
                    f"{label} is not strictly ID-keyed: {section} key '{key}' holds an entry "
                    f"whose {field} is '{entry_id}'",
                    details={
                        "section": section,
                        "key": key,
                        "entry_id": entry_id,
                        "preset_id": preset.preset_id,
                        "version": preset.version,
                    },
                )


def expand_presets(
    spec: ScenarioSpec,
    presets: Mapping[tuple[str, str], ScenarioPreset] | None = None,
    *,
    store: ArtifactStore | None = None,
) -> ScenarioSpec:
    """Return the expanded canonical ``ScenarioSpec`` with every preset applied."""
    fetch = _preset_fetcher(presets, store)
    state = _Composer()

    for ref in spec.preset_refs:
        preset = fetch(ref.preset_id, ref.version)
        check_preset_keying(preset)
        state.remove(
            preset.remove_ids,
            origin=f"preset '{ref.preset_id}@{ref.version}'",
            allowed=_PRESET_SECTIONS,
            joined=False,
        )
        state.sections["node_profiles"].update(preset.node_profiles)
        state.bindings.update(preset.plugin_bindings)
        state.analyzers.update(preset.default_analyzers)

    ambiguous = sorted(set(state.bindings) & set(state.analyzers))
    if ambiguous:
        raise PresetMergeError(
            "instance id is bound both as a plugin binding and as a default analyzer by presets: "
            + ", ".join(f"'{instance_id}'" for instance_id in ambiguous),
            details={"instance_ids": ambiguous},
        )

    # The scenario sees the joined binding namespace an author would find in the expanded spec.
    state.remove(spec.remove_ids, origin="scenario", allowed=_SCENARIO_SECTIONS, joined=True)

    for section, own in _scenario_sections(spec).items():
        state.sections[section].update(own)
    # Precedence: preset bindings < preset default analyzers < the scenario's own bindings.
    plugin_bindings = {**state.bindings, **state.analyzers, **spec.plugin_bindings}
    # The expanded scenario is the compiler's own canonical copy: it must never alias mutable
    # state (params dicts, binding maps) still owned by the caller's ScenarioSpec.
    return copy.deepcopy(
        canonical_scenario(
            spec.model_copy(
                update={
                    "preset_refs": (),
                    "remove_ids": {},
                    "plugin_bindings": plugin_bindings,
                    **{section: dict(entries) for section, entries in state.sections.items()},
                }
            )
        )
    )


def _scenario_sections(spec: ScenarioSpec) -> dict[str, Mapping[str, Any]]:
    return {
        "node_profiles": spec.node_profiles,
        "nodes": spec.nodes,
        "logical_links": spec.logical_links,
        "traffic_flows": spec.traffic_flows,
        "jammers": spec.jammers,
        "faults": spec.faults,
    }


class _Composer:
    """ID-keyed sections accumulated across composition layers (lowest precedence first)."""

    def __init__(self) -> None:
        self.sections: dict[str, dict[str, Any]] = {
            section: {} for section in _SCENARIO_SECTIONS if section != "plugin_bindings"
        }
        self.bindings: dict[str, PluginBinding] = {}
        self.analyzers: dict[str, PluginBinding] = {}

    def remove(
        self,
        remove_ids: Mapping[str, tuple[str, ...]],
        *,
        origin: str,
        allowed: Iterable[str],
        joined: bool,
    ) -> None:
        """Apply one layer's ``remove_ids``; every listed ID must already be present.

        ``joined`` selects the scenario-level view, in which ``plugin_bindings`` also covers the
        default analyzers inherited from presets.
        """
        allowed_sections = tuple(allowed)
        for section in sorted(remove_ids):
            if section not in allowed_sections:
                raise PresetMergeError(
                    f"{origin} names an unknown remove_ids section '{section}'",
                    details={"origin": origin, "section": section},
                )
            holders = self._holders(section, joined)
            for item_id in sorted(set(remove_ids[section])):
                holder = next((candidate for candidate in holders if item_id in candidate), None)
                if holder is None:
                    raise PresetMergeError(
                        f"{origin} removes {section} id '{item_id}', which is not present",
                        details={"section": section, "id": item_id},
                    )
                del holder[item_id]

    def _holders(self, section: str, joined: bool) -> list[dict[str, Any]]:
        if section == "plugin_bindings":
            return [self.bindings, self.analyzers] if joined else [self.bindings]
        if section == "default_analyzers":
            return [self.analyzers]
        return [self.sections[section]]


def _preset_fetcher(
    presets: Mapping[tuple[str, str], ScenarioPreset] | None, store: ArtifactStore | None
) -> Callable[[str, str], ScenarioPreset]:
    cache: dict[tuple[str, str], ScenarioPreset] = {}

    def fetch(preset_id: str, version: str) -> ScenarioPreset:
        key = (preset_id, version)
        if key not in cache:
            cache[key] = _require_preset(preset_id, version, presets, store)
        return cache[key]

    return fetch


def _require_preset(
    preset_id: str,
    version: str,
    presets: Mapping[tuple[str, str], ScenarioPreset] | None,
    store: ArtifactStore | None,
) -> ScenarioPreset:
    details = {"preset_id": preset_id, "version": version}
    try:
        if presets is not None:
            preset = presets[(preset_id, version)]
        elif store is not None:
            preset = store.get_preset(preset_id, version)
        else:
            raise KeyError((preset_id, version))
    except (KeyError, ResourceNotFoundError) as exc:
        raise ResourceNotFoundError(
            f"scenario references unknown preset '{preset_id}@{version}'", details=details
        ) from exc
    if (preset.preset_id, preset.version) != (preset_id, version):
        raise ResourceNotFoundError(
            f"preset registry returned '{preset.preset_id}@{preset.version}' "
            f"when '{preset_id}@{version}' was requested",
            details=details,
        )
    return preset
