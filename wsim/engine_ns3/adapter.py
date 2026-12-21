"""``Ns3EngineAdapter``: the ``SimulationEngineAdapter`` backed by the ns-3 engine.

The adapter is the whole of the Python side of one engine run. A caller sees only the frozen
``wsim.contracts.SimulationEngineAdapter`` protocol::

    adapter = Ns3EngineAdapter(Ns3BackendConfig.binary(Path("wsim_engine")))
    manifest = adapter.capability_manifest()          # what this engine build can do
    adapter.prepare(build_plan, ir_paths, seed=42)    # start the engine for this run
    adapter.step_until(0.5)                           # tick-batched control loop:
    views = adapter.snapshot_views(("node:a", "iface:b:rf0"))
    adapter.apply_knob_commit(commit)
    ...
    adapter.step_until(build_plan.expanded_scenario.duration_s)
    output = adapter.collect_results()
    adapter.close()

Design
------
* **One run per adapter.** The adapter owns one engine process and one isolated run directory,
  and nothing it holds is shared with any other run (AGENTS.md rule 4).
* **Nothing is trusted.** The engine's manifest is validated against the frozen schema and model;
  every Materialized IR is verified against the plan's digest before the engine sees it; the
  plan's capability API must be compatible with the engine's; the engine's greeting and result
  must echo the plan digest and seed of this run; every record the engine reports must satisfy
  the frozen models.
* **Errors are the platform's.** Malformed input and manifests raise ``SchemaValidationError``
  (400); an engine that is missing, fails, hangs, dies or breaks the protocol raises
  ``EngineExecutionError`` (500) and is never left running; a plan or IR the engine cannot serve
  raises ``CapabilityMismatchError`` (422); a tampered IR raises ``ArtifactIntegrityError`` (409).

The adapter is not thread-safe: one thread drives a run. ``close()`` may be called from a
``finally`` block on that thread.
"""

from __future__ import annotations

import itertools
import math
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion, Version
from pydantic import ValidationError

from wsim.contracts import (
    BuildPlan,
    CapabilityMismatchError,
    EngineCapabilityManifest,
    EngineExecutionError,
    ScheduledKnobCommit,
    SchemaValidationError,
    SimulationRunOutput,
    SimViewSnapshot,
)
from wsim.engine_ns3.backend import (
    Ns3BackendConfig,
    build_docker_run_command,
    build_engine_command,
)
from wsim.engine_ns3.manifest import export_capability_manifest, load_manifest_file
from wsim.engine_ns3.process import EngineProcess, engine_error, run_to_completion
from wsim.engine_ns3.results import load_run_output
from wsim.engine_ns3.workspace import RunWorkspace
from wsim.store.artifacts import sha256_of_file

# A seed reaches the engine as a 64-bit integer on its command line.
_SEED_LOWEST = -(2**63)
_SEED_HIGHEST = 2**63 - 1

_NEW = "new"
_PREPARED = "prepared"
_CLOSED = "closed"

#: Seconds given to removing a container that outlived its client.
_CLEANUP_TIMEOUT_S = 30.0

# Distinguishes the containers started by one process from those of another.
_CONTAINER_SEQUENCE = itertools.count(1)


def _check_seed(seed: int) -> None:
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise SchemaValidationError(
            f"seed must be an integer, found {type(seed).__name__}", details={"seed": repr(seed)}
        )
    if not _SEED_LOWEST <= seed <= _SEED_HIGHEST:
        raise SchemaValidationError(
            "seed must fit in a 64-bit integer",
            details={"seed": seed, "lowest": _SEED_LOWEST, "highest": _SEED_HIGHEST},
        )


