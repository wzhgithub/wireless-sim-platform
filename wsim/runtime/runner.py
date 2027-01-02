"""``SimulationRunner`` — Seam S2: one ``BuildPlan`` executed by one engine and archived.

The runner owns the run lifecycle (design §4.5)::

    CREATED → VALIDATING → BUILDING_SCENARIO → READY → RUNNING → FINALIZING → SUCCEEDED

with one explicit terminal state per way a run can stop early: ``VALIDATION_FAILED``,
``BUILD_FAILED``, ``RUN_FAILED``, ``TIMEOUT``, ``CANCELLED`` and ``ARTIFACT_FAILED``. Every
transition is checked against that graph, so the state a runner ends in says exactly where it
stopped. ``SimulationRunner`` executes one run per instance; :func:`run_simulation` creates a
fresh runner per call, so no state ever leaks between runs.

What each stage does
--------------------
VALIDATING
    The plan is the one the store holds under its digest; the engine's capability manifest
    satisfies the plan's capability API, every model slot and every ``Materialized IR`` kind;
    each IR file verifies against its ``sha256``; the experiment and parent run exist.
RUNNING
    Virtual time advances under a ``ControlStepHook``: before each decision point the engine
    settles that instant, the hook observes it through ``snapshot_views``, and the
    ``ScheduledKnobCommit`` objects it returns are handed to ``engine.apply_knob_commit``.
FINALIZING
    The packet trace (and the engine event trace, when the adapter exposes one) and the control
    replay log are written as canonical Parquet, stored, read back and compared with what the
    engine produced; only then is the immutable ``RunManifest`` saved. A run over a
    ``Constellation`` archives beside them its delivery curve — what became of its traffic,
    second by second, computed from the two traces (:mod:`wsim.runtime.delivery_curve`) — and a
    run on the ground does not.

Determinism: nothing recorded in a ``RunManifest`` depends on wall-clock time. The ``run_id`` is
derived from the run's inputs, so repeating a run with the same plan, seed, engine and replay
context addresses the same run record. ``timeout_s`` and :meth:`SimulationRunner.cancel` only
decide whether a run completes, never what it computes.

What a run says of the machine and of the tool that made it (ADR-0016): the manifest names the
GPU and the CUDA version of the host, learned through PyTorch as the inference pool learns them
(:mod:`wsim.gpu_pool.device`) and left empty where the host has none, and who computed the channel
traces the run used (:mod:`wsim.runtime.origin`). Both are read from the host and from the traces
at the run's end, whichever way it ends; neither enters the ``run_id``.
"""

from __future__ import annotations

import math
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from packaging.version import InvalidVersion, Version

import wsim
from wsim.compiler import EngineCapability
from wsim.contracts import (
    ArtifactIntegrityError,
    BuildPlan,
    CapabilityMismatchError,
    ControlReplayEntry,
    EngineBackendKind,
    MaterializedIrKind,
    ModelSpecRef,
    PacketEventRecord,
    PluginKind,
    ReplayMode,
    RunManifest,
    RunnerState,
    SemanticValidationError,
    SimulationRunOutput,
    WsimError,
    sha256_canonical,
)
from wsim.contracts.errors import ControlTimeoutError, EngineExecutionError
from wsim.contracts.models import PolicyModelRecord, ScenarioSpec
from wsim.contracts.protocols import (
    ArtifactStore,
    ControlStepHook,
    RunSimulator,
    SimulationEngineAdapter,
)
from wsim.gpu_pool import ComputeDevice, detect_compute_device
from wsim.runtime.delivery_curve import (
    DELIVERY_CURVE_CATEGORY,
    delivery_curve,
    delivery_curve_uri,
    read_delivery_curve_parquet,
    write_delivery_curve_parquet,
)
from wsim.runtime.origin import ChannelOrigin, channel_origin
from wsim.runtime.trace import (
    CONTROL_LOG_CATEGORY,
    EVENT_TRACE_CATEGORY,
    PACKET_TRACE_CATEGORY,
    TRACE_SUFFIX,
    TraceEvent,
    TraceEventSource,
    packet_trace_uri,
    read_event_trace_parquet,
    read_packet_trace_parquet,
    trace_uri,
    write_control_replay_parquet,
    write_event_trace_parquet,
    write_packet_trace_parquet,
)

#: Virtual time between two points at which the runner checks its wall-clock budget and whether
#: it was cancelled. Splitting ``step_until`` at intermediate instants never changes results.
CHECKPOINT_INTERVAL_S = 0.5

#: ``IR_VOLATILE_FIELDS`` of the compiler: storage facts that never change a plan's identity.
_IR_VOLATILE_FIELDS = ("uri", "cache_hit")

