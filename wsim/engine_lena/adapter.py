"""``LenaContainerEngineAdapter``: the ``ns-3 + 5G-LENA`` engine behind the engine seam.

The adapter is the whole of the Python side of one run on the second engine. Everything above
the seam sees only the frozen ``wsim.contracts.SimulationEngineAdapter`` and
``CheckpointableEngineAdapter`` protocols::

    adapter = LenaContainerEngineAdapter(LenaBackendConfig.binary(Path("wsim-lena-runner")))
    manifest = adapter.capability_manifest()            # what this engine can do
    adapter.prepare(build_plan, ir_paths, seed=42)      # start the engine for this run
    adapter.step_until(0.5)                             # tick-batched control loop:
    views = adapter.snapshot_views(("node:a", "iface:a:rf0"))
    adapter.apply_knob_commit(commit)
    ...
    output = adapter.collect_results()
    adapter.close()

Design
------
* **One run per adapter.** The adapter owns one engine process and one run directory, and
  nothing it holds is shared with any other run (AGENTS.md rule 4). ``close`` ends both.
* **Three ways of reaching the engine, one adapter.** The engine is a process the gateway
  starts — a program on the host, or a container for the run — or a run that the engine service
  serves (ADR-0016). :class:`~wsim.engine_lena.backend.LenaBackendConfig` says which; the
  conversation is :class:`~wsim.engine_lena.process.LenaProcess` in the first two cases and
  :class:`~wsim.engine_lena.service.LenaServiceSession` in the third, and nothing above it
  changes. A run the service serves has a directory of its own under the work directory both
  mount, and a process, a state and a seed of its own on the service.
* **The engine is asked for its manifest before there is a run.** The runner needs the manifest
  to validate a plan, and a container can only be started once the run's inputs are staged. The
  manifest is therefore read in a short session of its own — ``hello``, ``capability``,
  ``shutdown`` — the first time it is needed, and kept for the adapter's life.
* **Nothing is trusted.** Every ``Materialized IR`` is verified against the plan before the
  engine can read it; the engine that starts for a run must publish the manifest this adapter
  published; its greeting must echo the run's seed; every view, trace and summary it reports is
  checked against the frozen models, and may hold no number that is not finite and no content the
  platform cannot hold; and a checkpoint is checked against its digest both when it is accepted
  and when the run starts from it, and is taken from a file of the run's output directory and
  from nowhere else.
* **An engine that fails takes its run with it.** When the engine is missing, crashes, breaks the
  protocol, exceeds a deadline or reports something the platform cannot read — whatever the
  exception that says so — the process is stopped, the run directory is removed, and the
  adapter will not start another run. The error is the platform's: ``EngineUnavailableError``
  (503) when the engine cannot be run on the host, ``EngineExecutionError`` (500) when it fails,
  and the platform error that matches the engine's own ``error_code`` when it refuses a command.
* **It never falls back.** This module does not import the Python engine. A job that asked for
  ``ns-3 + 5G-LENA`` and cannot get it fails (ADR-0013).

The adapter is not thread-safe: one thread drives a run. ``close`` may be called from a
``finally`` block on that thread, more than once, and in any state.
"""

from __future__ import annotations

import contextlib
import itertools
import math
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TypeVar

from packaging.version import InvalidVersion, Version
from pydantic import ValidationError

from wsim.contracts import (
    BuildPlan,
    CapabilityMismatchError,
    EngineBackendKind,
    EngineCapabilityManifest,
    EngineExecutionError,
    ScheduledKnobCommit,
    SchemaValidationError,
    SimulationRunOutput,
    SimViewSnapshot,
    WsimError,
    sha256_canonical,
)
from wsim.contracts.enums import ApplyBoundary
from wsim.contracts.twin import PrbAllocationEntry
from wsim.engine_lena.backend import (
    CONTAINER_WORK_DIR,
    LenaBackendConfig,
    build_binary_command,
    build_docker_run_command,
    check_seed,
    container_name,
    engine_digest,
    require_available,
)
from wsim.engine_lena.backend import remove_container as force_remove_container
from wsim.engine_lena.process import EngineConversation, LenaProcess
from wsim.engine_lena.protocol import checked_manifest, engine_failure, required_member
from wsim.engine_lena.results import (
    CHECKPOINT_FILE,
    LenaRunResults,
    load_run_results,
    read_checkpoint,
)
from wsim.engine_lena.service import LenaServiceSession
from wsim.engine_lena.workspace import LenaRunWorkspace
from wsim.runtime.trace import TraceEvent

