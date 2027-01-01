"""``compile_scenario`` — Seam S1: the Scenario Compiler facade.

The compiler turns a declarative ``ScenarioSpec`` plus a target ``EngineCapabilityManifest``
into a deterministic ``BuildPlan``, intercepting every schema, compatibility, channel-authority,
trigger, stage-DAG and scoped single-writer violation before simulation compute starts.

Pipeline (each step raises a typed ``WsimError`` on the first violation, in deterministic order):

1. expand ``ScenarioPreset`` references into the canonical ``ScenarioSpec``;
2. check what the scenario requires of the host — Sionna RT where ``requires_sionna_rt`` is set —
   and refuse it, before anything is materialized, where the host lacks it;
3. check node / Radio Interface / link structural invariants — among them that the MAC by which a
   station grants its uplink is mounted at both ends of a link or at neither — and, when the
   scenario declares ``Satellite Node`` s, resolve the ``Constellation`` it names and check what
   must hold of them;
4. resolve and lock every bound plugin (SemVer range + capability subsets + params schema);
   reads;
9. grade the minimum ``confidence_level`` and assemble the ``BuildPlan``.

Determinism: no wall-clock time and no global RNG is read; every emitted sequence is sorted, so
recompiling the same scenario with shuffled input mapping keys yields an identical plan. The one
fact of the host a compilation reads is whether it has Sionna RT, and only for a scenario that
requires it; see :func:`check_host_requirements`.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from wsim.compiler._topology import ScenarioTopology
from wsim.compiler.capability import EngineCapability, validate_against_schema
from wsim.compiler.constellations import resolve_constellation
from wsim.compiler.control_dag import DEFAULT_CONTROL_BACKBONE, resolve_control_dag
from wsim.compiler.control_scope import (
    ControlInstance,
    arbitrate_writers,
    check_blackboard_reads,
    expand_scope_over,
)
from wsim.compiler.presets import expand_presets
from wsim.compiler.requirements import check_host_requirements
from wsim.compiler.semantics import (
    BoundAsset,
    check_channel_authority,
    check_keyed_sections,
    check_ntn_timing,
    check_protocol_stacks,
    check_satellites,
    check_station_granted_uplink,
    check_structure,
    check_trigger_policy,
    fallback_policies,
    grade_confidence,
)
from wsim.contracts.constellation import Constellation
from wsim.contracts.enums import PluginKind, PrimitiveCategory
from wsim.contracts.errors import (
    ArtifactIntegrityError,
    CapabilityMismatchError,
    ResourceNotFoundError,
    SchemaValidationError,
    SemanticValidationError,
)
from wsim.contracts.models import (
    BuildPlan,
    CollectedDataAsset,
    ControlStageSlot,
    EngineCapabilityManifest,
    LockedPlugin,
    MaterializedIrArtifact,
    ModelSpecRef,
    PluginBinding,
    PluginManifest,
    ScenarioPreset,
    ScenarioSpec,
    sha256_canonical,
)
from wsim.contracts.protocols import ArtifactStore, MaterializedPlugin, Materializer

_IR_VOLATILE_FIELDS = ("uri", "cache_hit")
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class _BoundPlugin:
    instance_id: str
    binding: PluginBinding
    manifest: PluginManifest


class _ResourceLookup[V]:
    """Resolves ``(id, version)``-keyed resources from an injected map or the artifact store.

    An injected mapping is authoritative: when it is supplied it is the only source. Only when
    it is omitted does the compiler fall back to the authoritative store.
    """

    def __init__(
        self,
        kind: str,
        mapping: Mapping[tuple[str, str], V] | None,
        fetch: Callable[[str, str], V] | None,
        key_of: Callable[[V], tuple[str, str]],
    ) -> None:
        self._kind = kind
        self._mapping = mapping
        self._fetch = fetch
        self._key_of = key_of
        self._cache: dict[tuple[str, str], V] = {}
        self._from_store: set[tuple[str, str]] = set()

    def require(self, resource_id: str, version: str) -> V:
        key = (resource_id, version)
        if key not in self._cache:
            self._cache[key] = self._fetch_one(resource_id, version)
        return self._cache[key]

    def optional(self, resource_id: str, version: str) -> V | None:
        """Return the resource, or ``None`` when it is not registered anywhere."""
        try:
            return self.require(resource_id, version)
        except ResourceNotFoundError:
            return None

    def fetched_from_store(self, resource_id: str, version: str) -> bool:
        return (resource_id, version) in self._from_store

    def offered(self, resource_id: str) -> tuple[str, ...] | None:
        """The versions of ``resource_id`` the injected mapping offers, newest first.

        ``None`` when no mapping was injected: a store answers for one ``(id, version)`` at a time
        and cannot say what it holds, so nothing can be listed or resolved against it.
        """
        if self._mapping is None:
            return None
        return tuple(
            _newest_first(
                version for offered_id, version in self._mapping if offered_id == resource_id
            )
        )

    def _fetch_one(self, resource_id: str, version: str) -> V:
        key = (resource_id, version)
        details = {f"{self._kind}_id": resource_id, "version": version}
        try:
            if self._mapping is not None:
                resolved = self._mapping[key]
            elif self._fetch is not None:
                resolved = self._fetch(resource_id, version)
                self._from_store.add(key)
            else:
                raise KeyError(key)
        except (KeyError, ResourceNotFoundError) as exc:
            # What the registry does offer is said with the refusal: a version a host no longer
            # serves is told apart from a plugin it never had.
            offered = self.offered(resource_id) or ()
            served = f"; {_served(offered)}" if offered else ""
            raise ResourceNotFoundError(
                f"unresolved {self._kind} '{resource_id}@{version}'{served}",
                details={**details, **({"offered_versions": list(offered)} if offered else {})},
            ) from exc
        if self._key_of(resolved) != key:
            found_id, found_version = self._key_of(resolved)
            raise ResourceNotFoundError(
                f"the {self._kind} registry returned '{found_id}@{found_version}' when "
                f"'{resource_id}@{version}' was requested",
                details=details,
            )
        return resolved


@dataclass(frozen=True)
class _Invocation:
    """One distinct Materialized Plugin invocation: identical invocations share an artifact."""

    plugin_id: str
    plugin_version: str
    params_sha256: str
    upstream_asset_ids: tuple[str, ...]


class _Materializations:
    """Resolves Materialized Plugin invocations through the injected ``Materializer``.

    An invocation's upstream assets are exactly the bound assets its params name by ``asset_id``:
    dependencies are declared, never guessed, so an unrelated binding cannot change a cache key
    or inflate the confidence grade.
    """

    def __init__(
        self,
        materializer: Materializer | None,
        implementations: Mapping[tuple[str, str], MaterializedPlugin] | None,
        assets: Iterable[CollectedDataAsset],
        *,
        seed: int,
        hardware_profile_tag: str,
        no_cache: bool,
    ) -> None:
        self._materializer = materializer
        self._implementations = implementations
        self._assets = {asset.asset_id: asset for asset in assets}
        self._seed = seed
        self._hardware_profile_tag = hardware_profile_tag
        self._no_cache = no_cache
        self._artifacts: dict[_Invocation, MaterializedIrArtifact] = {}

    def artifact_for(
        self,
        manifest: PluginManifest,
        params: Mapping[str, Any],
        *,
        where: str,
        engine: EngineCapability,
    ) -> MaterializedIrArtifact:
        """Materialize ``manifest`` with ``params`` once; return the resulting IR artifact."""
        upstream = _upstream_assets(params, self._assets)
        invocation = _Invocation(
            plugin_id=manifest.plugin_id,
            plugin_version=manifest.version,
            params_sha256=sha256_canonical(params),
            upstream_asset_ids=tuple(upstream),
        )
        cached = self._artifacts.get(invocation)
        if cached is not None:
            return cached

        plugin = f"{manifest.plugin_id}@{manifest.version}"
        if self._materializer is None:
            raise SemanticValidationError(
                f"{where} needs Materialized Plugin '{plugin}' to be materialized, but no "
                "Materializer was injected into compile_scenario"
            )
        key = (manifest.plugin_id, manifest.version)
        implementation = None if self._implementations is None else self._implementations.get(key)
        if implementation is None:
            raise ResourceNotFoundError(
                f"{where} needs Materialized Plugin '{plugin}', but no implementation of it was "
                "supplied in materialized_plugins",
                details={"plugin_id": manifest.plugin_id, "version": manifest.version},
            )
        artifact = self._materializer.resolve_or_materialize(
            implementation,
            manifest,
            copy.deepcopy(dict(params)),
            upstream,
            self._seed,
            hardware_profile_tag=self._hardware_profile_tag,
            no_cache=self._no_cache,
        )
        engine.require_ir_readable(artifact)
        self._artifacts[invocation] = artifact
        return artifact

    def artifacts(self) -> tuple[MaterializedIrArtifact, ...]:
        return tuple(
            sorted(
                self._artifacts.values(),
                key=lambda artifact: (artifact.ir_id, artifact.cache_key_sha256),
            )
        )

    def evidence(self) -> tuple[int, int]:
        """Return ``(calibrated_irs, model_irs)``: IRs fed by measured assets vs. model-only."""
        calibrated = sum(1 for invocation in self._artifacts if invocation.upstream_asset_ids)
        return calibrated, len(self._artifacts) - calibrated


def compile_scenario(
    spec: ScenarioSpec,
    capability: EngineCapabilityManifest,
    *,
    presets: Mapping[tuple[str, str], ScenarioPreset] | None = None,
    plugins: Mapping[tuple[str, str], PluginManifest] | None = None,
    assets: Mapping[tuple[str, str], CollectedDataAsset] | None = None,
    materialized_plugins: Mapping[tuple[str, str], MaterializedPlugin] | None = None,
    materializer: Materializer | None = None,
    store: ArtifactStore | None = None,
    constellations: Mapping[tuple[str, str], Constellation] | None = None,
    hardware_profile_tag: str = "cpu-generic",
    no_cache: bool = False,
    sionna_rt_available: bool | None = None,
) -> BuildPlan:
    """Compile ``spec`` against ``capability`` into a deterministic ``BuildPlan``.

    Lookup maps are injected for in-memory use; when one is omitted and ``store`` is supplied the
    compiler fetches presets, plugins and assets from the authoritative store instead and, on
    success, persists the finished plan — unless the store already holds this plan's digest, in
    which case nothing is written.

    A scenario that sets ``requires_sionna_rt`` is refused with :class:`CapabilityMismatchError` on
    a host without Sionna RT. ``sionna_rt_available`` says whether the host has it; left out, the
    host is asked (see :func:`check_host_requirements`).

    ``constellations`` holds the ``Constellation`` documents a scenario may name by its
    ``constellation_ref``, beside the four the platform ships; the one a scenario names is checked
    against its ``Satellite Node`` s and written on the plan (ADR-0015).

    A plugin binding names its plugin by a version or by a range (``^1.0.0``); ``plugins`` is the
    registry a range is resolved against and the judge of whether a version is served at all — see
    :func:`_pin_binding_versions`.
    """
    expanded = expand_presets(spec, presets, store=store)
    plugin_lookup = _ResourceLookup(
        "plugin",
        plugins,
        None if store is None else store.get_plugin,
        key_of=lambda manifest: (manifest.plugin_id, manifest.version),
    )
    expanded = _pin_binding_versions(expanded, plugin_lookup)
    check_host_requirements(expanded, sionna_rt_available=sionna_rt_available)
    topology = ScenarioTopology(expanded)
    engine = EngineCapability(capability)
    constellation = (
        None
        if expanded.constellation_ref is None
        else resolve_constellation(expanded.constellation_ref, constellations)
    )

    check_keyed_sections(expanded)
    check_structure(topology)
    check_satellites(topology, constellation)
    check_ntn_timing(topology, constellation)
    for fault_id, fault in expanded.faults.items():
        expand_scope_over(fault.target_scope, topology, what=f"fault '{fault_id}' target_scope")

    asset_lookup = _ResourceLookup(
        "asset",
        assets,
        None if store is None else store.get_asset,
        key_of=lambda asset: (asset.asset_id, asset.version),
    )

    bound = _resolve_bound_plugins(expanded, engine, plugin_lookup)
    bound_assets = _resolve_assets(expanded, asset_lookup, store)
    channel_evidence = check_channel_authority(
        topology, bound_assets, propagation=expanded.environment.propagation
    )

    materializations = _Materializations(
        materializer,
        materialized_plugins,
        (bound_asset.asset for bound_asset in bound_assets),
        seed=expanded.base_seed,
        hardware_profile_tag=hardware_profile_tag,
        no_cache=no_cache,
    )
    slot_plugins = _resolve_model_slots(expanded, engine, plugin_lookup, materializations)
    check_protocol_stacks(
        list(expanded.node_profiles.items()), lambda ref: _stack_category(engine, ref)
    )
    check_station_granted_uplink(topology)
    for item in bound:
        if item.manifest.kind is PluginKind.MATERIALIZED_MODEL:
            materializations.artifact_for(
                item.manifest,
                item.binding.params,
                where=f"plugin binding '{item.instance_id}'",
                engine=engine,
            )

    control_dag, knob_owners, blackboard_owners = _plan_control(bound, topology, engine)

    calibrated_irs, model_irs = materializations.evidence()
    plan = BuildPlan(
        build_plan_digest="0" * 64,
        scenario_canonical_digest=sha256_canonical(expanded),
        engine_capability_api=engine.api_version,
        expanded_scenario=expanded,
        creation_order=_creation_order(expanded, topology),
        resolved_plugins=_locked_plugins([item.manifest for item in bound], slot_plugins.values()),
        resolved_assets=_resolved_assets(bound_assets),
        materialized_irs=materializations.artifacts(),
        control_dag=control_dag,
        scoped_knob_owners=knob_owners,
        scoped_blackboard_owners=blackboard_owners,
        confidence_level=grade_confidence(
            channel_evidence,
            calibrated_irs=calibrated_irs,
            model_irs=model_irs,
            fallback_policies=fallback_policies(expanded),
        ),
        constellation=constellation,
    )
    plan = plan.model_copy(
        update={"build_plan_digest": sha256_canonical(build_plan_digest_payload(plan))}
    )
    if store is not None:
        _persist(store, plan)
    return plan


def _persist(store: ArtifactStore, plan: BuildPlan) -> None:
    """Persist ``plan`` unless the store already holds the plan with that digest.

    A ``BuildPlan`` is identified by ``build_plan_digest`` (the primary key of ``build_plans``).
    Recompiling an unchanged scenario therefore never writes a second row and never depends on
    whether the store's save is an upsert or rejects duplicates.
    """
    if not _holds_plan(store, plan.build_plan_digest):
        store.save_build_plan(plan)


def _holds_plan(store: ArtifactStore, build_plan_digest: str) -> bool:
    """True when the store already holds a plan with this digest.

    Both "not found" conventions are tolerated: raising ``ResourceNotFoundError`` (the contract's
    own convention, with a bare ``KeyError`` accepted from non-conforming stores) or returning
    ``None``.
    """
    try:
        return store.get_build_plan(build_plan_digest) is not None
    except (ResourceNotFoundError, KeyError):
        return False


def build_plan_digest_payload(plan: BuildPlan) -> dict[str, Any]:
    """Pre-image of ``build_plan_digest``: every semantic field, in canonical JSON.

    ``MaterializedIrArtifact.uri`` and ``cache_hit`` are call-local storage / performance facts
    and are excluded, so a cache hit or a different store location never changes the digest.
    """
    payload = plan.model_dump(mode="json")
    payload.pop("build_plan_digest")
    payload["materialized_irs"] = [
        {field: value for field, value in ir.items() if field not in _IR_VOLATILE_FIELDS}
        for ir in payload["materialized_irs"]
    ]
    return payload


def _pin_binding_versions(
    spec: ScenarioSpec, lookup: _ResourceLookup[PluginManifest]
) -> ScenarioSpec:
    """Write into every binding that names a version range the exact version it resolves to.

    A binding names its plugin by a version, ``1.1.0``, or by a range: ``^1.0.0``, or a range in the
    engine's own spelling, ``>=1.0.0,<2.0.0``. A range resolves to the newest version the registry
    offers inside it, and the plan then carries that version everywhere a run reads it — in the
    expanded scenario and in the plugins locked — so that what is locked is what runs.

    The registry is the ``plugins`` mapping of the compilation, the host's catalog where
    ``RunExecutor.compile`` passes it. It decides what is served: a store holds what earlier
    registries registered — a tracer at ``1.0.0`` whose manifest has since changed, say — and a
    binding naming that version is answered as one naming a version the host never had, not found
    and with the versions it does serve. A plugin that changed takes a version of its own for that
    reason, and a scenario written before the change names it by a range to keep compiling.
    """
    pinned: dict[str, PluginBinding] = {}
    for instance_id, binding in sorted(spec.plugin_bindings.items()):
        named = _range_named_by(
            binding.plugin_version, instance_id=instance_id, plugin_id=binding.plugin_id
        )
        if named is None:
            continue
        unresolved = f"unresolved plugin '{binding.plugin_id}@{binding.plugin_version}'"
        by = f" (plugin binding '{instance_id}' names it)"
        details: dict[str, Any] = {
            "instance_id": instance_id,
            "plugin_id": binding.plugin_id,
            "plugin_version": binding.plugin_version,
        }
        offered = lookup.offered(binding.plugin_id)
        if offered is None:
            raise ResourceNotFoundError(
                f"{unresolved}: a version range is resolved against the registry of plugins the"
                " host offers, and this compilation was given none to resolve it against{by}",
                details=details,
            )
        inside = [version for version in offered if _inside(named, version)]
        details["offered_versions"] = list(offered)
        if not inside:
            said = _served(tuple(offered)) or "the registry offers none of it"
            raise ResourceNotFoundError(
                f"{unresolved}: {said}, none inside the range{by}", details=details
            )
        pinned[instance_id] = binding.model_copy(update={"plugin_version": inside[0]})
    if not pinned:
        return spec
    return spec.model_copy(update={"plugin_bindings": {**spec.plugin_bindings, **pinned}})


def _inside(named: SpecifierSet, version: str) -> bool:
    """Whether the range ``named`` holds ``version``.

    A string that is not a version lies outside every range: it can be named exactly, never found
    by a range.
    """
    try:
        return named.contains(Version(version))
    except InvalidVersion:
        return False


def _range_named_by(version: str, *, instance_id: str, plugin_id: str) -> SpecifierSet | None:
    """The range ``version`` names, or ``None`` when it names one exact version.

    A caret is read as the package managers read it: ``^1.2.3`` is every 1.x from 1.2.3, ``^0.2.3``
    every 0.2.x from 0.2.3 and ``^0.0.3`` up to 0.0.4 — the range holds within the first part of the
    version that is not zero. Anything else that is not one version is read as a range in the
    engine's spelling (``>=1.0.0,<2.0.0``, ``~=1.0``); what is neither could never name a plugin and
    is refused here.
    """
    refused = SchemaValidationError(
        f"plugin binding '{instance_id}' names version '{version}' of plugin '{plugin_id}', which"
        " is neither a version nor a range of versions: write a version (1.1.0), a caret (^1.0.0)"
        " or a range (>=1.0.0,<2.0.0)",
        details={
            "instance_id": instance_id,
            "plugin_id": plugin_id,
            "plugin_version": version,
            "reason": "malformed_plugin_version",
        },
    )
    if version.startswith("^"):
        try:
            base = Version(version[1:])
        except InvalidVersion as exc:
            raise refused from exc
        if base.major > 0:
            bound = f"{base.major + 1}.0.0"
        elif base.minor > 0:
            bound = f"0.{base.minor + 1}.0"
        else:
            bound = f"0.0.{base.micro + 1}"
        return SpecifierSet(f">={base},<{bound}")
    try:
        Version(version)
    except InvalidVersion:
        pass
    else:
        return None
    try:
        return SpecifierSet(version)
    except InvalidSpecifier as exc:
        raise refused from exc


def _newest_first(versions: Iterable[str]) -> list[str]:
    """``versions`` newest first.

    One that is not a version stands after those that are, in their own order.
    """

    def key(version: str) -> tuple[int, Version | str]:
        try:
            return (0, Version(version))
        except InvalidVersion:
            return (1, version)

    return sorted(versions, key=key, reverse=True)


def _served(offered: tuple[str, ...]) -> str:
    """What the registry offers, as a clause: ``this host serves 1.1.0, 1.0.0 of it``."""
    return f"this host serves {', '.join(offered)} of it" if offered else ""


def _resolve_bound_plugins(
    spec: ScenarioSpec,
    engine: EngineCapability,
    lookup: _ResourceLookup[PluginManifest],
) -> tuple[_BoundPlugin, ...]:
    """Resolve, capability-check and params-validate every bound plugin."""
    bound: list[_BoundPlugin] = []
    for instance_id, binding in spec.plugin_bindings.items():
        manifest = lookup.require(binding.plugin_id, binding.plugin_version)
        engine.require_plugin_compatible(manifest)
        validate_against_schema(
            binding.params,
            manifest.config_schema,
            subject=f"params of plugin binding '{instance_id}' "
            f"(plugin '{manifest.plugin_id}@{manifest.version}')",
            context={"instance_id": instance_id, "plugin_id": manifest.plugin_id},
        )
        bound.append(_BoundPlugin(instance_id, binding, manifest))
    return tuple(bound)


def _resolve_assets(
    spec: ScenarioSpec, lookup: _ResourceLookup[CollectedDataAsset], store: ArtifactStore | None
) -> tuple[BoundAsset, ...]:
    """Resolve every data binding to its asset record; reject malformed or ambiguous records."""
    versions: dict[str, str] = {}
    resolved: list[BoundAsset] = []
    for binding in spec.data_bindings:
        asset = lookup.require(binding.asset_id, binding.asset_version)
        label = f"Collected Data Asset '{asset.asset_id}@{asset.version}'"
        if _SHA256_HEX.fullmatch(asset.sha256) is None:
            raise SchemaValidationError(
                f"{label} has a malformed sha256 digest '{asset.sha256}' "
                "(expected 64 lowercase hex characters)",
                details={
                    "asset_id": asset.asset_id,
                    "version": asset.version,
                    "sha256": asset.sha256,
                },
            )
        bound_version = versions.setdefault(asset.asset_id, asset.version)
        if bound_version != asset.version:
            raise SemanticValidationError(
                f"{label} is bound at two versions ('{bound_version}' and '{asset.version}'); "
                "a scenario must bind exactly one",
                details={
                    "asset_id": asset.asset_id,
                    "versions": sorted((bound_version, asset.version)),
                },
            )
        if store is not None and lookup.fetched_from_store(asset.asset_id, asset.version):
            _verify_asset_content(store, asset, label)
        resolved.append(BoundAsset(binding, asset))
    return tuple(resolved)


def _verify_asset_content(store: ArtifactStore, asset: CollectedDataAsset, label: str) -> None:
    """Re-verify the content digest of an asset the authoritative store handed out."""
    try:
        store.verify_file_sha256(asset.uri, asset.sha256)
    except ArtifactIntegrityError:
        raise
    except (OSError, ValueError) as exc:
        raise ArtifactIntegrityError(
            f"{label} could not be verified against its sha256: {exc}",
            details={"asset_id": asset.asset_id, "version": asset.version, "uri": asset.uri},
        ) from exc


def _resolved_assets(bound_assets: tuple[BoundAsset, ...]) -> tuple[CollectedDataAsset, ...]:
    unique = {(bound.asset.asset_id, bound.asset.version): bound.asset for bound in bound_assets}
    return tuple(unique[key] for key in sorted(unique))


def _iter_model_slots(
    spec: ScenarioSpec,
) -> Iterator[tuple[str, ModelSpecRef, frozenset[PrimitiveCategory]]]:
    """Yield ``(where, ref, allowed_categories)`` for every model slot in canonical order."""
    ch = frozenset({PrimitiveCategory.CHANNEL})
    mob = frozenset({PrimitiveCategory.MOBILITY})
    ant = frozenset({PrimitiveCategory.ANTENNA})
    mac_or_phy = frozenset({PrimitiveCategory.MAC, PrimitiveCategory.PHY})
    traf = frozenset({PrimitiveCategory.TRAFFIC})
    jam = frozenset({PrimitiveCategory.JAMMER})
    flt = frozenset({PrimitiveCategory.FAULT})

    yield "environment.propagation", spec.environment.propagation, ch
    if spec.environment.fallback_propagation is not None:
        yield "environment.fallback_propagation", spec.environment.fallback_propagation, ch
    for profile_id, profile in spec.node_profiles.items():
        yield f"node_profiles['{profile_id}'].mobility", profile.mobility, mob
        for interface in profile.interfaces:
            base = f"node_profiles['{profile_id}'].interfaces['{interface.interface_id}']"
            yield f"{base}.antenna", interface.antenna, ant
            yield f"{base}.protocol_stack", interface.protocol_stack, mac_or_phy
            if interface.propagation is not None:
                yield f"{base}.propagation", interface.propagation, ch
            for index, extra in enumerate(interface.extra_protocol_stacks):
                yield f"{base}.extra_protocol_stacks[{index}]", extra, mac_or_phy
    for flow_id, flow in spec.traffic_flows.items():
        yield f"traffic_flows['{flow_id}'].model", flow.model, traf
    for jammer_id, jammer in spec.jammers.items():
        yield f"jammers['{jammer_id}'].waveform", jammer.waveform, jam
    for fault_id, fault in spec.faults.items():
        yield f"faults['{fault_id}'].rule", fault.rule, flt


def _resolve_model_slots(
    spec: ScenarioSpec,
    engine: EngineCapability,
    plugin_lookup: _ResourceLookup[PluginManifest],
    materializations: _Materializations,
) -> dict[tuple[str, str], PluginManifest]:
    """Validate every model slot; return the Materialized Plugins any slot references.

    A slot resolves to an engine primitive (pinned by exact ``type`` and ``version``, matching the
    slot's expected primitive category) or, failing that, to a registered ``MATERIALIZED_MODEL``
    plugin whose IR is materialized here.
    """
    slot_plugins: dict[tuple[str, str], PluginManifest] = {}
    for where, ref, allowed_categories in _iter_model_slots(spec):
        primitive = engine.primitive_for(ref)
        if primitive is not None:
            if primitive.category not in allowed_categories:
                expected = ", ".join(sorted(cat.value for cat in allowed_categories))
                raise SemanticValidationError(
                    f"{where} references Engine Primitive '{ref.type}@{ref.version}' of category "
                    f"'{primitive.category.value}', but this slot expects {expected}",
                    details={
                        "where": where,
                        "model_type": ref.type,
                        "model_version": ref.version,
                        "category": primitive.category.value,
                        "expected_categories": sorted(cat.value for cat in allowed_categories),
                    },
                )
            engine.validate_primitive_params(ref, primitive, where=where)
            continue
        manifest = plugin_lookup.optional(ref.type, ref.version)
        if manifest is None:
            raise CapabilityMismatchError(
                f"{where} references model '{ref.type}@{ref.version}', which is neither an "
                "Engine Primitive the target engine provides nor a registered Materialized Plugin",
                details={
                    "where": where,
                    "model_type": ref.type,
                    "model_version": ref.version,
                },
            )
        if manifest.kind is not PluginKind.MATERIALIZED_MODEL:
            raise SemanticValidationError(
                f"{where} references plugin '{ref.type}@{ref.version}', which is a "
                f"{manifest.kind.value} plugin; a model slot must name an Engine Primitive or a "
                "Materialized Plugin",
                details={"where": where, "plugin_id": ref.type, "plugin_version": ref.version},
            )
        engine.require_plugin_compatible(manifest)
        validate_against_schema(
            ref.params,
            manifest.config_schema,
            subject=f"{where} (Materialized Plugin '{ref.type}@{ref.version}') params",
            context={"where": where, "model_type": ref.type, "model_version": ref.version},
        )
        materializations.artifact_for(manifest, ref.params, where=where, engine=engine)
        slot_plugins[(manifest.plugin_id, manifest.version)] = manifest
    return slot_plugins


def _stack_category(engine: EngineCapability, ref: ModelSpecRef) -> PrimitiveCategory | None:
    primitive = engine.primitive_for(ref)
    return None if primitive is None else primitive.category


def _upstream_assets(
    params: Mapping[str, Any], assets: Mapping[str, CollectedDataAsset]
) -> dict[str, CollectedDataAsset]:
    """The bound assets a ``MaterializedPlugin`` invocation names by ``asset_id`` in its params."""
    mentioned = _strings_in(params)
    return {asset_id: assets[asset_id] for asset_id in sorted(assets) if asset_id in mentioned}


def _strings_in(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, Mapping):
        return set().union(*(_strings_in(item) for item in value.values()))
    if isinstance(value, (list, tuple)):
        return set().union(*(_strings_in(item) for item in value))
    return set()


def _plan_control(
    bound: tuple[_BoundPlugin, ...],
    topology: ScenarioTopology,
    engine: EngineCapability,
) -> tuple[tuple[ControlStageSlot, ...], dict[str, str], dict[str, str]]:
    policies = [item for item in bound if item.manifest.kind is PluginKind.CONTROL_POLICY]
    for item in policies:
        check_trigger_policy(item.instance_id, item.binding.trigger)
        if item.manifest.stage is None:
            raise SemanticValidationError(
                f"control policy binding '{item.instance_id}' resolves plugin "
                f"'{item.manifest.plugin_id}@{item.manifest.version}' without a Control Stage "
                "placement; every CONTROL_POLICY manifest must declare the stage it runs in "
                f"relative to the backbone {list(DEFAULT_CONTROL_BACKBONE)}",
                details={
                    "instance_id": item.instance_id,
                    "plugin_id": item.manifest.plugin_id,
                    "plugin_version": item.manifest.version,
                },
            )
    placements = [item.manifest.stage for item in policies if item.manifest.stage is not None]
    stage_order = resolve_control_dag(placements)

    instances: list[ControlInstance] = []
    for item in policies:
        placement = item.manifest.stage
        assert placement is not None  # rejected above
        targets = expand_scope_over(
            item.binding.scope,
            topology,
            what=f"plugin binding '{item.instance_id}' ControlScope",
        )
        if not targets:
            raise SemanticValidationError(
                f"control policy binding '{item.instance_id}' has an empty ControlScope: it "
                "resolves to no target, so the policy could never act (use all_nodes=True for "
                "scenario-wide authority)",
                details={"instance_id": item.instance_id},
            )
        instances.append(
            ControlInstance(
                instance_id=item.instance_id,
                manifest=item.manifest,
                stage_name=placement.stage_name,
                stage_index=stage_order.index(placement.stage_name),
                targets=targets,
            )
        )
    knobs = {knob.knob_id: knob for knob in engine.manifest.knobs}
    knob_owners, blackboard_owners = arbitrate_writers(instances, knobs)
    check_blackboard_reads(instances)
    control_dag = tuple(
        ControlStageSlot(
            stage_name=stage,
            instance_ids=tuple(
                instance.instance_id for instance in instances if instance.stage_name == stage
            ),
        )
        for stage in stage_order
    )
    return control_dag, knob_owners, blackboard_owners


def _locked_plugins(
    manifests: Iterable[PluginManifest], *more: Iterable[PluginManifest]
) -> tuple[LockedPlugin, ...]:
    """Lock every distinct plugin the plan depends on by its canonical manifest digest."""
    unique: dict[tuple[str, str], PluginManifest] = {}
    for group in (manifests, *more):
        for manifest in group:
            unique[(manifest.plugin_id, manifest.version)] = manifest
    return tuple(
        LockedPlugin(
            plugin_id=manifest.plugin_id,
            version=manifest.version,
            kind=manifest.kind,
            manifest_sha256=sha256_canonical(manifest),
            dependencies_lock_hash=manifest.dependencies_lock_hash,
        )
        for _, manifest in sorted(unique.items())
    )


def _creation_order(spec: ScenarioSpec, topology: ScenarioTopology) -> tuple[str, ...]:
    """Deterministic assembly order: used profiles, nodes, interfaces, then relations."""
    used_profiles = sorted({node.profile_id for node in spec.nodes.values()})
    order = [f"node_profile:{profile_id}" for profile_id in used_profiles]
    for node_id in topology.node_ids:
        order.append(f"node:{node_id}")
        order.extend(f"interface:{node_id}:{m.interface_id}" for m in topology.mounts_of(node_id))
    order.extend(f"logical_link:{link_id}" for link_id in spec.logical_links)
    order.extend(f"traffic_flow:{flow_id}" for flow_id in spec.traffic_flows)
    order.extend(f"jammer:{jammer_id}" for jammer_id in spec.jammers)
    order.extend(f"fault:{fault_id}" for fault_id in spec.faults)
    return tuple(order)
