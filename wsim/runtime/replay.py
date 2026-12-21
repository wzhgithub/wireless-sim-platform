"""Dual-track reproduction (ADR-0005 / ADR-0009): ``LIVE_REEXEC`` and ``ACTION_LOG_REPLAY``.

Every controlled run archives its decisions as a ``control_replay_log``: one
``ControlReplayEntry`` per plugin batch, holding the actions it decided, the ``Control Blackboard``
values it wrote and whether a fallback answered instead. That log supports two ways to reproduce a
run from its ``RunManifest``:

``LIVE_REEXEC``
    Run the same ``BuildPlan`` on the same engine with the live plugins again. Same plan, seed,
    engine and decisions give the same metrics, packet trace and control log byte for byte
    (Level 1 deterministic reproduction).

``ACTION_LOG_REPLAY``
    Run the engine and hand it the *logged* decisions instead of consulting any plugin. No plugin
    code runs, no worker is started, no GPU is touched, so the reproduction is exact even when the
    plugin is missing, has been replaced, reads a clock, or runs an accelerator whose floats differ
    between runs — which is how a GPU-backed policy reaches Level 1 reproduction.

What a replay needs
-------------------
The log says *what* each decision wrote; two other records say *how* to apply it, and both are
verified before the run starts:

* the ``BuildPlan`` — which the runner fetches from the store and checks against its digest — gives
  the stage order, the trigger calendar and the single-writer ownership of every write;
* the plan-time ``PluginManifest`` of each plugin that wrote a knob gives its ``decision_delay_s``
  (``Δt``): a commit falls due at ``sim_time_s + Δt``. The plan locks every manifest by digest, and
  :func:`locked_manifests` reads them from the store and checks each against that lock, so a
  manifest that was replaced cannot change when a replayed decision takes effect.

The knob's own ``apply_boundary`` and ``dirty_graphs`` come from the engine's capability manifest,
exactly as they did in the live run.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence

from wsim.compiler import knob_owner_key
from wsim.contracts import (
    ArtifactIntegrityError,
    BuildPlan,
    CapabilityMismatchError,
    ControlKnobSpec,
    ControlReplayEntry,
    LockedPlugin,
    PluginBinding,
    PluginKind,
    PluginManifest,
    ReplayMode,
    ResourceNotFoundError,
    RunManifest,
    RunnerState,
    ScheduledKnobCommit,
    SemanticValidationError,
    sha256_canonical,
)
from wsim.contracts.protocols import ArtifactStore, ControlStepHook, SimulationEngineAdapter
from wsim.runtime.blackboard import ScopedControlBlackboard
from wsim.runtime.control_bridge import ControlCalendar, commit_apply_time
from wsim.runtime.runner import run_simulation
from wsim.runtime.trace import CONTROL_LOG_CATEGORY, read_control_replay_parquet

__all__ = ["ActionLogReplayHook", "locked_manifests", "reproduce_run"]


def locked_manifests(
    plan: BuildPlan,
    store: ArtifactStore,
    *,
    kinds: Iterable[PluginKind] = (PluginKind.CONTROL_POLICY,),
) -> dict[tuple[str, str], PluginManifest]:
    """The plan-time manifests of the plugins ``plan`` locked, read from ``store``.

    Every manifest is checked against the ``manifest_sha256`` the plan locked it under; one that
    does not match was replaced after compilation and raises :class:`ArtifactIntegrityError`. A
    plugin the store does not know raises its :class:`ResourceNotFoundError`.
    """
    wanted = {kind for kind in kinds}
    manifests: dict[tuple[str, str], PluginManifest] = {}
    for locked in sorted(plan.resolved_plugins, key=lambda item: (item.plugin_id, item.version)):
        if locked.kind not in wanted:
            continue
        manifests[(locked.plugin_id, locked.version)] = _locked_manifest(locked, store)
    return manifests


def _registered_manifests(
    plan: BuildPlan, store: ArtifactStore
) -> dict[tuple[str, str], PluginManifest]:
    """Like :func:`locked_manifests`, but a plugin the store does not know is simply absent.

    A replay only needs the manifest of a plugin that logged a knob write (for its ``Δt``); the
    hook names the missing one when it is actually needed, instead of refusing the run for a
    blackboard-only plugin that was never registered.
    """
    manifests: dict[tuple[str, str], PluginManifest] = {}
    for locked in plan.resolved_plugins:
        if locked.kind is not PluginKind.CONTROL_POLICY:
            continue
        try:
            manifest = store.get_plugin(locked.plugin_id, locked.version)
        except ResourceNotFoundError:
            continue
        supplied = sha256_canonical(manifest)
        if supplied != locked.manifest_sha256:
            raise ArtifactIntegrityError(
                f"plugin '{locked.plugin_id}@{locked.version}' is registered with a manifest that"
                " is not the one the BuildPlan locked",
                details={
                    "reason": "locked_manifest_mismatch",
                    "plugin_id": locked.plugin_id,
                    "plugin_version": locked.version,
                    "locked_manifest_sha256": locked.manifest_sha256,
                    "registered_manifest_sha256": supplied,
                },
            )
        manifests[(locked.plugin_id, locked.version)] = manifest
    return manifests


def _locked_manifest(locked: LockedPlugin, store: ArtifactStore) -> PluginManifest:
    manifest = store.get_plugin(locked.plugin_id, locked.version)
    supplied = sha256_canonical(manifest)
    if supplied != locked.manifest_sha256:
        raise ArtifactIntegrityError(
            f"plugin '{locked.plugin_id}@{locked.version}' is registered with a manifest that"
            " is not the one the BuildPlan locked",
            details={
                "reason": "locked_manifest_mismatch",
                "plugin_id": locked.plugin_id,
                "plugin_version": locked.version,
                "locked_manifest_sha256": locked.manifest_sha256,
                "registered_manifest_sha256": supplied,
            },
        )
    return manifest


class ActionLogReplayHook(ControlStepHook):
    """The ``ControlStepHook`` of ``ACTION_LOG_REPLAY``: it re-issues logged decisions.

    The hook pauses the engine at exactly the instants the live bridge did (it shares
    :class:`~wsim.runtime.control_bridge.ControlCalendar` with it), and at each instant applies the
    entries logged there in stage order: their blackboard writes go onto a fresh
    :class:`~wsim.runtime.control_bridge.ScopedControlBlackboard` — ownership-checked against the
    plan — and their actions become the same ``Δt``-delayed ``ScheduledKnobCommit`` objects the
    live bridge emitted, down to the order. No plugin is consulted.

    ``manifests`` are the plan-time plugin manifests (see :func:`locked_manifests`); only plugins
    that logged a knob write need one, for its ``decision_delay_s``.
    """

    def __init__(
        self,
        entries: Sequence[ControlReplayEntry],
        plan: BuildPlan,
        *,
        manifests: Mapping[tuple[str, str], PluginManifest],
    ) -> None:
        self._plan = plan
        self._entries = tuple(entries)
        self._instants: list[float] = []
        self.blackboard = ScopedControlBlackboard.for_plan(plan)
        self._calendar = ControlCalendar.for_plan(plan)
        slots = {slot.stage_name: index for index, slot in enumerate(plan.control_dag)}
        bindings = plan.expanded_scenario.plugin_bindings
        self._stage_of: dict[str, tuple[int, str]] = {}
        for slot in plan.control_dag:
            for instance_id in slot.instance_ids:
                self._stage_of[instance_id] = (slots[slot.stage_name], slot.stage_name)
        inconsistency = _inconsistency(self._entries, plan, self._stage_of)
        if inconsistency is not None:
            raise inconsistency
        self._delays = _decision_delays(self._entries, plan, manifests, bindings)
        order = sorted(
            enumerate(self._entries),
            key=lambda item: (
                item[1].sim_time_s,
                self._stage_of[item[1].instance_id][0],
                item[0],
            ),
        )
        self._ordered: list[tuple[float, list[ControlReplayEntry]]] = []
        for _, entry in order:
            if self._ordered and self._ordered[-1][0] == entry.sim_time_s:
                self._ordered[-1][1].append(entry)
            else:
                self._ordered.append((entry.sim_time_s, [entry]))

    # -- observability ------------------------------------------------------------

    @property
    def decision_times(self) -> tuple[float, ...]:
        """Every virtual instant at which the hook had the runner pause the engine."""
        return tuple(self._instants)

    @property
    def replays_fallbacks(self) -> bool:
        """A fallback entry is re-issued exactly as logged: a replay reproduces, never repairs."""
        return any(entry.fallback_triggered for entry in self._entries)

    # -- ControlStepHook ------------------------------------------------------------

    def next_decision_time(self, after_s: float, duration_s: float) -> float | None:
        return self._calendar.next_instant(after_s, started=bool(self._instants))

    def execute_decision_point(
        self, sim_time_s: float, engine: SimulationEngineAdapter
    ) -> list[ScheduledKnobCommit]:
        knobs = {knob.knob_id: knob for knob in engine.capability_manifest().knobs}
        due = self._calendar.due(sim_time_s)
        commits: list[ScheduledKnobCommit] = []
        for entry in self._entries_at(sim_time_s):
            if entry.instance_id not in due:
                raise ArtifactIntegrityError(
                    f"the control replay log has '{entry.instance_id}' deciding at sim_time_s="
                    f"{sim_time_s}, which is not a decision instant of that instance under the"
                    " BuildPlan's triggers",
                    details={
                        "reason": "log_disagrees_with_plan",
                        "instance_id": entry.instance_id,
                        "sim_time_s": sim_time_s,
                    },
                )
            self._calendar.mark_fired(entry.instance_id, sim_time_s)
            self.blackboard.commit(entry.instance_id, entry.blackboard_writes)
            commits.extend(self._commits_of(entry, knobs))
        self._instants.append(sim_time_s)
        return commits

    def replay_entries(self) -> list[ControlReplayEntry]:
        """The log this hook is re-issuing, unchanged: the reproduction archives the same log."""
        return list(self._entries)

    def close(self) -> None:
        return None

    # -- internals ------------------------------------------------------------------

    def _entries_at(self, sim_time_s: float) -> list[ControlReplayEntry]:
        for instant, entries in self._ordered:
            if instant == sim_time_s:
                return entries
        return []

    def _commits_of(
        self, entry: ControlReplayEntry, knobs: Mapping[str, ControlKnobSpec]
    ) -> list[ScheduledKnobCommit]:
        apply_at = commit_apply_time(entry.sim_time_s, self._delays.get(entry.instance_id, 0.0))
        commits: list[ScheduledKnobCommit] = []
        for action in entry.actions:
            for knob_id in sorted(action.knob_writes):
                owner = self._plan.scoped_knob_owners.get(knob_owner_key(action.target_id, knob_id))
                if owner != entry.instance_id:
                    raise ArtifactIntegrityError(
                        f"the control replay log has '{entry.instance_id}' writing Control Knob"
                        f" '{knob_id}' on '{action.target_id}', which the BuildPlan does not let it"
                        " write",
                        details={
                            "reason": "log_disagrees_with_plan",
                            "instance_id": entry.instance_id,
                            "knob_id": knob_id,
                            "target_id": action.target_id,
                            "owner": owner,
                        },
                    )
                spec = knobs.get(knob_id)
                if spec is None:
                    raise CapabilityMismatchError(
                        f"the control replay log writes Control Knob '{knob_id}', which this"
                        " engine's capability manifest does not declare",
                        details={"knob_id": knob_id, "known_knobs": sorted(knobs)},
                    )
                commits.append(
                    ScheduledKnobCommit(
                        apply_at_s=apply_at,
                        target_id=action.target_id,
                        knob_id=knob_id,
                        value=action.knob_writes[knob_id],
                        apply_boundary=spec.apply_boundary,
                        dirty_graphs=spec.dirty_graphs,
                        source_instance_id=entry.instance_id,
                    )
                )
        return commits


def _decision_delays(
    entries: Sequence[ControlReplayEntry],
    plan: BuildPlan,
    manifests: Mapping[tuple[str, str], PluginManifest],
    bindings: Mapping[str, PluginBinding],
) -> dict[str, float]:
    """``instance_id -> Δt`` for every instance that logged a knob write.

    The delay is read from the manifest the plan locked, and that manifest is checked against the
    plan's lock: a replaced manifest must not change when a replayed decision takes effect.
    """
    locked = {(item.plugin_id, item.version): item for item in plan.resolved_plugins}
    delays: dict[str, float] = {}
    for entry in entries:
        if entry.instance_id in delays or not any(action.knob_writes for action in entry.actions):
            continue
        binding = bindings[entry.instance_id]
        key = (binding.plugin_id, binding.plugin_version)
        manifest = manifests.get(key)
        if manifest is None:
            raise ResourceNotFoundError(
                f"control replay log entry '{entry.instance_id}' writes Control Knobs, so the"
                f" replay needs the plan-time manifest of plugin '{key[0]}@{key[1]}' for its"
                " decision_delay_s; none was supplied (see locked_manifests)",
                details={
                    "reason": "missing_locked_manifest",
                    "instance_id": entry.instance_id,
                    "plugin_id": key[0],
                    "plugin_version": key[1],
                },
            )
        expected = locked.get(key)
        if expected is not None and sha256_canonical(manifest) != expected.manifest_sha256:
            raise ArtifactIntegrityError(
                f"the manifest supplied for plugin '{key[0]}@{key[1]}' is not the one the BuildPlan"
                " locked",
                details={
                    "reason": "locked_manifest_mismatch",
                    "plugin_id": key[0],
                    "plugin_version": key[1],
                    "locked_manifest_sha256": expected.manifest_sha256,
                    "supplied_manifest_sha256": sha256_canonical(manifest),
                },
            )
        delays[entry.instance_id] = manifest.decision_delay_s
    return delays


def _inconsistency(
    entries: Sequence[ControlReplayEntry], plan: BuildPlan, stage_of: Mapping[str, tuple[int, str]]
) -> ArtifactIntegrityError | None:
    """Why the log cannot be replayed under ``plan``, or ``None`` when it can."""
    duration_s = plan.expanded_scenario.duration_s
    for entry in entries:
        stage = stage_of.get(entry.instance_id)
        if stage is None:
            return ArtifactIntegrityError(
                f"the control replay log names control instance '{entry.instance_id}', which the"
                " BuildPlan's control DAG does not schedule",
                details={
                    "reason": "log_disagrees_with_plan",
                    "instance_id": entry.instance_id,
                    "build_plan_digest": plan.build_plan_digest,
                },
            )
        if entry.stage_name != stage[1]:
            return ArtifactIntegrityError(
                f"the control replay log has '{entry.instance_id}' deciding in stage"
                f" '{entry.stage_name}', but the BuildPlan schedules it in '{stage[1]}'",
                details={
                    "reason": "log_disagrees_with_plan",
                    "instance_id": entry.instance_id,
                    "log_stage": entry.stage_name,
                    "plan_stage": stage[1],
                },
            )
        if entry.sim_time_s < 0.0 or entry.sim_time_s >= duration_s:
            return ArtifactIntegrityError(
                f"the control replay log has '{entry.instance_id}' deciding at sim_time_s="
                f"{entry.sim_time_s}, outside the simulated interval [0, {duration_s})",
                details={
                    "reason": "log_disagrees_with_plan",
                    "instance_id": entry.instance_id,
                    "sim_time_s": entry.sim_time_s,
                },
            )
    return None


def reproduce_run(
    parent_run_id: str,
    engine_adapter: SimulationEngineAdapter,
    store: ArtifactStore,
    *,
    replay_mode: ReplayMode = ReplayMode.ACTION_LOG_REPLAY,
    control_hook_factory: Callable[[BuildPlan], ControlStepHook | None] | None = None,
) -> RunManifest:
    """Reproduce run ``parent_run_id`` and archive the reproduction; returns its ``RunManifest``.

    ``ACTION_LOG_REPLAY`` (the default) verifies the parent's control replay log against the
    checksum in its ``RunManifest`` — a tampered or corrupted log raises
    :class:`ArtifactIntegrityError` before the engine starts — and re-issues the logged decisions
    through :class:`ActionLogReplayHook`. No plugin runs, so ``control_hook_factory`` is not
    consulted.

    ``LIVE_REEXEC`` runs the parent's ``BuildPlan`` again with ``control_hook_factory(plan)``,
    which builds the live control hook. A parent that was controlled needs one: without it the
    engine would run uncontrolled and silently drop every decision, so that is refused.

    The reproduction is archived under its own ``run_id`` with ``parent_run_id`` set.
    """
    parent = store.get_run_manifest(parent_run_id)
    if parent.runner_state is not RunnerState.SUCCEEDED:
        raise SemanticValidationError(
            f"run '{parent_run_id}' ended in {parent.runner_state.value} and has no complete"
            " results to reproduce; only a succeeded run can be reproduced",
            details={"reason": "parent_not_succeeded", "run_id": parent_run_id},
        )
    plan = store.get_build_plan(parent.build_plan_digest)
    if replay_mode is ReplayMode.ACTION_LOG_REPLAY:
        hook: ControlStepHook | None = None
        if parent.control_replay_log_uri is not None:
            hook = ActionLogReplayHook(
                _verified_control_log(parent, store),
                plan,
                manifests=_registered_manifests(plan, store),
            )
    elif replay_mode is ReplayMode.LIVE_REEXEC:
        if control_hook_factory is None and parent.control_replay_log_uri is not None:
            raise SemanticValidationError(
                f"run '{parent_run_id}' was controlled: a live re-execution needs a"
                " control_hook_factory that rebuilds its control hook, or its decisions would be"
                " dropped",
                details={"reason": "missing_control_hook_factory", "run_id": parent_run_id},
            )
        hook = control_hook_factory(plan) if control_hook_factory is not None else None
    else:
        raise SemanticValidationError(
            f"unknown replay mode {replay_mode!r}",
            details={"reason": "unknown_replay_mode", "replay_mode": str(replay_mode)},
        )
    return run_simulation(
        plan,
        engine_adapter,
        store,
        replay_mode=replay_mode,
        parent_run_id=parent_run_id,
        control_hook=hook,
    )


def _verified_control_log(
    parent: RunManifest, store: ArtifactStore
) -> tuple[ControlReplayEntry, ...]:
    """The parent's control replay log, read only after its bytes matched the recorded checksum."""
    uri = parent.control_replay_log_uri
    assert uri is not None
    digest = parent.artifact_checksums.get(CONTROL_LOG_CATEGORY)
    if digest is None:
        raise ArtifactIntegrityError(
            f"run '{parent.run_id}' names a control replay log but records no checksum for it",
            details={"reason": "missing_control_log_checksum", "uri": uri},
        )
    path = store.verify_file_sha256(uri, digest)
    return read_control_replay_parquet(path)