_TRANSITIONS: dict[RunnerState, frozenset[RunnerState]] = {
    RunnerState.CREATED: frozenset({RunnerState.VALIDATING}),
    RunnerState.VALIDATING: frozenset(
        {RunnerState.VALIDATION_FAILED, RunnerState.BUILDING_SCENARIO}
    ),
    RunnerState.BUILDING_SCENARIO: frozenset({RunnerState.BUILD_FAILED, RunnerState.READY}),
    RunnerState.READY: frozenset({RunnerState.RUNNING, RunnerState.CANCELLED}),
    RunnerState.RUNNING: frozenset(
        {
            RunnerState.FINALIZING,
            RunnerState.TIMEOUT,
            RunnerState.CANCELLED,
            RunnerState.RUN_FAILED,
        }
    ),
    RunnerState.FINALIZING: frozenset(
        {RunnerState.SUCCEEDED, RunnerState.ARTIFACT_FAILED, RunnerState.RUN_FAILED}
    ),
}
_TERMINAL_STATES = frozenset(
    {
        RunnerState.VALIDATION_FAILED,
        RunnerState.BUILD_FAILED,
        RunnerState.TIMEOUT,
        RunnerState.CANCELLED,
        RunnerState.RUN_FAILED,
        RunnerState.ARTIFACT_FAILED,
        RunnerState.SUCCEEDED,
    }
)


class RunnerLifecycle:
    """The runner state machine: every move is checked against the transition graph."""

    def __init__(self) -> None:
        self.state = RunnerState.CREATED
        self.history: list[RunnerState] = [RunnerState.CREATED]

    def move(self, next_state: RunnerState) -> None:
        allowed = _TRANSITIONS.get(self.state, frozenset())
        if next_state not in allowed:
            raise WsimError(
                f"runner cannot move from {self.state.value} to {next_state.value}",
                details={"from": self.state.value, "to": next_state.value},
            )
        self.state = next_state
        self.history.append(next_state)


class _TimedOut(Exception):
    """The run exceeded its wall-clock budget."""


class _Cancelled(Exception):
    """The run was cancelled through :meth:`SimulationRunner.cancel`."""


class RunStages(Protocol):
    """What the runner reports of one run while it drives it, to whoever asks to hear.

    Nothing in the runner depends on the observer: a run recorded by nobody runs exactly as one
    that is, and computes nothing for it. The moments are reported in this order::

        engine_started    before the engine is given the plan
        engine_finished   once the engine has handed over what it made
        analysis_started  when the run's traces begin to be written
        analysis_finished once each trace has been read back and found to be what was written
        archive_started   when the control log and the manifest begin to be written
        archive_finished  once the manifest is in the store
        failed            when the run stops before that, with what stopped it
    """

    def engine_started(self) -> None: ...

    def engine_finished(self) -> None: ...

    def analysis_started(self) -> None: ...

    def analysis_finished(
        self, output: SimulationRunOutput, events: Sequence[TraceEvent] | None
    ) -> None: ...

    def archive_started(self) -> None: ...

    def archive_finished(self, manifest: RunManifest) -> None: ...

    def failed(self, error: BaseException) -> None: ...