class Ns3EngineAdapter:
    """The ``SimulationEngineAdapter`` for the C++ ns-3 engine described by `config`."""

    def __init__(self, config: Ns3BackendConfig) -> None:
        """
        Nothing is started here: the engine is first contacted when its manifest is needed.
        """
        self._config = config
        self._manifest: EngineCapabilityManifest | None = None
        self._binary_digest: str | None = None
        self._state = _NEW
        self._workspace: RunWorkspace | None = None
        self._process: EngineProcess | None = None
        self._plan_digest = ""
        self._seed = 0
        self._commits: list[ScheduledKnobCommit] = []

    def __repr__(self) -> str:
        return f"Ns3EngineAdapter({self._config!r}, state={self._state!r})"

    def __enter__(self) -> Ns3EngineAdapter:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @property
    def config(self) -> Ns3BackendConfig:
        """The backend this adapter was created with."""
        return self._config

    @property
    def workspace(self) -> Path | None:
        """The run directory while a run is prepared; ``None`` before and after."""
        return None if self._workspace is None else self._workspace.root

    # -- identity ---------------------------------------------------------------------------------

    def capability_manifest(self) -> EngineCapabilityManifest:
        """The Engine Capability Manifest of the engine this adapter runs.

        It is read once, from the file `manifest_path` names when there is one and otherwise by
        asking the engine to export it, and then kept for the life of the adapter. It stays
        available after :meth:`close`.

        @raises EngineExecutionError: when the engine cannot be started, fails or times out.
        @raises SchemaValidationError: when the manifest is not valid.
        @raises ResourceNotFoundError: when `manifest_path` names a file that does not exist.
        """
        if self._manifest is None:
            if self._config.manifest_path is not None:
                self._manifest = load_manifest_file(self._config.manifest_path)
            else:
                self._manifest, _ = export_capability_manifest(self._config)
        return self._manifest

    def engine_image_digest(self) -> str:
        """What identifies the engine build that runs: the image's digest-pinned reference, or
        the ``sha256:`` of the engine binary."""
        if self._config.image_ref is not None:
            return self._config.image_ref
        binary = self._config.binary_path
        if binary is None:  # unreachable: a validated configuration names exactly one of the two
            raise engine_error(
                "the backend names neither an engine program nor an engine image",
                reason="engine_not_found",
            )
        if self._binary_digest is None:
            try:
                digest = sha256_of_file(binary)
            except OSError as error:
                raise engine_error(
                    f"the engine program '{binary}' cannot be read",
                    reason="engine_not_found",
                    path=str(binary),
                    cause=str(error),
                ) from error
            self._binary_digest = f"sha256:{digest}"
        return self._binary_digest

    # -- the SimulationEngineAdapter protocol ---------------------------------------------------

    def prepare(self, build_plan: BuildPlan, ir_paths: dict[str, Path], seed: int) -> None:
        """Start an engine process for `build_plan` and have it load the run.

        Every Materialized IR the plan declares must be present in `ir_paths`, keyed by its
        ``ir_id``; each file is verified against the plan before the engine is started.

        @raises SchemaValidationError: when `seed` is not a 64-bit integer, `build_plan` is not a
            ``BuildPlan``, or an IR file is not a valid Materialized IR of its declared kind.
        @raises ResourceNotFoundError: when an IR the plan declares is not provided or not on disk.
        @raises ArtifactIntegrityError: when an IR file does not match the plan's digest.
        @raises CapabilityMismatchError: when the plan needs a capability or an IR format this
            engine does not provide.
        @raises EngineExecutionError: when the engine cannot be started or rejects the run.
        """
        self._require_state("prepare", _NEW)
        if not isinstance(build_plan, BuildPlan):
            raise SchemaValidationError(
                f"prepare needs a BuildPlan, found {type(build_plan).__name__}",
                details={"found": type(build_plan).__name__},
            )
        _check_seed(seed)
        self._check_capability_api(build_plan.engine_capability_api)

        workspace = RunWorkspace.create(
            build_plan,
            ir_paths,
            supported_ir_versions=dict(self.capability_manifest().supported_ir_versions),
            mirror_ir=self._config.portable_ir_mirror,
            root=self._config.workspace_root,
        )
        self._workspace = workspace
        process = self._start_process(workspace, seed)
        try:
            greeting = process.start()
            self._check_greeting(greeting, build_plan, seed)
        except BaseException:
            process.abort()
            self._dispose()
            raise
        self._process = process
        self._plan_digest = build_plan.build_plan_digest
        self._seed = seed
        self._state = _PREPARED

    def step_until(self, target_time_s: float) -> None:
        """Advance the engine's clock to `target_time_s` (never beyond the scenario's end).

        @raises SchemaValidationError: when `target_time_s` is not a finite non-negative number.
        @raises EngineExecutionError: when the engine refuses (for example a step backwards),
            fails, or does not answer within the configured time.
        """
        process = self._require_running("step_until")
        if (
            isinstance(target_time_s, bool)
            or not isinstance(target_time_s, (int, float))
            or not math.isfinite(target_time_s)
            or target_time_s < 0
        ):
            raise SchemaValidationError(
                "step_until needs a finite, non-negative target_time_s",
                details={"target_time_s": repr(target_time_s)},
            )
        process.request({"command": "step_until", "target_time_s": float(target_time_s)})

    def snapshot_views(self, target_ids: Sequence[str]) -> dict[str, SimViewSnapshot]:
        """Read-only views of the targets, addressed by canonical target id.

        @raises SchemaValidationError: when a target id is not a non-empty string.
        @raises EngineExecutionError: when the engine does not know a target, or answers with a
            view that does not fit the frozen ``SimViewSnapshot``.
        """
        process = self._require_running("snapshot_views")
        if any(
            isinstance(target, bool) or not isinstance(target, str) or not target
            for target in target_ids
        ):
            raise SchemaValidationError(
                "snapshot_views needs canonical target ids as non-empty strings",
                details={"target_ids": [repr(target) for target in target_ids]},
            )
        answer = process.request({"command": "snapshot", "target_ids": list(target_ids)})
        views = answer.get("views")
        if not isinstance(views, dict):
            raise engine_error(
                "the engine answered a snapshot request without a 'views' object",
                reason="protocol_violation",
                engine_answer=answer,
            )
        snapshots: dict[str, SimViewSnapshot] = {}
        for target_id in target_ids:
            if target_id in snapshots:
                continue
            try:
                snapshots[target_id] = SimViewSnapshot.model_validate(views.get(target_id))
            except ValidationError as error:
                raise engine_error(
                    f"the engine reported a view of '{target_id}' that does not fit the frozen "
                    "SimViewSnapshot",
                    reason="invalid_engine_output",
                    target_id=target_id,
                    view=views.get(target_id),
                    errors=[
                        {"path": list(issue["loc"]), "message": issue["msg"]}
                        for issue in error.errors()
                    ],
                ) from error
        return snapshots

    def apply_knob_commit(self, commit: ScheduledKnobCommit) -> None:
        """Hand a scheduled Control Knob commit to the engine.

        The engine takes the value no earlier than ``apply_at_s`` and at the knob's declared
        boundary; this method returns as soon as the engine has accepted the commit.
        @raises SchemaValidationError: when `commit` is not a ``ScheduledKnobCommit``.
        @raises EngineExecutionError: when the engine refuses it — a knob, target, boundary or
            value that differs from what its manifest declares.
        """
        process = self._require_running("apply_knob_commit")
        if not isinstance(commit, ScheduledKnobCommit):
            raise SchemaValidationError(
                f"apply_knob_commit needs a ScheduledKnobCommit, found {type(commit).__name__}",
                details={"found": type(commit).__name__},
            )
        process.request({"command": "apply_knob", "commit": commit.model_dump(mode="json")})
        self._commits.append(commit)

    def collect_results(self) -> SimulationRunOutput:
        """Have the engine write its result and return it.

        The call reports the run as it stands: call it after the last :meth:`step_until`.
        ``metrics_summary.control_decisions_count`` is the number of commits this adapter handed
        to the engine, which the control plane and not the engine is responsible for.
        @raises EngineExecutionError: when the engine fails, or writes a result that is missing,
            belongs to another run, or breaks the frozen models.
        @raises ArtifactIntegrityError: when a Parquet packet trace does not match its digest.
        """
        process = self._require_running("collect_results")
        answer = process.request({"command": "collect"})
        name = answer.get("result_path")
        workspace = self._workspace
        if workspace is None or not isinstance(name, str) or not name:
            raise engine_error(
                "the engine did not say where it wrote the run result",
                reason="protocol_violation",
                engine_answer=answer,
            )
        return load_run_output(
            workspace.out_dir / name,
            out_dir=workspace.out_dir,
            build_plan_digest=self._plan_digest,
            seed=self._seed,
            control_decisions=len(self._commits),
        )

    def close(self) -> None:
        """End the run: stop the engine and delete its run directory.

        Safe to call more than once, and at any state. The manifest and the engine digest stay
        readable afterwards; the run methods do not.
        @raises EngineExecutionError: when an engine container cannot be removed.
        """
        if self._state == _CLOSED:
            return
        self._state = _CLOSED
        failure: Exception | None = None
        if self._process is not None:
            try:
                self._process.close()
            except Exception as error:  # reported after the run directory is gone
                failure = error
            self._process = None
        self._dispose()
        if failure is not None:
            raise failure

    # -- internals -------------------------------------------------------------------------------

    def _start_process(self, workspace: RunWorkspace, seed: int) -> EngineProcess:
        """The engine process for this run: a local binary, or a locked-down container."""
        config = self._config
        if config.mode == "binary":
            argv = build_engine_command(
                config,
                plan_path=workspace.plan_path,
                ir_dir=workspace.ir_dir,
                out_dir=workspace.out_dir,
                seed=seed,
                serve=True,
            )
            return EngineProcess(
                argv, timeout_s=config.timeout_s, terminate_grace_s=config.terminate_grace_s
            )

        self._container_name = f"wsim-ns3-{os.getpid()}-{next(_CONTAINER_SEQUENCE)}"
        container = self._container_name
        return EngineProcess(
            build_docker_run_command(
                config,
                plan_dir=workspace.plan_dir,
                ir_dir=workspace.ir_dir,
                out_dir=workspace.out_dir,
                seed=seed,
                container_name=container,
            ),
            timeout_s=config.timeout_s,
            terminate_grace_s=config.terminate_grace_s,
            after_force_kill=lambda: self._remove_container(container),
        )

    def _remove_container(self, container: str) -> None:
        """Remove a container that outlived a killed client, by the name it was started with."""
        try:
            run_to_completion(
                [str(self._config.docker_path), "rm", "-f", container],
                timeout_s=_CLEANUP_TIMEOUT_S,
                terminate_grace_s=self._config.terminate_grace_s,
            )
        except EngineExecutionError as error:
            raise engine_error(
                f"the engine container '{container}' could not be removed",
                reason="container_cleanup_failed",
                container=container,
                cause=error.message,
            ) from error

    def _check_capability_api(self, plan_api: str) -> None:
        """The engine must provide the capability API the plan was compiled for.

        A plan compiled for API ``1.a`` runs on an engine providing ``1.b`` with ``b >= a``: a
        minor engine upgrade only adds capabilities (ADR-0008). It never runs on an engine of
        another major version, or of a minor version older than the plan's.
        """
        engine_api = self.capability_manifest().engine_capability_api
        try:
            plan_version, engine_version = Version(plan_api), Version(engine_api)
        except InvalidVersion as error:
            raise CapabilityMismatchError(
                f"the BuildPlan was compiled for engine capability API '{plan_api}', which is not "
                "a version",
                details={"plan_api": plan_api, "engine_api": engine_api},
            ) from error
        compatible = plan_version.major == engine_version.major and engine_version >= plan_version
        if not compatible:
            raise CapabilityMismatchError(
                f"the BuildPlan was compiled for engine capability API '{plan_api}', but this "
                f"engine provides '{engine_api}'",
                details={"plan_api": plan_api, "engine_api": engine_api},
            )

    def _check_greeting(self, greeting: dict[str, Any], build_plan: BuildPlan, seed: int) -> None:
        """The engine must confirm that it loaded this run, and not some other one."""
        expected = {
            "build_plan_digest": build_plan.build_plan_digest,
            "seed": seed,
            "engine_capability_api": self.capability_manifest().engine_capability_api,
        }
        for member, value in expected.items():
            if greeting.get(member) != value:
                raise engine_error(
                    f"the engine reported {member}={greeting.get(member)!r}, but this run has "
                    f"{value!r}",
                    reason="greeting_mismatch",
                    member=member,
                    expected=value,
                    found=greeting.get(member),
                )

    def _dispose(self) -> None:
        if self._workspace is not None:
            self._workspace.dispose()
            self._workspace = None

    def _require_state(self, method: str, state: str) -> None:
        if self._state != state:
            reason = "closed" if self._state == _CLOSED else "already_prepared"
            raise engine_error(
                f"{method}() cannot be called on an adapter in state '{self._state}'",
                reason=reason,
                state=self._state,
            )

    def _require_running(self, method: str) -> EngineProcess:
        """The engine process of a live run, or an error explaining why there is none."""
        if self._state == _NEW:
            raise engine_error(f"{method}() was called before prepare()", reason="not_prepared")
        if self._state == _CLOSED:
            raise engine_error(f"{method}() was called after close()", reason="closed")
        process = self._process
        if process is None or not process.alive:
            raise engine_error(
                f"{method}() cannot run: the engine process of this run has ended",
                reason="engine_not_running",
            )
        return process


__all__ = ["Ns3EngineAdapter"]