_NEW = "new"
_PREPARED = "prepared"
_CLOSED = "closed"

#: Virtual time between two progress frames the engine is asked for while it advances.
PROGRESS_INTERVAL_S = 1.0

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_RUN_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,95}$")

T = TypeVar("T")

#: Distinguishes the engines started by one process from those of another.
_ENGINE_SEQUENCE = itertools.count(1)


def _new_run_id(build_plan_digest: str, seed: int) -> str:
    """The id of one run attempt: what it runs, and a number no other attempt shares.

    The same plan and seed name the same run, as they do in a ``RunManifest``; the process and
    sequence numbers keep two attempts at that run from sharing a container name.
    """
    digest = sha256_canonical({"build_plan_digest": build_plan_digest, "seed": seed})
    return f"run-{digest[:16]}-{os.getpid()}-{next(_ENGINE_SEQUENCE)}"


def _is_number(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _checked_member(frame: Mapping[str, Any], member: str, command: str) -> float:
    """A finite number the engine put in its answer to ``command``."""
    value = required_member(frame, member, kinds=(int, float))
    if not _is_number(value):
        raise engine_failure(
            f"the engine's answer to '{command}' does not carry a usable '{member}'",
            reason="protocol_violation",
            violation="missing_member",
            member=member,
            command=command,
        )
    return float(value)


class LenaContainerEngineAdapter:
    """The ``SimulationEngineAdapter`` for the containerized ``ns-3 + 5G-LENA`` engine.

    The engine is first contacted when its capability manifest is needed or when a run is
    prepared, whichever comes first; nothing is started by the constructor.
    """

    engine_backend = EngineBackendKind.NS3_5G_LENA
    """Which ``Engine Backend`` runs the run: always the containerized engine."""

    def __init__(
        self,
        config: LenaBackendConfig,
        *,
        on_progress: Callable[[Mapping[str, Any]], None] | None = None,
        manifest: EngineCapabilityManifest | None = None,
    ) -> None:
        """``on_progress`` receives every progress frame the engine writes while it advances.

        When ``manifest`` is supplied (e.g., cached by ``RunExecutor``), ``capability_manifest()``
        and ``prepare()`` skip spawning a separate throwaway discovery process/container.
        """
        self._config = config
        self._on_progress = on_progress
        self._manifest: EngineCapabilityManifest | None = manifest
        self._state = _NEW
        self._process: EngineConversation | None = None
        self._workspace: LenaRunWorkspace | None = None
        self._run_id: str | None = None
        self._build_plan: BuildPlan | None = None
        self._ir_paths: dict[str, Path] = {}
        self._seed = 0
        self._commits = 0
        self._settled_time_s: float | None = None
        self._results: LenaRunResults | None = None
        # A checkpoint accepted by load_checkpoint before prepare: where it is, its digest,
        # and the virtual time it was taken at.
        self._staged: tuple[Path, str, float] | None = None

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self._config.mode}, state={self._state!r})"

    def __enter__(self) -> LenaContainerEngineAdapter:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- what the outside may read -------------------------------------------------------------

    @property
    def config(self) -> LenaBackendConfig:
        """The backend this adapter was created with."""
        return self._config

    @property
    def state(self) -> str:
        """``"new"`` until a run is prepared, ``"prepared"`` while it runs, ``"closed"`` after."""
        return self._state

    @property
    def run_id(self) -> str | None:
        """The id of the run attempt, which names its container; ``None`` before one is started."""
        return self._run_id

    @property
    def workspace(self) -> LenaRunWorkspace | None:
        """The run directory while a run is prepared; ``None`` before and after."""
        return self._workspace

    @property
    def settled_time_s(self) -> float | None:
        """The virtual time the engine has settled; ``None`` before a run is prepared."""
        return self._settled_time_s

    @property
    def prb_allocations(self) -> tuple[PrbAllocationEntry, ...]:
        """Every span of ``Physical Resource Block`` s the engine allocated, once it reported."""
        return () if self._results is None else self._results.prb_allocations

    # -- identity ---------------------------------------------------------------------------------

    def capability_manifest(self) -> EngineCapabilityManifest:
        """The ``Engine Capability Manifest`` of the engine this adapter runs.

        It is read from the engine the first time it is needed — in a short session that starts
        the engine, asks for the manifest and shuts it down — and kept for the adapter's life.
        It stays readable after :meth:`close`.

        @raises EngineUnavailableError: when the engine cannot be run on this host.
        @raises EngineExecutionError: when the engine fails or publishes no valid manifest.
        """
        if self._manifest is None:
            self._manifest = read_capability_manifest(self._config)
        return self._manifest

    def engine_image_digest(self) -> str:
        """What identifies the engine build that runs: the image's digest, or the program's.

        @raises EngineUnavailableError: in binary mode, when the engine program cannot be read.
        """
        return engine_digest(self._config)

    # -- the SimulationEngineAdapter protocol ---------------------------------------------------

    def prepare(self, build_plan: BuildPlan, ir_paths: Mapping[str, Path], seed: int) -> None:
        """Stage the run and start an engine for it.

        Every ``Materialized IR`` the plan declares must be in ``ir_paths`` by its ``ir_id``;
        each is verified against the plan before the engine can read it. When a checkpoint was
        accepted by :meth:`load_checkpoint`, it is mounted with the run and the run starts from
        it.

        @raises SchemaValidationError: when ``build_plan`` is not a ``BuildPlan`` or the seed is
            not a 64-bit unsigned integer.
        @raises ResourceNotFoundError: when an IR the plan declares has no file.
        @raises ArtifactIntegrityError: when an IR file, or the staged checkpoint, does not hash
            to its recorded digest. Nothing is started in that case: every such check is made
            before the first engine process.
        @raises CapabilityMismatchError: when the plan needs a capability the engine lacks.
        @raises EngineUnavailableError: when the engine, its image or the Docker client is
            missing.
        @raises EngineExecutionError: when the engine fails from here on. The adapter is then
            closed.
        """
        self._require_state("prepare", _NEW)
        if not isinstance(build_plan, BuildPlan):
            raise SchemaValidationError(
                f"prepare needs a BuildPlan, found {type(build_plan).__name__}",
                details={"field": "build_plan", "found": type(build_plan).__name__},
            )
        check_seed(seed)
        # Everything the platform can check without an engine comes first, so that a run it
        # refuses has started none: not even the session that reads the engine's manifest.
        LenaRunWorkspace.verify_inputs(build_plan, ir_paths)
        if self._staged is not None:
            source, digest, _ = self._staged
            read_checkpoint(source, digest)
        manifest = self.capability_manifest()
        _check_capability_api(build_plan.engine_capability_api, manifest)
        require_available(self._config)

        workspace = LenaRunWorkspace.create(
            root=self._config.workspace_root, engine_work_dir=_engine_work_dir(self._config)
        )
        try:
            ir_manifest = workspace.stage_inputs(
                build_plan, ir_paths, supported_ir_versions=manifest.supported_ir_versions
            )
            payload: dict[str, Any] = {
                "build_plan_path": workspace.engine_path(workspace.build_plan_path),
                "ir_manifest": ir_manifest,
            }
            if self._staged is not None:
                payload["checkpoint_path"] = self._mount_checkpoint(workspace)
        except BaseException:
            workspace.dispose()
            raise  # nothing was started; the adapter may be prepared again
        self._workspace = workspace
        run_id = _new_run_id(build_plan.build_plan_digest, seed)
        try:
            process, _ = _launch(
                self._config, workspace, run_id, seed, self._on_progress, expected=manifest
            )
            answer = process.request("prepare", payload)
            start_time_s = _checked_member(answer, "start_time_s", "prepare")
        except BaseException:
            self._state = _CLOSED
            self._end_run()
            raise
        self._run_id = run_id
        self._build_plan = build_plan
        self._ir_paths = dict(ir_paths)
        self._seed = seed
        self._commits = 0
        self._results = None
        self._staged = None
        self._settled_time_s = start_time_s
        self._process = process
        self._state = _PREPARED

    def step_until(self, target_time_s: float) -> None:
        """Advance the engine's clock to ``target_time_s``.

        Advancing to an instant the engine has already settled changes nothing and sends nothing:
        the runner asks every run to settle virtual time 0 before it starts, and a run that
        resumes from a checkpoint starts later than that.

        @raises SchemaValidationError: when ``target_time_s`` is not a finite non-negative number.
        @raises EngineExecutionError: when the engine fails or exceeds its deadline; the adapter
            is then closed.
        """
        process = self._require_prepared("step_until")
        if not _is_number(target_time_s) or target_time_s < 0:
            raise SchemaValidationError(
                "step_until needs a finite, non-negative target_time_s",
                details={"field": "target_time_s", "found": repr(target_time_s)},
            )
        if self._settled_time_s is not None and target_time_s <= self._settled_time_s:
            return

        def advance() -> None:
            answer = process.request(
                "step_until",
                {
                    "target_time_s": float(target_time_s),
                    "progress_interval_s": PROGRESS_INTERVAL_S,
                },
            )
            self._settled_time_s = _checked_member(answer, "settled_time_s", "step_until")

        self._during_run("step_until", advance)

    def snapshot_views(self, target_ids: Sequence[str]) -> dict[str, SimViewSnapshot]:
        """Read-only views of the targets, addressed by canonical target id.

        @raises SchemaValidationError: when a target id is not a non-empty string.
        @raises EngineExecutionError: when the engine does not know a target, fails, or reports
            a view that does not fit the frozen ``SimViewSnapshot``; the adapter is then closed.
        """
        process = self._require_prepared("snapshot_views")
        if any(
            isinstance(target, bool) or not isinstance(target, str) or not target
            for target in target_ids
        ):
            raise SchemaValidationError(
                "snapshot_views needs canonical target ids as non-empty strings",
                details={"field": "target_ids", "found": [repr(target) for target in target_ids]},
            )
        wanted = list(dict.fromkeys(target_ids))
        return self._during_run("snapshot_views", lambda: self._read_views(process, wanted))

    def apply_knob_commit(self, commit: ScheduledKnobCommit) -> None:
        """Hand a scheduled ``Control Knob`` commit to the engine.

        The engine takes the value no earlier than ``apply_at_s`` and at the knob's declared
        boundary; this method returns as soon as the engine has accepted the commit.

        @raises SchemaValidationError: when ``commit`` is not a ``ScheduledKnobCommit``.
        @raises CapabilityMismatchError: when the engine has no such knob, as it says itself.
        @raises EngineExecutionError: when the engine fails; the adapter is then closed.
        """
        process = self._require_prepared("apply_knob_commit")
        if not isinstance(commit, ScheduledKnobCommit):
            raise SchemaValidationError(
                f"apply_knob_commit needs a ScheduledKnobCommit, found {type(commit).__name__}",
                details={"field": "commit", "found": type(commit).__name__},
            )

        def apply() -> None:
            answer = process.request("apply_knob", {"commit": commit.model_dump(mode="json")})
            boundary = answer.get("applied_boundary")
            if boundary not in {item.value for item in ApplyBoundary}:
                raise engine_failure(
                    f"the engine said it would apply a commit at {boundary!r}, which is not a"
                    " boundary the platform knows",
                    reason="protocol_violation",
                    violation="applied_boundary",
                )

        self._during_run("apply_knob_commit", apply)
        self._commits += 1

    def collect_results(self) -> SimulationRunOutput:
        """Have the engine report the run and return it.

        The call reports the run as it stands: call it after the last :meth:`step_until`.
        ``metrics_summary.control_decisions_count`` is the number of commits this adapter handed
        to the engine, which the control plane and not the engine is responsible for.

        @raises EngineExecutionError: when the engine fails, or reports a file outside its
            output directory, a file it did not write, or a result that is not this run's or that
            the platform cannot hold.
        @raises ArtifactIntegrityError: when a reported file does not hash to its declared digest.
            In each case the adapter is then closed.
        """
        process = self._require_prepared("collect_results")
        build_plan, workspace = self._build_plan, self._workspace
        assert build_plan is not None and workspace is not None

        def collect() -> None:
            answer = process.request("collect")
            self._results = load_run_results(
                answer,
                workspace,
                build_plan_digest=build_plan.build_plan_digest,
                seed=self._seed,
                control_decisions=self._commits,
            )

        self._during_run("collect_results", collect)
        assert self._results is not None  # set by collect()
        return self._results.output

    def close(self) -> None:
        """End the run: ask the engine to stop, remove its container and delete the run directory.

        Safe to call more than once, and in any state. The manifest and the reported result stay
        readable afterwards; the run methods do not.

        @raises EngineExecutionError: when an engine container cannot be removed.
        """
        if self._state == _CLOSED:
            return
        self._state = _CLOSED
        self._end_run()

    # -- the CheckpointableEngineAdapter protocol ----------------------------------------------

    def save_checkpoint(self, out_path: Path) -> tuple[float, str]:
        """Write the engine's state to ``out_path``; return the virtual time and the file's SHA-256.

        The engine writes its checkpoint into the run directory. Whatever is there already, where
        the checkpoint goes, is removed before it does: a link left there would have the engine
        write through it, to a file that is not the run's. The adapter then checks that what the
        engine wrote is a file of the output directory and no link, that it hashes to the digest
        the engine declared, and that it is a checkpoint of this engine, before it puts it at
        ``out_path``.

        @raises EngineExecutionError: when the engine fails, or reports a checkpoint it did not
            write, that is not a file of the output directory, or that cannot be read; the adapter
            is then closed.
        @raises ArtifactIntegrityError: when the checkpoint does not hash to the declared digest.
        """
        process = self._require_prepared("save_checkpoint")
        workspace = self._workspace
        assert workspace is not None
        written = workspace.out_dir / CHECKPOINT_FILE
        target = Path(out_path)

        def take() -> tuple[float, str]:
            with contextlib.suppress(FileNotFoundError):
                written.unlink()  # the link or the file an earlier run left
            answer = process.request("checkpoint", {"out_path": workspace.engine_path(written)})
            sim_time_s = _checked_member(answer, "sim_time_s", "checkpoint")
            declared = answer.get("sha256")
            if not isinstance(declared, str) or _SHA256.fullmatch(declared) is None:
                raise engine_failure(
                    "the engine did not declare a sha256 for the checkpoint it wrote",
                    reason="invalid_engine_output",
                    member="sha256",
                    command="checkpoint",
                )
            located = workspace.host_output_path(str(written), member="out_path")
            try:
                found = read_checkpoint(located, declared)
            except SchemaValidationError as error:
                raise engine_failure(
                    f"the checkpoint the engine wrote cannot be read: {error.message}",
                    reason="invalid_engine_output",
                    command="checkpoint",
                ) from error
            if found != sim_time_s:
                raise engine_failure(
                    "the checkpoint the engine wrote is not for the instant it reported",
                    reason="invalid_engine_output",
                    command="checkpoint",
                )
            _copy_atomically(located, target)
            return sim_time_s, declared

        return self._during_run("save_checkpoint", take)

    def load_checkpoint(self, checkpoint_path: Path, expected_sha256: object) -> float:
        """Take a checkpoint once its content matches ``expected_sha256``; return its virtual time.

        Before :meth:`prepare` the checkpoint is only accepted: it is mounted with the run when
        the run is prepared, and the run starts from it. On a prepared engine the current run is
        ended and started again from the checkpoint, because a container can only be given its
        inputs before it starts.

        @raises ResourceNotFoundError: when there is no file at ``checkpoint_path``.
        @raises ArtifactIntegrityError: when the file does not hash to ``expected_sha256``.
        @raises SchemaValidationError: when the file is not a checkpoint of this engine.
        """
        if self._state == _CLOSED:
            raise engine_failure(
                "load_checkpoint() was called after the run ended", reason="closed"
            )
        if not isinstance(expected_sha256, str):
            raise SchemaValidationError(
                "load_checkpoint needs the checkpoint's sha256 as a string",
                details={"field": "expected_sha256", "found": repr(expected_sha256)},
            )
        source = Path(checkpoint_path)
        sim_time_s = read_checkpoint(source, expected_sha256)
        self._staged = (source, expected_sha256, sim_time_s)
        if self._state == _NEW:
            return sim_time_s
        plan, ir_paths, seed = self._build_plan, dict(self._ir_paths), self._seed
        assert plan is not None
        try:
            self._end_run()
            self._state = _NEW
            self.prepare(plan, ir_paths, seed)
        except BaseException:
            self._state = _CLOSED
            self._end_run()
            raise
        return sim_time_s

    # -- engine events ---------------------------------------------------------------------------

    def collect_trace_events(self) -> tuple[TraceEvent, ...]:
        """Every engine event of the run, once the engine has reported it; empty before."""
        return () if self._results is None else self._results.events

    # -- internals: starting ---------------------------------------------------------------------

    def _mount_checkpoint(self, workspace: LenaRunWorkspace) -> str:
        """Put the accepted checkpoint in the run directory; name it as the engine sees it."""
        assert self._staged is not None
        source, digest, _ = self._staged
        read_checkpoint(source, digest)  # accepted once; checked again now that it is used
        workspace.stage_checkpoint(source)
        return workspace.engine_path(workspace.checkpoint_path)

    # -- internals: state ------------------------------------------------------------------------

    def _require_state(self, method: str, state: str) -> None:
        if self._state != state:
            reason = "closed" if self._state == _CLOSED else "already_prepared"
            raise engine_failure(
                f"{method}() cannot be called on an adapter in state '{self._state}'",
                reason=reason,
                state=self._state,
            )

    def _require_prepared(self, method: str) -> EngineConversation:
        """The engine process of a live run, or an error saying why there is none."""
        if self._state == _NEW:
            raise engine_failure(f"{method}() was called before prepare()", reason="not_prepared")
        if self._state == _CLOSED:
            raise engine_failure(f"{method}() was called after the run ended", reason="closed")
        process = self._process
        if process is None or not process.alive:
            raise self._fail(
                engine_failure(
                    f"{method}() cannot run: the engine process of this run has ended",
                    reason="engine_exited",
                    exit_code=None if process is None else process.exit_code,
                )
            )
        return process

    def _during_run(self, method: str, action: Callable[[], T]) -> T:
        """Do one step of the run; whatever goes wrong in it ends the run.

        A platform error is raised as it is. Any other exception is the engine's fault — it
        reported something that no reader was written to refuse — and is raised as an
        ``EngineExecutionError``. In both cases the engine has been stopped and the run directory
        removed first, so nothing of the run outlives the error.
        """
        try:
            return action()
        except WsimError as error:
            raise self._fail(error) from error
        except Exception as error:
            raise self._fail(
                engine_failure(
                    f"the engine reported something the platform could not read: {error}",
                    reason="invalid_engine_output",
                    method=method,
                    exception=type(error).__name__,
                )
            ) from error

    def _read_views(
        self, process: EngineConversation, wanted: Sequence[str]
    ) -> dict[str, SimViewSnapshot]:
        """Ask the engine for views of ``wanted`` and check each one it reports."""
        answer = process.request("snapshot", {"target_ids": list(wanted)})
        views = required_member(answer, "views", kinds=dict)
        snapshots: dict[str, SimViewSnapshot] = {}
        for target_id in wanted:
            if not isinstance(views, dict) or target_id not in views:
                raise engine_failure(
                    f"the engine reported no view of '{target_id}'",
                    reason="invalid_engine_output",
                    target_id=target_id,
                )
            try:
                view = SimViewSnapshot.model_validate(views[target_id])
            except ValidationError as error:
                raise engine_failure(
                    f"the engine reported a view of '{target_id}' that does not fit the frozen"
                    " SimViewSnapshot",
                    reason="invalid_engine_output",
                    target_id=target_id,
                    errors=[
                        {"path": list(issue["loc"]), "message": issue["msg"]}
                        for issue in error.errors()
                    ],
                ) from error
            if view.target_id != target_id:
                raise engine_failure(
                    f"the engine reported the view of '{view.target_id}' for '{target_id}'",
                    reason="invalid_engine_output",
                    target_id=target_id,
                )
            snapshots[target_id] = view
        return snapshots

    def _fail(self, error: WsimError) -> WsimError:
        """End the run — engine, container and run directory — and return ``error``."""
        self._state = _CLOSED
        try:
            self._end_run()
        except EngineExecutionError as cleanup_error:
            error.add_note(f"the engine could not be cleaned up: {cleanup_error}")
        return error

    def _end_run(self) -> None:
        process, self._process = self._process, None
        workspace, self._workspace = self._workspace, None
        try:
            if process is not None:
                process.close()
        finally:
            if workspace is not None:
                workspace.dispose()