class SimulationRunner(RunSimulator):
    """Executes exactly one simulation run and archives it; see the module docstring."""

    def __init__(
        self,
        *,
        timeout_s: float | None = None,
        persist_failed_runs: bool = True,
        stages: RunStages | None = None,
        should_cancel: Callable[[], bool] | None = None,
        compute_device: ComputeDevice | None = None,
    ) -> None:
        """
        ``stages`` is told when the engine's phase, the traces' check and the archiving of the
        run begin and end (see :class:`RunStages`); a run reported to nobody behaves the same.
        ``should_cancel`` is asked at the same instants as the run's wall-clock budget, and a
        ``True`` ends the run as :meth:`cancel` would: as one cancelled, which computes nothing
        further.

        ``compute_device`` is the accelerator of the host the manifest names; when none is given
        the host is asked as the inference pool asks it, and a host without a GPU is recorded as
        one, never refused.
        """
        if timeout_s is not None and timeout_s <= 0.0:
            raise ValueError("timeout_s must be positive")
        self._timeout_s = timeout_s
        self._persist_failed_runs = persist_failed_runs
        self._stages = stages
        self._should_cancel = should_cancel
        self._compute_device = (
            compute_device if compute_device is not None else detect_compute_device()
        )
        self._lifecycle = RunnerLifecycle()
        self._cancel_requested = False
        self._started_monotonic = 0.0
        self._decisions = 0
        # The run's verified channel traces, kept from validation for the manifest: a run that
        # stops before validation ends has no run id, and so no manifest to say anything.
        self._ir_paths: dict[str, Path] = {}
        self.run_id: str | None = None
        self.manifest: RunManifest | None = None
        self.error: BaseException | None = None
        self._raised: BaseException | None = None

    # -- observability -----------------------------------------------------------

    @property
    def state(self) -> RunnerState:
        return self._lifecycle.state

    @property
    def history(self) -> tuple[RunnerState, ...]:
        """Every state the runner has been in, in order."""
        return tuple(self._lifecycle.history)

    def cancel(self) -> None:
        """Ask the run to stop at its next checkpoint; it then ends in ``CANCELLED``."""
        self._cancel_requested = True

    # -- the run -------------------------------------------------------------------

    def __call__(
        self,
        build_plan: BuildPlan,
        engine_adapter: SimulationEngineAdapter,
        store: ArtifactStore,
        *,
        replay_mode: ReplayMode = ReplayMode.LIVE_REEXEC,
        parent_run_id: str | None = None,
        experiment_id: str | None = None,
        control_hook: ControlStepHook | None = None,
        identity: Mapping[str, Any] | None = None,
        venue_ref: str | None = None,
        window_ms: int | None = None,
        policy_models: Callable[[], Mapping[str, Any]] | None = None,
    ) -> RunManifest:
        """Execute one run and archive it; see the module docstring.

        ``identity`` tells one attempt at a run from another that shares everything else: two
        edits that each continue the same run from one of its checkpoints have the same plan,
        seed and parent, and would otherwise address the same record. It is mixed into the
        ``run_id`` only when given, so that a run made without it keeps the id it always had.
        ``venue_ref`` and ``window_ms`` are written on the manifest of the run, whichever way it
        ends.

        ``policy_models`` says, once the run is over, what device each ``Control Policy Plugin``
        that computes with a model was handed (``TickBatchedControlBridge.policy_models``); it is
        written on the manifest of a run that succeeded. The hook is asked for it when this is not
        given: a hook that wraps the bridge and does not say itself needs it passed here.
        """
        if self._lifecycle.state is not RunnerState.CREATED:
            raise WsimError(
                "a SimulationRunner executes exactly one run; create a new runner for the next",
                details={"state": self.state.value},
            )
        self._identity = dict(identity) if identity else None
        self._venue_ref = venue_ref
        self._window_ms = window_ms
        self._policy_models = policy_models
        self._control_hook = control_hook
        self._started_monotonic = time.monotonic()
        archiving = False
        succeeded = False
        close_failures: list[BaseException] = []
        try:
            self._lifecycle.move(RunnerState.VALIDATING)
            ir_paths = validate_for_run(
                build_plan,
                engine_adapter,
                store,
                experiment_id=experiment_id,
                parent_run_id=parent_run_id,
            )
            # Kept for the manifest: who computed the run's channel traces is read from these
            # files, whichever way the run ends.
            self._ir_paths = ir_paths
            self.run_id = derive_run_id(
                build_plan,
                engine_adapter,
                replay_mode=replay_mode,
                parent_run_id=parent_run_id,
                experiment_id=experiment_id,
                identity=self._identity,
            )
            self._lifecycle.move(RunnerState.BUILDING_SCENARIO)
            if self._stages is not None:
                self._stages.engine_started()
            setter = getattr(engine_adapter, "set_asset_paths", None)
            if callable(setter) and build_plan.resolved_assets:
                import contextlib

                from wsim.contracts.enums import DataAssetKind
                from wsim.contracts.errors import ResourceNotFoundError

                asset_paths: dict[tuple[str, str], Path] = {}
                for asset in build_plan.resolved_assets:
                    if asset.kind in (
                        DataAssetKind.TRAJECTORY_ATTITUDE,
                        DataAssetKind.EPHEMERIS,
                    ):
                        with contextlib.suppress(ResourceNotFoundError):
                            asset_paths[(asset.asset_id, asset.version)] = store.verify_file_sha256(
                                asset.uri, asset.sha256
                            )
                if asset_paths:
                    setter(asset_paths)
            engine_adapter.prepare(build_plan, ir_paths, build_plan.expanded_scenario.base_seed)
            self._lifecycle.move(RunnerState.READY)
            self._lifecycle.move(RunnerState.RUNNING)
            self._decisions = advance(
                engine_adapter,
                build_plan.expanded_scenario.duration_s,
                control_hook,
                should_stop=self._check_budget,
            )
            self._lifecycle.move(RunnerState.FINALIZING)
            output = engine_adapter.collect_results()
            if self._stages is not None:
                self._stages.engine_finished()
            replay_entries = (
                list(control_hook.replay_entries())
                if control_hook is not None
                else list(output.control_replay_entries)
            )
            archiving = True
            manifest = self._archive(
                build_plan,
                engine_adapter,
                store,
                output,
                replay_entries,
                replay_mode=replay_mode,
                parent_run_id=parent_run_id,
                experiment_id=experiment_id,
            )
            self._lifecycle.move(RunnerState.SUCCEEDED)
            self.manifest = manifest
            succeeded = True
            return manifest
        except _TimedOut as error:
            self._fail(
                RunnerState.TIMEOUT,
                error,
                build_plan,
                engine_adapter,
                store,
                replay_mode,
                parent_run_id,
                experiment_id,
            )
            self._raised = EngineExecutionError(
                f"simulation exceeded its wall-clock budget of {self._timeout_s:g} s",
                details={"timeout_s": self._timeout_s},
            )
            raise self._raised from error
        except _Cancelled as error:
            self._fail(
                RunnerState.CANCELLED,
                error,
                build_plan,
                engine_adapter,
                store,
                replay_mode,
                parent_run_id,
                experiment_id,
            )
            self._raised = WsimError(
                "simulation run was cancelled",
                details={"run_id": self.run_id, "reason": "cancelled"},
            )
            raise self._raised from error
        except KeyboardInterrupt as error:
            self._fail(
                RunnerState.CANCELLED,
                error,
                build_plan,
                engine_adapter,
                store,
                replay_mode,
                parent_run_id,
                experiment_id,
            )
            self._raised = error
            raise
        except Exception as error:
            self._fail(
                _failure_state(self._lifecycle.state, archiving=archiving),
                error,
                build_plan,
                engine_adapter,
                store,
                replay_mode,
                parent_run_id,
                experiment_id,
            )
            self._raised = self._as_domain_error(error)
            if self._stages is not None:
                self._stages.failed(self._raised)
            raise self._raised from error
        finally:
            close_failures.extend(_close(engine_adapter))
            if control_hook is not None:
                close_failures.extend(_close(control_hook))
            if close_failures:
                _report_close_failures(close_failures, succeeded, self._raised)

    # -- stages ----------------------------------------------------------------------

    def _check_budget(self) -> None:
        if self._cancel_requested or (self._should_cancel is not None and self._should_cancel()):
            raise _Cancelled()
        if (
            self._timeout_s is not None
            and time.monotonic() - self._started_monotonic > self._timeout_s
        ):
            raise _TimedOut()

    def _fail(
        self,
        state: RunnerState,
        error: BaseException,
        build_plan: BuildPlan,
        engine_adapter: SimulationEngineAdapter,
        store: ArtifactStore,
        replay_mode: ReplayMode,
        parent_run_id: str | None,
        experiment_id: str | None,
    ) -> None:
        self.error = error
        self._lifecycle.move(state)
        if not self._persist_failed_runs or self.run_id is None:
            return
        try:
            origin = self._channel_origin(build_plan)
        except Exception as read_error:  # the run's own failure matters more than its record
            # The traces were verified when the run started; one that cannot be read now leaves
            # the record without what it would have said of the channel, and the note says so.
            error.add_note(
                f"the channel traces could not be read for the failed-run manifest: {read_error}"
            )
            origin = ChannelOrigin(tracers=(), fallback_reasons=())
        manifest = self._skeleton(
            build_plan, engine_adapter, replay_mode, parent_run_id, experiment_id, origin=origin
        ).model_copy(
            update={
                "run_id": self.run_id,
                "runner_state": state,
                "termination_reason": _termination_reason(state, error),
            }
        )
        try:
            store.save_run_manifest(manifest)
        except Exception as persistence_error:  # the run's own failure matters more
            error.add_note(f"the failed-run manifest could not be persisted: {persistence_error}")

    def _channel_origin(self, build_plan: BuildPlan) -> ChannelOrigin:
        """Who computed the channel traces ``build_plan`` holds, read from the trace files
        themselves; a run that holds no trace is an estimate."""
        traces = [
            self._ir_paths[artifact.ir_id]
            for artifact in build_plan.materialized_irs
            if artifact.kind is MaterializedIrKind.CHANNEL_TRACE_TENSOR
            and artifact.ir_id in self._ir_paths
        ]
        return channel_origin(traces)

    def _skeleton(
        self,
        build_plan: BuildPlan,
        engine_adapter: SimulationEngineAdapter,
        replay_mode: ReplayMode,
        parent_run_id: str | None,
        experiment_id: str | None,
        *,
        origin: ChannelOrigin,
    ) -> RunManifest:
        """The run's manifest before its outcome is written on it.

        It says what the run is, and — so that every number of it can show its ``Data Origin``
        (ADR-0016) — where it ran and who computed the channel traces it used: the GPU read from
        the host, the tracers given as ``origin``, read from the traces themselves.
        """
        return _manifest_skeleton(
            build_plan,
            engine_adapter,
            replay_mode,
            parent_run_id,
            experiment_id,
            venue_ref=self._venue_ref,
            window_ms=self._window_ms,
            gpu_model=self._compute_device.gpu_model,
            cuda_version=self._compute_device.cuda_version,
            origin=origin,
        )

    def _as_domain_error(self, error: BaseException) -> BaseException:
        """Wrap a foreign exception so every failure surfaces as a typed ``WsimError``."""
        if isinstance(error, WsimError):
            return error
        if self._lifecycle.state is RunnerState.VALIDATION_FAILED:
            return SemanticValidationError(
                f"run validation failed: {error}",
                details={"exception": type(error).__name__, "message": str(error)},
            )
        return EngineExecutionError(
            f"simulation engine failed: {error}",
            details={"exception": type(error).__name__, "message": str(error)},
        )

    def _archive(
        self,
        build_plan: BuildPlan,
        engine_adapter: SimulationEngineAdapter,
        store: ArtifactStore,
        output: SimulationRunOutput,
        replay_entries: Sequence[ControlReplayEntry],
        *,
        replay_mode: ReplayMode,
        parent_run_id: str | None,
        experiment_id: str | None,
    ) -> RunManifest:
        """Store the run's traces, verify them, and build the ``RunManifest``."""
        stages = self._stages
        if stages is not None:
            stages.analysis_started()
        metrics = output.metrics_summary.model_copy(
            update={
                "control_decisions_count": self._decisions,
                "control_fallback_count": sum(entry.fallback_triggered for entry in replay_entries),
            }
        )
        records = tuple(output.packet_records)
        checksums: dict[str, str] = {}
        packet_sha = _store_trace(
            store, PACKET_TRACE_CATEGORY, lambda path: write_packet_trace_parquet(records, path)
        )
        _verify_artifact(
            store,
            packet_trace_uri(packet_sha),
            packet_sha,
            lambda path: read_packet_trace_parquet(path) == records,
            PACKET_TRACE_CATEGORY,
        )
        checksums[PACKET_TRACE_CATEGORY] = packet_sha
        if isinstance(engine_adapter, TraceEventSource):
            events = tuple(engine_adapter.collect_trace_events())
            event_sha = _store_trace(
                store, EVENT_TRACE_CATEGORY, lambda path: write_event_trace_parquet(events, path)
            )
            _verify_artifact(
                store,
                trace_uri(EVENT_TRACE_CATEGORY, event_sha),
                event_sha,
                lambda path: read_event_trace_parquet(path) == events,
                EVENT_TRACE_CATEGORY,
            )
            checksums[EVENT_TRACE_CATEGORY] = event_sha
        else:
            events = None
        if build_plan.constellation is not None and events is not None:
            # A run over a Constellation reports also what became of its traffic, second by second
            # (ADR-0015, "Consequences"): a derived table, computed from the two traces above.
            checksums[DELIVERY_CURVE_CATEGORY] = _archive_delivery_curve(
                store, build_plan, records, events
            )
        if stages is not None:
            stages.analysis_finished(output, events)
        if stages is not None:
            stages.archive_started()
        replay_uri: str | None = None
        if replay_entries:
            replay_sha = _store_trace(
                store,
                CONTROL_LOG_CATEGORY,
                lambda path: write_control_replay_parquet(replay_entries, path),
            )
            replay_uri = trace_uri(CONTROL_LOG_CATEGORY, replay_sha)
            checksums[CONTROL_LOG_CATEGORY] = replay_sha
        manifest = self._skeleton(
            build_plan,
            engine_adapter,
            replay_mode,
            parent_run_id,
            experiment_id,
            origin=self._channel_origin(build_plan),
        ).model_copy(
            update={
                "run_id": self.run_id,
                "runner_state": RunnerState.SUCCEEDED,
                "termination_reason": output.termination_reason,
                "metrics_summary": metrics,
                # The measures of each terminal linked to a satellite travel with the rest of the
                # run's result, so that a result read back from the store carries them.
                "terminal_service": output.terminal_service,
                "artifact_checksums": dict(sorted(checksums.items())),
                "control_replay_log_uri": replay_uri,
                # What the model policies of the run were handed, known only once they ran.
                "model_policies": policy_models_of(self._control_hook, self._policy_models),
            }
        )
        store.save_run_manifest(manifest)
        if stages is not None:
            stages.archive_finished(manifest)
        return manifest


