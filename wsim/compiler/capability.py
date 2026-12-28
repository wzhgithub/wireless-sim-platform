"""Engine Capability Manifest checks: SemVer decoupling, capability subsets, JSON Schema params.

A plugin never pins an engine baseline. It declares an ``engine_capability_api`` *range* plus the
primitives, observables and knobs it needs; the compiler checks both against the target
``EngineCapabilityManifest``. An engine minor upgrade that merely *adds* capabilities therefore
leaves every existing plugin compatible, while a breaking major or a withdrawn capability fails
fast with ``CapabilityMismatchError``.
"""

from __future__ import annotations

import json
import math
import threading
from collections import OrderedDict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from typing import Any

import jsonschema.validators as validators
from jsonschema.exceptions import SchemaError, ValidationError
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from wsim.contracts.errors import CapabilityMismatchError, SchemaValidationError
from wsim.contracts.models import (
    ControlKnobSpec,
    EngineCapabilityManifest,
    MaterializedIrArtifact,
    ModelSpecRef,
    PluginManifest,
    PrimitiveSchema,
)


def where_a_number_is_not_finite(value: Any) -> str | None:
    """The path to the first float inside ``value`` that is NaN or infinite, or ``None`` when
    there is none.

    ``value`` is walked through mappings and sequences however far they nest; a container is
    visited once, so one that holds itself ends the walk. The path names each step from the root,
    as ``exponent`` or ``velocity_mps[1]``, so that a refusal can say where the number was written.
    """
    seen: set[int] = set()
    pending: list[tuple[Any, str]] = [(value, "")]
    while pending:
        item, path = pending.pop()
        if isinstance(item, float):
            if not math.isfinite(item):
                return path
        elif isinstance(item, Mapping):
            if id(item) not in seen:
                seen.add(id(item))
                pending.extend(
                    (item_value, f"{path}.{key}" if path else str(key))
                    for key, item_value in reversed(list(item.items()))
                )
        elif isinstance(item, (list, tuple)) and id(item) not in seen:
            seen.add(id(item))
            pending.extend(
                (member, f"{path}[{index}]") for index, member in reversed(list(enumerate(item)))
            )
    return None


#: Bounded cache of validated, compiled JSON Schema validators keyed by canonical schema JSON.
_MAX_CACHED_VALIDATORS = 256
_VALIDATOR_CACHE_LOCK = threading.Lock()
_VALIDATOR_CACHE: OrderedDict[str, Any] = OrderedDict()


def _compiled_validator(schema: dict[str, Any]) -> Any:
    try:
        cache_key = json.dumps(schema, sort_keys=True, separators=(",", ":"))
    except TypeError:
        validator_cls = validators.validator_for(schema)
        validator_cls.check_schema(schema)
        return validator_cls(schema)
    with _VALIDATOR_CACHE_LOCK:
        cached = _VALIDATOR_CACHE.get(cache_key)
        if cached is not None:
            _VALIDATOR_CACHE.move_to_end(cache_key)
            return cached
    validator_cls = validators.validator_for(schema)
    validator_cls.check_schema(schema)
    compiled = validator_cls(schema)
    with _VALIDATOR_CACHE_LOCK:
        _VALIDATOR_CACHE[cache_key] = compiled
        _VALIDATOR_CACHE.move_to_end(cache_key)
        while len(_VALIDATOR_CACHE) > _MAX_CACHED_VALIDATORS:
            _VALIDATOR_CACHE.popitem(last=False)
    return compiled


def validate_against_schema(
    instance: Any,
    schema: dict[str, Any],
    *,
    subject: str,
    context: Mapping[str, Any] | None = None,
) -> None:
    """Validate ``instance`` against a JSON Schema, raising ``SchemaValidationError`` on failure.

    ``subject`` names what is being validated (for example ``params of plugin binding 'x'``) and
    starts the error message; ``context`` is echoed into ``details`` so callers can locate the
    offending slot. Every violation is reported with its property path. Format assertions are
    deliberately *not* enforced: their availability depends on optional packages and would make
    the outcome differ between machines.

    A float inside ``instance`` that is NaN or infinite is refused first, wherever it is written.
    JSON has no way to write such a number, and it compares with nothing: a schema that bounds a
    value lets a NaN through, because a NaN is neither below nor above the bound. So a parameter
    of a model, a plugin binding or a generator that is not finite reaches no engine and no
    materializer.
    """
    not_finite = where_a_number_is_not_finite(instance)
    if not_finite is not None:
        raise SchemaValidationError(
            f"{subject} holds a number that is NaN or infinite at {not_finite}: every number must"
            " be finite",
            details={**(context or {}), "path": not_finite, "reason": "not_finite_number"},
        )
    try:
        validator = _compiled_validator(schema)
    except SchemaError as exc:
        raise SchemaValidationError(
            f"{subject} is checked against an invalid JSON Schema: {exc.message}",
            details={**(context or {}), "schema_error": exc.message},
        ) from exc
    errors = sorted(
        validator.iter_errors(instance),
        key=lambda error: (_path_of(error), error.message),
    )
    if errors:
        raise SchemaValidationError(
            f"{subject} failed JSON Schema validation: "
            + "; ".join(f"{_path_of(error)} {error.message}" for error in errors),
            details={
                **(context or {}),
                "errors": [
                    {"path": list(error.absolute_path), "message": error.message}
                    for error in errors
                ],
            },
        )


