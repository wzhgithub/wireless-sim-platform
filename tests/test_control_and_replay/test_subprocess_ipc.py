"""``SUBPROCESS_IPC`` isolation with a *real* Python worker process (no subprocess mocking)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from wsim.contracts import (
    ControlExecutionMode,
    ControlScope,
    ExecutionIsolation,
    FailureReasonCode,
    PluginManifest,
    RunnerState,
)
from wsim.contracts.errors import ControlTimeoutError
from wsim.contracts.ipc import TickBatchRequest, TickBatchResponse
from wsim.contracts.models import SimViewSnapshot
from wsim.runtime import PluginWorkerError, SubprocessPluginWorker, TickBatchedControlBridge
from wsim.store import SqliteArtifactStore

from .support import (
    PLUGINS,
    compile_plan,
    control_manifest,
    events_of,
    plain_link,
    read_control_log,
    registry,
    run,
    store_plan,
)
from .test_bridge_in_process import periodic
from .worker_plugins import TX_POWER


def isolated(cls: str, **manifest_kwargs: Any) -> PluginManifest:
    """A control manifest whose plugin is hosted in a subprocess (class ``cls`` of the module)."""
    return control_manifest(
        f"ipc.{cls}",
        stage="spectrum_control",
        isolation=ExecutionIsolation.SUBPROCESS_IPC,
        entrypoint=f"{PLUGINS}:{cls}",
        **manifest_kwargs,
    )


def stamps(manifest_run: Any, store: SqliteArtifactStore) -> list[dict[str, str]]:
    """The ``reason`` stamps of every action the worker-side policy filed for ``iface:a:rf0``."""
    parsed = []
    for entry in read_control_log(manifest_run, store):
        for action in entry.actions:
            if action.target_id == "iface:a:rf0":
                parts = action.reason.split(";")
                parsed.append(dict(zip(parts[::2], parts[1::2], strict=True)))
    return parsed


def ticks_of(manifest_run: Any, store: SqliteArtifactStore) -> list[tuple[float, str, int]]:
    """``(sim_time_s, target_id, tick count)`` of every action the per-target counter filed."""
    return [
        (entry.sim_time_s, action.target_id, int(action.reason.split(";")[-1]))
        for entry in read_control_log(manifest_run, store)
        for action in entry.actions
    ]


def driven(
    store: SqliteArtifactStore,
    manifest: PluginManifest,
    *,
    duration_s: float = 0.3,
    **bridge_kwargs: Any,
) -> tuple[Any, Any, Any]:
    builder = plain_link(duration_s=duration_s).with_control(
        "info", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)
    bridge = TickBatchedControlBridge(plan, registry(manifest), **bridge_kwargs)
    return bridge, plan, run(plan, store, hook=bridge)


# --------------------------------------------------------------------------
# Isolation
# --------------------------------------------------------------------------


def test_a_subprocess_plugin_runs_in_another_os_process_and_stays_stateful_across_ticks(
    store: SqliteArtifactStore,
) -> None:
    manifest = isolated("WorkerInfoPolicy")

    bridge, _, manifest_run = driven(store, manifest)

    # The plugin executed in a different OS PID — the child of this very process — and it was
    # the same process for every tick (one worker, not one per batch).
    recorded = stamps(manifest_run, store)
    assert len(recorded) == 3  # t = 0.0, 0.1, 0.2
    worker_pids = {int(stamp["pid"]) for stamp in recorded}
    assert len(worker_pids) == 1
    assert worker_pids != {os.getpid()}
    assert {int(stamp["ppid"]) for stamp in recorded} == {os.getpid()}
    # The platform holds the state between batches, so it survives ticks although the plugin
    # object is whatever process it lives in.
    assert [int(stamp["ticks"]) for stamp in recorded] == [1, 2, 3]
    assert manifest_run.metrics_summary.control_decisions_count == 3
    assert manifest_run.metrics_summary.control_fallback_count == 0


def test_an_isolated_and_an_in_process_plugin_produce_the_same_run(
    store: SqliteArtifactStore,
) -> None:
    """Isolation changes where a policy runs, never what it decides or what the engine computes."""
    from .worker_plugins import PerTargetCounterPolicy

    isolated_manifest = isolated(
        "PerTargetCounterPolicy", execution_mode=ControlExecutionMode.PER_TARGET
    )
    local_manifest = isolated_manifest.model_copy(
        update={"isolation": ExecutionIsolation.IN_PROCESS}
    )

    _, _, isolated_run = driven(store, isolated_manifest)
    _, _, local_run = driven(
        store,
        local_manifest,
        plugins={(local_manifest.plugin_id, "1.0.0"): PerTargetCounterPolicy()},
    )

    assert isolated_run.metrics_summary == local_run.metrics_summary
    assert (
        isolated_run.artifact_checksums["packet_trace"]
        == local_run.artifact_checksums["packet_trace"]
    )
    # The decision records agree on everything but the process id the plugin reported.
    assert ticks_of(isolated_run, store) == ticks_of(local_run, store)


def test_numpy_scalars_from_a_worker_arrive_as_plain_json_values(
    store: SqliteArtifactStore,
) -> None:
    manifest = isolated("NumpyPolicy", writes_knobs=(TX_POWER, "radio.mcs"))

    _, _, manifest_run = driven(store, manifest)

    entry = read_control_log(manifest_run, store)[0]
    writes = [action.knob_writes for action in entry.actions if action.target_id == "iface:a:rf0"]
    assert writes == [{"radio.mcs": 3, "radio.tx_power_dbm": 20.5}]
    assert [
        (type(value), value)
        for action in entry.actions
        if action.target_id == "iface:a:rf0"
        for value in action.knob_writes.values()
    ] == [
        (int, 3),
        (float, 20.5),
    ]
    applied = events_of(manifest_run, store, "knob_commit_applied")
    assert {(event.payload["knob_id"], event.payload["value"]) for event in applied} == {
        (TX_POWER, 20.5),
        ("radio.mcs", 3),
    }


def test_close_reaps_the_worker_process_and_leaves_no_zombie(store: SqliteArtifactStore) -> None:
    manifest = isolated("WorkerInfoPolicy")

    # The runner closes the hook when the run ends; the worker must have been reaped by then.
    bridge, _, manifest_run = driven(store, manifest)
    label = f"{manifest.plugin_id}@{manifest.version}"
    assert bridge.worker_pids[label] is None
    for worker_pid in {int(stamp["pid"]) for stamp in stamps(manifest_run, store)}:
        with pytest.raises(ProcessLookupError):
            os.kill(worker_pid, 0)  # a zombie would still answer; a reaped process does not exist


def test_the_worker_reports_its_own_process_id_in_its_handshake(store: SqliteArtifactStore) -> None:
    from .worker_plugins import WorkerInfoPolicy  # noqa: F401 - the entrypoint must be importable

    worker = SubprocessPluginWorker(f"{PLUGINS}:WorkerInfoPolicy")
    try:
        worker.start()
        assert worker.pid is not None and worker.pid != os.getpid()
        assert worker.alive
    finally:
        worker.close()
    assert worker.pid is None and not worker.alive
    worker.close()  # idempotent


def test_plugin_output_on_stdout_cannot_corrupt_the_protocol(store: SqliteArtifactStore) -> None:
    manifest = isolated("ChattyPolicy")

    bridge, _, manifest_run = driven(store, manifest, duration_s=0.15)

    assert manifest_run.metrics_summary.control_fallback_count == 0
    assert len(bridge.replay_entries()) == 2
    assert bridge.fallbacks == ()


# --------------------------------------------------------------------------
# Timeout and crash fallback behind the process boundary
# --------------------------------------------------------------------------


def test_a_hanging_worker_times_out_falls_back_and_is_replaced_by_a_fresh_process(
    store: SqliteArtifactStore,
) -> None:
    from .worker_plugins import HangingPolicy

    manifest = isolated("HangingPolicy", writes_knobs=(TX_POWER,), timeout_ms=150)
    key = (manifest.plugin_id, manifest.version)
    label = f"{key[0]}@{key[1]}"

    bridge, _, manifest_run = driven(store, manifest, plugins={key: HangingPolicy()})

    label_starts = bridge.worker_starts[label]
    # One process per tick: every hang cost its worker, and the next tick got a fresh one.
    assert label_starts == 3
    assert manifest_run.metrics_summary.control_fallback_count == 3
    assert manifest_run.runner_state is RunnerState.SUCCEEDED
    log = read_control_log(manifest_run, store)
    assert [(entry.fallback_triggered, entry.fallback_reason) for entry in log] == [
        (True, "CONTROL_TIMEOUT_FALLBACK")  # the frozen control-fallback code
    ] * 3
    # The plugin's own fallback ran in the runner process, where a copy of it was registered.
    assert all(
        entry.actions and all(action.reason == "safe hold" for action in entry.actions)
        for entry in log
    )
    assert [item.kind.value for item in bridge.fallbacks] == ["timeout"] * 3
    assert all(item.held is False for item in bridge.fallbacks)


def test_a_plugin_that_raises_in_its_worker_gets_its_own_fallback_from_that_worker(
    store: SqliteArtifactStore,
) -> None:
    """No in-process copy of the plugin exists here: the fallback is answered inside the worker."""
    manifest = isolated("CrashingPolicy", writes_knobs=(TX_POWER,))
    key = (manifest.plugin_id, manifest.version)
    label = f"{key[0]}@{key[1]}"

    bridge, _, manifest_run = driven(store, manifest)

    assert manifest_run.metrics_summary.control_fallback_count == 3
    log = read_control_log(manifest_run, store)
    for entry in log:
        assert entry.fallback_triggered
        assert [
            (action.target_id, action.knob_writes, action.reason) for action in entry.actions
        ] == [
            ("iface:a:rf0", {TX_POWER: 5.0}, "fallback where it crashed"),
            ("iface:b:rf0", {TX_POWER: 5.0}, "fallback where it crashed"),
        ]
    assert [item.kind.value for item in bridge.fallbacks] == ["plugin_error"] * 3
    # A Python-level exception leaves a healthy process behind: it is reused, not relaunched.
    assert bridge.worker_starts[label] == 1


def test_a_worker_that_dies_mid_run_is_replaced_and_the_batch_falls_back(
    store: SqliteArtifactStore,
) -> None:
    """``os._exit`` from inside a batch: the process is simply gone, as after a segfault."""
    manifest = isolated("DyingPolicy")

    bridge, _, manifest_run = driven(store, manifest)

    label = f"{manifest.plugin_id}@{manifest.version}"
    assert bridge.worker_starts[label] == 3  # every tick needed a fresh process
    assert manifest_run.metrics_summary.control_fallback_count == 3
    assert manifest_run.runner_state is RunnerState.SUCCEEDED
    assert [item.kind.value for item in bridge.fallbacks] == ["worker_crashed"] * 3
    # No copy of the plugin exists in the runner and the worker that hosted it is dead, so the
    # platform's own safe hold stood in: every knob stayed where it was.
    assert all(item.held for item in bridge.fallbacks)
    assert events_of(manifest_run, store, "knob_commit_scheduled") == []


# --------------------------------------------------------------------------
# The worker seam on its own
# --------------------------------------------------------------------------


def hand_request(cls: str = "WorkerInfoPolicy", **overrides: Any) -> TickBatchRequest:
    fields: dict[str, Any] = {
        "request_id": "probe-1",
        "run_id": "run-probe",
        "instance_id": "probe",
        "plugin_id": f"ipc.{cls}",
        "plugin_version": "1.0.0",
        "stage_name": "spectrum_control",
        "execution_mode": "centralized",
        "sim_time_s": 0.0,
        "target_views": {"iface:a:rf0": SimViewSnapshot(sim_time_s=0.0, target_id="iface:a:rf0")},
        "target_rng_seeds": {"central": 7},
    }
    fields.update(overrides)
    return TickBatchRequest(**fields)


def test_submit_exchanges_a_tick_batch_request_and_response_over_the_pipes() -> None:
    worker = SubprocessPluginWorker(f"{PLUGINS}:WorkerInfoPolicy")
    try:
        response = worker.submit(hand_request(), timeout_s=5.0)

        assert isinstance(response, TickBatchResponse)
        assert response.request_id == "probe-1"
        (action,) = response.actions_by_target.values()
        assert action.target_id == "iface:a:rf0"
        assert dict(
            zip(action.reason.split(";")[::2], action.reason.split(";")[1::2], strict=True)
        )["pid"] == str(worker.pid)
        assert response.updated_states_by_target == {"central": {"ticks": 1, "pid": worker.pid}}
        second = worker.submit(hand_request(request_id="probe-2"), timeout_s=5.0)
        assert second.request_id == "probe-2"
        assert second.updated_states_by_target == {"central": {"ticks": 1, "pid": worker.pid}}
    finally:
        worker.close()


def test_a_request_that_exceeds_its_budget_times_out_and_its_worker_is_killed() -> None:
    worker = SubprocessPluginWorker(f"{PLUGINS}:HangingPolicy")
    try:
        with pytest.raises(ControlTimeoutError) as exc_info:
            worker.submit(hand_request("HangingPolicy"), timeout_s=0.05)
        assert exc_info.value.http_status == 504
        assert worker.alive is False  # the hung process was killed, not left behind
        assert worker.pid is None
        # The seam is reusable: the next request gets a fresh process with a new pid.
        first_pid = worker.pid
        worker.start()
        assert worker.alive and worker.pid not in (None, first_pid)
    finally:
        worker.close()


def test_a_program_that_exits_before_the_handshake_is_a_start_failure(tmp_path: Path) -> None:
    impostor = tmp_path / "not-a-worker.sh"
    impostor.write_text("#!/bin/sh\nexit 7\n", encoding="utf-8")
    impostor.chmod(0o755)
    worker = SubprocessPluginWorker(f"{PLUGINS}:WorkerInfoPolicy", python_executable=str(impostor))
    try:
        with pytest.raises(PluginWorkerError) as exc_info:
            worker.start()
        assert exc_info.value.details["reason"] == "start_failed"
        assert exc_info.value.details["exit_code"] == 7
        assert not worker.alive and worker.pid is None
    finally:
        worker.close()


def test_an_entrypoint_that_cannot_be_loaded_is_reported_at_start() -> None:
    worker = SubprocessPluginWorker("no.such.module:Policy")
    try:
        with pytest.raises(PluginWorkerError) as exc_info:
            worker.start()
        assert exc_info.value.details["reason"] == "load_failed"
        assert not worker.alive
    finally:
        worker.close()


def test_an_unloadable_entrypoint_is_a_resource_not_found_for_the_bridge(
    store: SqliteArtifactStore,
) -> None:
    from wsim.contracts import ResourceNotFoundError

    manifest = isolated("NoSuchPolicy")
    builder = plain_link(duration_s=0.1).with_control(
        "ghost", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)

    with pytest.raises(ResourceNotFoundError, match="NoSuchPolicy"):
        TickBatchedControlBridge(plan, registry(manifest))


def test_the_worker_module_entry_point_exits_non_zero_for_a_bad_entrypoint() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-P",
            "-m",
            "wsim.runtime.control_bridge",
            "--entrypoint",
            "no.such.module:Policy",
        ],
        capture_output=True,
        text=True,
        check=False,
        shell=False,
    )

    assert completed.returncode == 2
    lines = completed.stdout.splitlines()
    assert len(lines) == 1  # the protocol channel carries protocol envelopes, nothing else
    report = json.loads(lines[0])
    assert report["type"] == "error" and report["stage"] == "load"
    assert report["error_code"] == "RESOURCE_NOT_FOUND"
    assert "no.such.module" in report["error"]


def test_fallback_reason_is_the_frozen_control_fallback_code() -> None:
    assert FailureReasonCode.CONTROL_TIMEOUT_FALLBACK.value == "CONTROL_TIMEOUT_FALLBACK"