# ---------------------------------------------------------------------------
# Seam S2 function
# ---------------------------------------------------------------------------


def run_simulation(
    build_plan: BuildPlan,
    engine_adapter: SimulationEngineAdapter,
    store: ArtifactStore,
    *,
    replay_mode: ReplayMode = ReplayMode.LIVE_REEXEC,
    parent_run_id: str | None = None,
    experiment_id: str | None = None,
    control_hook: ControlStepHook | None = None,
) -> RunManifest:
    """Execute ``build_plan`` on ``engine_adapter`` and archive the run in ``store``.

    Returns the saved ``RunManifest``. A run that stops early raises the typed error that
    stopped it (after the runner has reached its terminal state, persisted the failed run when
    the store holds its plan, and closed the engine and the hook).

    The manifest names the host's own accelerator, as the host reports it; a runner told
    otherwise is built directly (:class:`SimulationRunner`).
    """
    return SimulationRunner()(
        build_plan,
        engine_adapter,
        store,
        replay_mode=replay_mode,
        parent_run_id=parent_run_id,
        experiment_id=experiment_id,
        control_hook=control_hook,
    )


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def validate_for_run(
    build_plan: BuildPlan,
    engine_adapter: SimulationEngineAdapter,
    store: ArtifactStore,
    *,
    experiment_id: str | None,
    parent_run_id: str | None,
) -> dict[str, Path]:
    """Check everything that must hold before compute starts; return verified IR paths by ``ir_id``.

    Raises the store's own :class:`ResourceNotFoundError` when the build plan, the experiment or
    the parent run is not registered, :class:`ArtifactIntegrityError` when the stored plan
    differs from the one handed to the runner, and :class:`CapabilityMismatchError` when the
    engine cannot serve the plan.
    """
    stored = store.get_build_plan(build_plan.build_plan_digest)
    if _plan_identity(stored) != _plan_identity(build_plan):
        raise ArtifactIntegrityError(
            f"BuildPlan {build_plan.build_plan_digest} differs from the plan stored under that"
            " digest",
            details={
                "build_plan_digest": build_plan.build_plan_digest,
                "reason": "plan_content_mismatch",
            },
        )
    if experiment_id is not None:
        getter = getattr(store, "get_experiment", None)
        if callable(getter):  # the frozen ArtifactStore protocol has no experiment getter yet
            getter(experiment_id)
    if parent_run_id is not None:
        store.get_run_manifest(parent_run_id)

    manifest = engine_adapter.capability_manifest()
    try:
        engine_version = Version(manifest.engine_capability_api)
        plan_version = Version(build_plan.engine_capability_api)
    except InvalidVersion as error:
        raise CapabilityMismatchError(
            f"engine capability API version '{manifest.engine_capability_api}' or plan version"
            f" '{build_plan.engine_capability_api}' is not a valid SemVer version",
            details={
                "engine_capability_api": manifest.engine_capability_api,
                "plan_capability_api": build_plan.engine_capability_api,
            },
        ) from error
    if engine_version.major != plan_version.major or engine_version < plan_version:
        raise CapabilityMismatchError(
            f"BuildPlan was compiled against engine capability API"
            f" '{build_plan.engine_capability_api}', but this engine provides"
            f" '{manifest.engine_capability_api}'",
            details={
                "engine_capability_api": manifest.engine_capability_api,
                "plan_capability_api": build_plan.engine_capability_api,
            },
        )
    capability = EngineCapability(manifest)
    materialized = {
        (plugin.plugin_id, plugin.version)
        for plugin in build_plan.resolved_plugins
        if plugin.kind is PluginKind.MATERIALIZED_MODEL
    }
    for where, ref in _model_slots(build_plan.expanded_scenario):
        primitive = capability.primitive_for(ref)
        if primitive is not None:
            capability.validate_primitive_params(ref, primitive, where=where)
        elif (ref.type, ref.version) not in materialized:
            raise CapabilityMismatchError(
                f"{where} references model '{ref.type}@{ref.version}', which this engine neither"
                " implements nor received as a locked Materialized Plugin",
                details={"where": where, "model_type": ref.type, "model_version": ref.version},
            )
    for artifact in build_plan.materialized_irs:
        if artifact.kind not in manifest.supported_ir_versions:
            raise CapabilityMismatchError(
                f"Materialized IR '{artifact.ir_id}' has kind '{artifact.kind.value}', which this"
                " engine cannot read",
                details={"ir_id": artifact.ir_id, "kind": artifact.kind.value},
            )
    return resolve_ir_paths(build_plan, store)