def _path_of(error: ValidationError) -> str:
    return "/".join(str(part) for part in error.absolute_path) or "<root>"


class EngineCapability:
    """Validated view over one ``EngineCapabilityManifest`` used for every compile-time check."""

    def __init__(self, manifest: EngineCapabilityManifest) -> None:
        self._manifest = manifest
        try:
            self._version = Version(manifest.engine_capability_api)
        except InvalidVersion as exc:
            raise CapabilityMismatchError(
                f"engine capability API version '{manifest.engine_capability_api}' "
                "is not a valid version",
                details={"engine_capability_api": manifest.engine_capability_api},
            ) from exc
        self._primitives = _unique_index(
            ((p.primitive_id, p.version) for p in manifest.primitives),
            manifest.primitives,
            what="engine primitive",
        )
        self._knobs = _unique_index(
            (knob.knob_id for knob in manifest.knobs), manifest.knobs, what="engine knob"
        )
        self._primitive_ids = frozenset(primitive_id for primitive_id, _ in self._primitives)
        self._observable_ids = frozenset(manifest.observables)

    @property
    def manifest(self) -> EngineCapabilityManifest:
        return self._manifest

    @property
    def api_version(self) -> str:
        return self._manifest.engine_capability_api

    def require_plugin_compatible(self, plugin: PluginManifest) -> None:
        """Check the plugin's SemVer range and required primitives/observables/knobs."""
        label = f"plugin '{plugin.plugin_id}@{plugin.version}'"
        details: dict[str, Any] = {
            "plugin_id": plugin.plugin_id,
            "plugin_version": plugin.version,
        }
        try:
            required_range = SpecifierSet(plugin.engine_capability_api)
        except InvalidSpecifier as exc:
            raise CapabilityMismatchError(
                f"{label} declares an unparseable engine_capability_api range "
                f"'{plugin.engine_capability_api}'",
                details={**details, "required_range": plugin.engine_capability_api},
            ) from exc
        if not required_range.contains(self._version):
            raise CapabilityMismatchError(
                f"{label} requires engine capability API '{plugin.engine_capability_api}', "
                f"but the target engine provides '{self.api_version}'",
                details={
                    **details,
                    "required_range": plugin.engine_capability_api,
                    "engine_capability_api": self.api_version,
                },
            )
        missing = {
            "missing_primitives": sorted(set(plugin.requires_primitives) - self._primitive_ids),
            "missing_observables": sorted(set(plugin.requires_observables) - self._observable_ids),
            "missing_knobs": sorted(
                (set(plugin.requires_knobs) | set(plugin.writes_knobs)) - set(self._knobs)
            ),
        }
        if any(missing.values()):
            raise CapabilityMismatchError(
                f"{label} requires capabilities the target engine does not provide: "
                + ", ".join(
                    f"{name}={values}" for name, values in sorted(missing.items()) if values
                ),
                details={**details, **missing},
            )

    def primitive_for(self, ref: ModelSpecRef) -> PrimitiveSchema | None:
        """Return the engine primitive exactly matching ``ref`` (``None`` if absent)."""
        return self._primitives.get((ref.type, ref.version))

    def validate_primitive_params(
        self, ref: ModelSpecRef, primitive: PrimitiveSchema, *, where: str
    ) -> None:
        """Validate a model slot's ``params`` against the primitive's ``params_json_schema``."""
        validate_against_schema(
            ref.params,
            primitive.params_json_schema,
            subject=f"{where} (primitive '{primitive.primitive_id}@{primitive.version}') params",
            context={"where": where, "model_type": ref.type, "model_version": ref.version},
        )

    def knob(self, knob_id: str) -> ControlKnobSpec | None:
        return self._knobs.get(knob_id)

    def require_ir_readable(self, artifact: MaterializedIrArtifact) -> None:
        """Reject a Materialized IR whose kind the target engine has no reader for."""
        if artifact.kind not in self._manifest.supported_ir_versions:
            supported = sorted(kind.value for kind in self._manifest.supported_ir_versions)
            raise CapabilityMismatchError(
                f"Materialized IR '{artifact.ir_id}' has kind '{artifact.kind.value}', which the "
                f"target engine cannot read; it supports {supported}",
                details={
                    "ir_id": artifact.ir_id,
                    "kind": artifact.kind.value,
                    "supported_ir_kinds": supported,
                },
            )


def _unique_index[K: Hashable, V](
    keys: Iterable[K], values: Sequence[V], *, what: str
) -> dict[K, V]:
    """Index ``values`` by ``keys``; entries sharing a key must be identical declarations."""
    index: dict[K, V] = {}
    for key, value in zip(keys, values, strict=True):
        previous = index.get(key)
        if previous is not None and previous != value:
            raise CapabilityMismatchError(
                f"engine capability manifest declares {what} '{key}' more than once "
                "with conflicting content",
                details={"key": str(key)},
            )
        index[key] = value
    return index