# ---------------------------------------------------------------------------
# Starting an engine
# ---------------------------------------------------------------------------


def _engine_work_dir(config: LenaBackendConfig) -> str | None:
    """Where the engine sees the run directory: a mount point in Docker mode, the host otherwise.

    A run the engine service serves reads the host paths too: the gateway and the service mount
    the work directory at the same path, and the session checks that they do.
    """
    return CONTAINER_WORK_DIR if config.image_ref is not None else None


def _launch(
    config: LenaBackendConfig,
    workspace: LenaRunWorkspace,
    run_id: str,
    seed: int,
    on_progress: Callable[[Mapping[str, Any]], None] | None,
    *,
    expected: EngineCapabilityManifest | None = None,
) -> tuple[EngineConversation, EngineCapabilityManifest]:
    """Start an engine for ``workspace``, greet it and read its manifest from it.

    With ``expected``, the manifest the engine publishes must be the one given: the engine that
    runs a plan must be the engine whose manifest the plan was validated against.
    """
    options: dict[str, Any] = {
        "timeout_s": config.timeout_s,
        "terminate_grace_s": config.terminate_grace_s,
        "command_timeouts": config.command_timeouts,
        "on_progress": on_progress,
    }
    if config.service_socket is not None:
        work_dir = config.service_work_dir
        assert work_dir is not None  # a validated service configuration names both
        process: EngineConversation = LenaServiceSession(
            config.service_socket,
            run_dir=workspace.root,
            service_work_dir=work_dir,
            **options,
        )
    elif config.image_ref is not None:
        name = container_name(run_id)
        argv = build_docker_run_command(
            config,
            run_id=run_id,
            in_dir=workspace.in_dir,
            out_dir=workspace.out_dir,
            seed=seed,
        )
        process = LenaProcess(
            argv,
            container_name=name,
            remove_container=lambda _: force_remove_container(config, name),
            **options,
        )
    else:
        assert config.binary_path is not None  # a validated configuration names one of the three
        process = LenaProcess(
            build_binary_command(config, work_dir=workspace.root, seed=seed), **options
        )
    try:
        process.start(run_id=run_id, seed=seed)
        published = checked_manifest(process.request("capability"))
        if expected is not None and sha256_canonical(published) != sha256_canonical(expected):
            raise engine_failure(
                "the engine started for this run is not the engine whose capability manifest"
                " the run was checked against",
                reason="engine_changed",
                command="capability",
            )
    except BaseException:
        process.close()
        raise
    return process, published