def resolve_ir_paths(build_plan: BuildPlan, store: ArtifactStore) -> dict[str, Path]:
    """Local path of every ``Materialized IR`` of the plan, each verified against its ``sha256``."""
    ir_paths: dict[str, Path] = {}
    for artifact in build_plan.materialized_irs:
        if artifact.ir_id in ir_paths:
            raise SemanticValidationError(
                f"BuildPlan holds Materialized IR '{artifact.ir_id}' more than once",
                details={"ir_id": artifact.ir_id},
            )
        ir_paths[artifact.ir_id] = store.verify_file_sha256(artifact.uri, artifact.artifact_sha256)
    return ir_paths


def _plan_identity(plan: BuildPlan) -> str:
    payload = plan.model_dump(mode="json")
    payload["materialized_irs"] = [
        {field: value for field, value in ir.items() if field not in _IR_VOLATILE_FIELDS}
        for ir in payload["materialized_irs"]
    ]
    return sha256_canonical(payload)


def _model_slots(spec: ScenarioSpec) -> Iterator[tuple[str, ModelSpecRef]]:
    """``(where, ref)`` for every model slot of the expanded scenario, in canonical order."""
    yield "environment.propagation", spec.environment.propagation
    for profile_id, profile in spec.node_profiles.items():
        yield f"node_profiles['{profile_id}'].mobility", profile.mobility
        for interface in profile.interfaces:
            base = f"node_profiles['{profile_id}'].interfaces['{interface.interface_id}']"
            yield f"{base}.antenna", interface.antenna
            yield f"{base}.protocol_stack", interface.protocol_stack
            for index, extra in enumerate(interface.extra_protocol_stacks):
                yield f"{base}.extra_protocol_stacks[{index}]", extra
    for flow_id, flow in spec.traffic_flows.items():
        yield f"traffic_flows['{flow_id}'].model", flow.model
    for jammer_id, jammer in spec.jammers.items():
        yield f"jammers['{jammer_id}'].waveform", jammer.waveform
    for fault_id, fault in spec.faults.items():
        yield f"faults['{fault_id}'].rule", fault.rule


# ---------------------------------------------------------------------------
# The virtual-time main loop
# ---------------------------------------------------------------------------


def advance(
    engine_adapter: SimulationEngineAdapter,
    duration_s: float,
    control_hook: ControlStepHook | None,
    *,
    should_stop: Callable[[], None],
) -> int:
    """Advance the engine to ``duration_s`` under ``control_hook``; return the decisions taken.

    Without a hook the engine simply runs to the end of the scenario. With one, the runner asks
    for the next decision time, settles the engine there, lets the hook observe the engine and
    hand back ``ScheduledKnobCommit`` objects, and schedules each of them with
    ``engine_adapter.apply_knob_commit``.
    """
    engine_adapter.step_until(0.0)  # settle everything due at the start of the scenario
    cursor = 0.0
    decisions = 0
    while control_hook is not None:
        decision = control_hook.next_decision_time(cursor, duration_s)
        if decision is None or decision > duration_s:
            break
        _require_advancing(decision, cursor, decisions)
        _advance_to(engine_adapter, cursor, decision, should_stop)
        should_stop()
        for commit in control_hook.execute_decision_point(decision, engine_adapter):
            engine_adapter.apply_knob_commit(commit)
        cursor = decision
        decisions += 1
    _advance_to(engine_adapter, cursor, duration_s, should_stop)
    return decisions