def read_capability_manifest(config: LenaBackendConfig) -> EngineCapabilityManifest:
    """Ask the engine of ``config`` for its ``Engine Capability Manifest``.

    A short session of its own: an empty run directory is made, the engine is started in it,
    asked for its manifest, and shut down. Nothing is kept afterwards.

    @raises EngineUnavailableError: when the engine cannot be run on this host.
    @raises EngineExecutionError: when the engine fails or publishes no valid manifest.
    """
    require_available(config)
    workspace = LenaRunWorkspace.create(
        root=config.workspace_root, engine_work_dir=_engine_work_dir(config)
    )
    try:
        process, manifest = _launch(
            config,
            workspace,
            f"capability-{os.getpid()}-{next(_ENGINE_SEQUENCE)}",
            0,
            None,
        )
        process.close()
        return manifest
    finally:
        workspace.dispose()


def _check_capability_api(plan_api: str, manifest: EngineCapabilityManifest) -> None:
    """The engine must provide the capability API the plan was compiled for.

    A plan compiled for API ``1.a`` runs on an engine providing ``1.b`` with ``b >= a``: a minor
    engine upgrade only adds capabilities (ADR-0008). It never runs on an engine of another major
    version, or of a minor version older than the plan's.
    """
    engine_api = manifest.engine_capability_api
    try:
        plan_version, engine_version = Version(plan_api), Version(engine_api)
    except InvalidVersion as error:
        raise CapabilityMismatchError(
            f"the BuildPlan was compiled for engine capability API '{plan_api}', which is not a"
            " version",
            details={"plan_api": plan_api, "engine_api": engine_api},
        ) from error
    if plan_version.major != engine_version.major or engine_version < plan_version:
        raise CapabilityMismatchError(
            f"the BuildPlan was compiled for engine capability API '{plan_api}', but this engine"
            f" provides '{engine_api}'",
            details={"plan_api": plan_api, "engine_api": engine_api},
        )


def _copy_atomically(source: Path, target: Path) -> None:
    """Put a copy of ``source`` at ``target`` in one step, so ``target`` is never half a file."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=target.parent, prefix=".checkpoint-", suffix=".tmp"
    )
    os.close(descriptor)
    try:
        shutil.copyfile(source, temporary_name)
        os.replace(temporary_name, target)
    except BaseException:
        Path(temporary_name).unlink(missing_ok=True)
        raise