def _require_advancing(decision: float, cursor: float, decisions: int) -> None:
    """A hook must move virtual time forward: one that does not would run forever."""
    valid = isinstance(decision, (int, float)) and not math.isnan(decision)
    if not valid or decision < cursor or (decision == cursor and decisions > 0):
        raise ControlTimeoutError(
            f"ControlStepHook returned decision time {decision!r}, which does not advance"
            f" virtual time beyond {cursor}",
            details={"decision_time_s": decision, "current_time_s": cursor},
        )


def _advance_to(
    engine_adapter: SimulationEngineAdapter,
    start_s: float,
    stop_s: float,
    should_stop: Callable[[], None],
) -> None:
    """Advance from ``start_s`` to ``stop_s``, checking the run's budget at each checkpoint."""
    cursor = start_s
    while cursor < stop_s:
        should_stop()
        cursor = min(cursor + CHECKPOINT_INTERVAL_S, stop_s)
        engine_adapter.step_until(cursor)


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


def derive_run_id(
    build_plan: BuildPlan,
    engine_adapter: SimulationEngineAdapter,
    *,
    replay_mode: ReplayMode,
    parent_run_id: str | None,
    experiment_id: str | None,
    identity: Mapping[str, Any] | None = None,
) -> str:
    """The ``run_id`` of a run: a digest of everything that identifies it as a submission.

    Repeating the same plan on the same engine with the same seed and replay context therefore
    addresses the same run record, while a reproduction (``parent_run_id``) or a submission under
    another experiment gets its own.

    ``identity`` is what else tells one attempt from another that shares all of that — two edits
    that each continue the same run from one of its checkpoints, say, by the checkpoint they
    resume from and the job that resumes it. It is part of the id only when given: a run made
    without it has the id it always had.
    """
    named: dict[str, Any] = {
        "build_plan_digest": build_plan.build_plan_digest,
        "engine_image_digest": engine_adapter.engine_image_digest(),
        "base_seed": build_plan.expanded_scenario.base_seed,
        "replay_mode": replay_mode.value,
        "parent_run_id": parent_run_id,
        "experiment_id": experiment_id,
    }
    if identity is not None:
        named["identity"] = dict(identity)
    digest = sha256_canonical(named)
    return f"run-{digest[:32]}"


def _manifest_skeleton(
    build_plan: BuildPlan,
    engine_adapter: SimulationEngineAdapter,
    replay_mode: ReplayMode,
    parent_run_id: str | None,
    experiment_id: str | None,
    *,
    venue_ref: str | None = None,
    window_ms: int | None = None,
    gpu_model: str | None = None,
    cuda_version: str | None = None,
    origin: ChannelOrigin | None = None,
) -> RunManifest:
    from wsim.engine_ref.capability import detect_cpu_arch

    manifest = engine_adapter.capability_manifest()
    scenario = build_plan.expanded_scenario
    channel = ChannelOrigin(tracers=(), fallback_reasons=()) if origin is None else origin
    # Which engine ran the run is the adapter's to say (ADR-0013): the containerized engine
    # declares itself, and an adapter that declares nothing is the reference engine. A job that
    # asked for one engine must never read as one the other ran.
    declared = getattr(engine_adapter, "engine_backend", EngineBackendKind.PYTHON_REF)
    engine_backend = (
        declared if isinstance(declared, EngineBackendKind) else EngineBackendKind(declared)
    )
    # The architecture is the one the engine's own manifest declares. A containerized engine runs
    # in the architecture of its image, which need not be this host's; an engine whose manifest
    # says none is taken to run in this host's.
    cpu_arch = getattr(manifest, "cpu_arch", None) or detect_cpu_arch()
    # A run made under a constellation names it (ADR-0015); a run on the ground writes no
    # ``constellation_ref`` at all, as a manifest recorded before satellites did.
    constellation = build_plan.constellation
    return RunManifest(
        run_id="run-pending",
        scenario_id=scenario.scenario_id,
        experiment_id=experiment_id,
        parent_run_id=parent_run_id,
        engine_image_digest=engine_adapter.engine_image_digest(),
        ns3_baseline_id=manifest.ns3_baseline_id,
        engine_capability_api=manifest.engine_capability_api,
        sdk_version=wsim.__version__,
        cpu_arch=cpu_arch,
        gpu_model=gpu_model,
        cuda_version=cuda_version,
        replay_mode=replay_mode,
        scenario_canonical_digest=build_plan.scenario_canonical_digest,
        build_plan_digest=build_plan.build_plan_digest,
        locked_plugins=build_plan.resolved_plugins,
        asset_digests={asset.asset_id: asset.sha256 for asset in build_plan.resolved_assets},
        materialized_ir_digests={
            artifact.ir_id: artifact.artifact_sha256 for artifact in build_plan.materialized_irs
        },
        base_seed=scenario.base_seed,
        pruning_threshold_snapshot=scenario.interference_pruning,
        confidence_level=build_plan.confidence_level,
        engine_backend=engine_backend,
        # Written here, at the run's first and only save: a manifest that has succeeded is kept
        # as it was recorded, so nothing is added to it afterwards.
        venue_ref=venue_ref,
        window_ms=window_ms if window_ms is not None else 100,
        tracers=channel.tracers,
        tracer_fallback_reasons=channel.fallback_reasons,
        constellation_ref=None if constellation is None else constellation.ref,
        # And names the payload its satellites carried: a Regenerative Payload is judged at the
        # satellite and again on each leg beyond it, so its results are read apart (ADR-0015).
        satellite_payload=None if constellation is None else constellation.payload,
    )


def policy_models_of(
    control_hook: ControlStepHook | None, given: Callable[[], Mapping[str, Any]] | None
) -> dict[str, PolicyModelRecord]:
    """The record of the model policies of a run, for its manifest (ADR-0016).

    ``given`` answers for the hook that ran the plan's control instances when it is wrapped in
    another hook that cannot say; otherwise the hook itself is asked, through ``policy_models``.
    A hook that says nothing — a plan without a model policy, a replay, or a hook of another kind —
    gives an empty mapping. Each record is validated as the manifest's, so that what is written
    is what the contract holds.
    """
    answer = given if given is not None else getattr(control_hook, "policy_models", None)
    if not callable(answer):
        return {}
    return {
        str(name): PolicyModelRecord.model_validate(record) for name, record in answer().items()
    }


def _termination_reason(state: RunnerState, error: BaseException) -> str:
    code = getattr(error, "error_code", None)
    return f"{state.value}:{code or type(error).__name__}: {error}"


def _failure_state(state: RunnerState, *, archiving: bool) -> RunnerState:
    if state is RunnerState.VALIDATING:
        return RunnerState.VALIDATION_FAILED
    if state is RunnerState.BUILDING_SCENARIO:
        return RunnerState.BUILD_FAILED
    if state is RunnerState.FINALIZING and archiving:
        return RunnerState.ARTIFACT_FAILED
    return RunnerState.RUN_FAILED


# ---------------------------------------------------------------------------
# Artifacts and teardown
# ---------------------------------------------------------------------------


def _archive_delivery_curve(
    store: ArtifactStore,
    build_plan: BuildPlan,
    records: Sequence[PacketEventRecord],
    events: Sequence[TraceEvent],
) -> str:
    """Compute the run's delivery curve from its records and events, archive it, and read it back
    to confirm it is the table that was written; return its ``sha256``."""
    scenario = build_plan.expanded_scenario
    curve = delivery_curve(
        records,
        events,
        packet_bytes={
            flow_id: flow.packet_size_bytes for flow_id, flow in scenario.traffic_flows.items()
        },
        duration_s=scenario.duration_s,
    )
    sha256 = _store_trace(
        store,
        DELIVERY_CURVE_CATEGORY,
        lambda path: write_delivery_curve_parquet(curve, path),
    )
    _verify_artifact(
        store,
        delivery_curve_uri(sha256),
        sha256,
        lambda path: read_delivery_curve_parquet(path) == curve,
        DELIVERY_CURVE_CATEGORY,
    )
    return sha256


def _store_trace(store: ArtifactStore, category: str, write: Callable[[Path], str]) -> str:
    """Write a trace with its canonical writer and archive the bytes in the store."""
    with tempfile.TemporaryDirectory(prefix="wsim-run-") as work:
        path = Path(work) / f"{category}{TRACE_SUFFIX}"
        digest = write(path)
        _, stored_digest = store.put_bytes(category, path.read_bytes(), TRACE_SUFFIX)
    if stored_digest != digest:
        raise ArtifactIntegrityError(
            f"the store returned sha256 {stored_digest} for the {category} trace whose file"
            f" hashes to {digest}",
            details={
                "category": category,
                "written_sha256": digest,
                "stored_sha256": stored_digest,
            },
        )
    return digest


def _verify_artifact(
    store: ArtifactStore,
    uri: str,
    sha256: str,
    read_back: Callable[[Path], bool],
    category: str,
) -> None:
    """Re-open a stored trace and confirm it is the trace that was written."""
    path = store.verify_file_sha256(uri, sha256)
    if not read_back(path):
        raise ArtifactIntegrityError(
            f"the stored {category} trace does not read back as the trace that was written",
            details={"uri": uri, "sha256": sha256, "reason": "trace_readback_mismatch"},
        )


def _close(resource: Any) -> list[BaseException]:
    """Call ``close()``; return the exception it raised instead of propagating it."""
    try:
        resource.close()
    except Exception as error:  # teardown must never mask the run's own outcome
        return [error]
    return []


def _report_close_failures(
    failures: list[BaseException], succeeded: bool, error: BaseException | None
) -> None:
    described = "; ".join(f"{type(item).__name__}: {item}" for item in failures)
    if succeeded:
        raise EngineExecutionError(
            f"the run succeeded but a resource failed to close: {described}",
            details={"reason": "close_failed"},
        )
    if error is not None:
        error.add_note(f"a resource failed to close during teardown: {described}")
