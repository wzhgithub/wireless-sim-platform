"""What an engine reports is never trusted, and a refusal always ends the run.

These tests give the engine outputs that are almost right: a trace in the canonical form whose
content the platform cannot hold, a number too large for a double, a checkpoint that is a link to
a file outside the run's directory. Each must be refused as the engine's fault (500), and each
refusal must leave no engine process and no run directory behind.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from wsim.contracts import EngineExecutionError
from wsim.engine_lena import LenaBackendConfig, LenaContainerEngineAdapter
from wsim.store.parquet import write_canonical_parquet

from .conftest import StubRig, process_is_gone
from .support import NODE_A, publish_outputs, single_link_plan

SEED = 42
NODE = f"node:{NODE_A}"
CHECKPOINT_FORMAT = "wsim-lena-checkpoint/1"


@contextmanager
def adapter(config: LenaBackendConfig) -> Iterator[LenaContainerEngineAdapter]:
    """An adapter that is closed when the test ends, however it ends."""
    engine = LenaContainerEngineAdapter(config)
    try:
        yield engine
    finally:
        engine.close()


def publish(stub: StubRig) -> None:
    """Publish a faithful run's files, for a test to then make one of them hostile."""
    publish_outputs(stub.outputs, single_link_plan(), SEED)


def retouch(path: Path, **columns: list[Any]) -> None:
    """Rewrite columns of a canonical trace file in place, keeping its canonical form."""
    table = pq.read_table(path)
    metadata = {
        key.decode(): value.decode() for key, value in (pq.read_schema(path).metadata or {}).items()
    }
    for name, values in columns.items():
        index = table.schema.get_field_index(name)
        field = table.schema.field(index)
        table = table.set_column(index, field, pa.array(values, type=field.type))
    write_canonical_parquet(table, path, metadata=metadata)


def wait_until_gone(pids: set[int], timeout_s: float = 10.0) -> bool:
    """Whether every process in ``pids`` has stopped existing within ``timeout_s``."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline and not all(process_is_gone(pid) for pid in pids):
        time.sleep(0.05)
    return all(process_is_gone(pid) for pid in pids)


def assert_run_ended(
    stub: StubRig, engine: LenaContainerEngineAdapter, run_directory: Path
) -> None:
    """The adapter is closed, its run directory is gone and no engine process is left."""
    assert engine.state == "closed"
    assert engine.workspace is None
    assert not run_directory.exists()
    assert wait_until_gone(stub.pids())


# ---------------------------------------------------------------------------
# A trace in the canonical form whose content the platform cannot hold
# ---------------------------------------------------------------------------


def test_a_packet_whose_failure_reason_is_not_one_of_the_platform_s_is_the_engine_s_fault(
    stub: StubRig, work_dir: Path
) -> None:
    publish(stub)
    # Six packets were published, and every second one was lost and names a failure reason.
    reasons = [
        "NOT_A_PLATFORM_REASON" if lost else None for lost in (False, True) for _ in range(3)
    ]
    retouch(stub.outputs / "packet_trace.parquet", failure_reason=reasons)
    engine = LenaContainerEngineAdapter(stub.config())
    try:
        engine.prepare(single_link_plan(), {}, SEED)
        run_directory = engine.workspace.root if engine.workspace else None

        with pytest.raises(EngineExecutionError) as bad:
            engine.collect_results()

        assert bad.value.http_status == 500
        assert bad.value.details["reason"] == "invalid_engine_output"
    finally:
        engine.close()
    assert run_directory is not None
    assert_run_ended(stub, engine, run_directory)


@pytest.mark.parametrize(
    ("payloads", "violation"),
    [
        (["not json at all", "{}"], "not_json"),
        (['{"ratio": NaN}', "{}"], "not_a_finite_number"),
        (['{"ratio": 1e999}', "{}"], "not_a_finite_number"),
        (["[1, 2]", "{}"], "not_an_object"),
        (['"a string"', "{}"], "not_an_object"),
        (["null", "{}"], "not_an_object"),
    ],
)
def test_an_event_whose_payload_is_not_a_json_object_of_finite_numbers_is_the_engine_s_fault(
    stub: StubRig, work_dir: Path, payloads: list[str], violation: str
) -> None:
    publish(stub)
    retouch(stub.outputs / "event_trace.parquet", payload_json=payloads)
    engine = LenaContainerEngineAdapter(stub.config())
    try:
        engine.prepare(single_link_plan(), {}, SEED)
        run_directory = engine.workspace.root if engine.workspace else None

        with pytest.raises(EngineExecutionError) as bad:
            engine.collect_results()

        assert bad.value.details["reason"] == "invalid_engine_output"
        assert bad.value.details["violation"] == violation
    finally:
        engine.close()
    assert run_directory is not None
    assert_run_ended(stub, engine, run_directory)


@pytest.mark.parametrize(
    ("file", "column", "values"),
    [
        ("packet_trace.parquet", "rx_power_dbm", [-70.0] * 5 + [math.inf]),
        ("packet_trace.parquet", "effective_sinr_db", [25.0] * 5 + [-math.inf]),
        ("packet_trace.parquet", "sim_time_s", [0.1, 0.2, 0.3, 0.4, 0.5, math.nan]),
        ("event_trace.parquet", "sim_time_s", [0.5, math.inf]),
    ],
)
def test_a_trace_holding_a_number_that_is_not_finite_is_the_engine_s_fault(
    stub: StubRig, work_dir: Path, file: str, column: str, values: list[Any]
) -> None:
    publish(stub)
    retouch(stub.outputs / file, **{column: values})
    engine = LenaContainerEngineAdapter(stub.config())
    try:
        engine.prepare(single_link_plan(), {}, SEED)
        run_directory = engine.workspace.root if engine.workspace else None

        with pytest.raises(EngineExecutionError) as bad:
            engine.collect_results()

        assert bad.value.details["reason"] == "invalid_engine_output"
        assert bad.value.details["column"] == column
    finally:
        engine.close()
    assert run_directory is not None
    assert_run_ended(stub, engine, run_directory)


# ---------------------------------------------------------------------------
# A number too large for a double
# ---------------------------------------------------------------------------


def rewrite_summary(stub: StubRig, old: str, new: str) -> None:
    """Publish a run whose summary says what no JSON writer would produce."""
    publish(stub)
    summary = stub.outputs / "summary.json"
    document = summary.read_text(encoding="utf-8")
    assert old in document
    summary.write_text(document.replace(old, new, 1), encoding="utf-8")


def test_a_summary_holding_a_number_too_large_for_a_double_is_the_engine_s_fault(
    stub: StubRig, work_dir: Path
) -> None:
    rewrite_summary(stub, '"sim_time_s": 2.0', '"sim_time_s": 1e999')
    engine = LenaContainerEngineAdapter(stub.config())
    try:
        engine.prepare(single_link_plan(), {}, SEED)
        run_directory = engine.workspace.root if engine.workspace else None

        with pytest.raises(EngineExecutionError) as too_large:
            engine.collect_results()

        assert too_large.value.details["reason"] == "invalid_engine_output"
        assert too_large.value.details["path"] == "summary.json"
    finally:
        engine.close()
    assert run_directory is not None
    assert_run_ended(stub, engine, run_directory)


VIEW_TOO_LARGE = (
    '{"req_id": {req_id}, "ok": true, "views": {"'
    + NODE
    + '": {"sim_time_s": 1e999, "target_id": "'
    + NODE
    + '", "node_metrics": {"sinr_db": 1e999}, "interface_state": {}, "queue_depth": 0,'
    ' "active_neighbors": [], "extra": {}}}}'
)


def test_a_view_holding_a_number_too_large_for_a_double_is_the_engine_s_fault(
    stub: StubRig, work_dir: Path
) -> None:
    stub.set_faults(
        {"on": "snapshot", "after": True, "action": "raw_frame", "text": VIEW_TOO_LARGE}
    )
    engine = LenaContainerEngineAdapter(stub.config())
    try:
        engine.prepare(single_link_plan(), {}, SEED)
        run_directory = engine.workspace.root if engine.workspace else None

        with pytest.raises(EngineExecutionError) as too_large:
            engine.snapshot_views([NODE])

        assert too_large.value.http_status == 500
    finally:
        engine.close()
    assert run_directory is not None
    assert_run_ended(stub, engine, run_directory)


def test_a_progress_frame_holding_a_number_too_large_for_a_double_is_the_engine_s_fault(
    stub: StubRig, work_dir: Path
) -> None:
    stub.set_faults(
        {
            "on": "step_until",
            "action": "raw_frame",
            "text": '{"event": "progress", "sim_time_s": 1e999, "packets": 1}',
        }
    )
    seen: list[float] = []
    engine = LenaContainerEngineAdapter(
        stub.config(), on_progress=lambda frame: seen.append(frame["sim_time_s"])
    )
    try:
        engine.prepare(single_link_plan(), {}, SEED)
        run_directory = engine.workspace.root if engine.workspace else None

        with pytest.raises(EngineExecutionError) as too_large:
            engine.step_until(1.0)

        assert too_large.value.http_status == 500
        assert seen == []  # nothing that is not a finite number reaches the caller
    finally:
        engine.close()
    assert run_directory is not None
    assert_run_ended(stub, engine, run_directory)


def test_a_checkpoint_holding_a_number_too_large_for_a_double_is_the_engine_s_fault(
    stub: StubRig, work_dir: Path
) -> None:
    stub.set_faults(
        {
            "on": "checkpoint",
            "action": "raw_checkpoint",
            "text": f'{{"format": "{CHECKPOINT_FORMAT}", "sim_time_s": 1e999, "state": {{}}}}',
            "sim_time_s": 1.0,
        }
    )
    taken = stub.directory / "taken.json"
    engine = LenaContainerEngineAdapter(stub.config())
    try:
        engine.prepare(single_link_plan(), {}, SEED)
        run_directory = engine.workspace.root if engine.workspace else None

        with pytest.raises(EngineExecutionError) as too_large:
            engine.save_checkpoint(taken)

        assert too_large.value.details["reason"] == "invalid_engine_output"
        assert not taken.exists()
    finally:
        engine.close()
    assert run_directory is not None
    assert_run_ended(stub, engine, run_directory)


# ---------------------------------------------------------------------------
# A checkpoint that leads outside the output directory
# ---------------------------------------------------------------------------

OUTSIDE = "a checkpoint that belongs to someone else"


def test_a_checkpoint_that_is_a_link_to_a_file_outside_the_run_directory_is_refused(
    stub: StubRig, work_dir: Path
) -> None:
    outside = stub.directory / "elsewhere" / "checkpoint.json"
    outside.parent.mkdir(parents=True)
    outside.write_text(OUTSIDE, encoding="utf-8")
    stub.set_faults(
        {
            "on": "checkpoint",
            "after": True,
            "action": "symlink_output",
            "file": "checkpoint_out.json",
            "target": str(outside),
        }
    )
    taken = stub.directory / "taken.json"
    engine = LenaContainerEngineAdapter(stub.config())
    try:
        engine.prepare(single_link_plan(), {}, SEED)
        run_directory = engine.workspace.root if engine.workspace else None

        with pytest.raises(EngineExecutionError) as unsafe:
            engine.save_checkpoint(taken)

        assert unsafe.value.details["reason"] == "unsafe_output_path"
        assert not taken.exists()  # nothing was copied out
        assert outside.read_text(encoding="utf-8") == OUTSIDE  # and nothing was written through it
    finally:
        engine.close()
    assert run_directory is not None
    assert_run_ended(stub, engine, run_directory)


def test_a_link_left_in_the_output_directory_is_removed_before_a_checkpoint_is_taken(
    stub: StubRig, work_dir: Path
) -> None:
    """An earlier run of the same directory may have left a link where the checkpoint goes."""
    outside = stub.directory / "elsewhere" / "checkpoint.json"
    outside.parent.mkdir(parents=True)
    outside.write_text(OUTSIDE, encoding="utf-8")
    taken = stub.directory / "taken.json"
    with adapter(stub.config()) as engine:
        engine.prepare(single_link_plan(), {}, SEED)
        assert engine.workspace is not None
        (engine.workspace.out_dir / "checkpoint_out.json").symlink_to(outside)

        sim_time_s, digest = engine.save_checkpoint(taken)

        assert sim_time_s == 0.0
        assert json.loads(taken.read_text(encoding="utf-8"))["format"] == CHECKPOINT_FORMAT
        assert outside.read_text(encoding="utf-8") == OUTSIDE  # the link was not written through
        assert engine.state == "prepared"
    assert wait_until_gone(stub.pids())


def test_an_exception_no_reader_was_written_for_ends_the_run_as_well(
    stub: StubRig, work_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run ends whatever goes wrong, not only in the ways that were thought of."""

    def reader_no_one_wrote_for(*args: Any, **kwargs: Any) -> Any:
        raise ZeroDivisionError("a fault no reader was written for")

    publish(stub)
    monkeypatch.setattr("wsim.engine_lena.adapter.load_run_results", reader_no_one_wrote_for)
    engine = LenaContainerEngineAdapter(stub.config())
    try:
        engine.prepare(single_link_plan(), {}, SEED)
        run_directory = engine.workspace.root if engine.workspace else None

        with pytest.raises(EngineExecutionError) as bad:
            engine.collect_results()

        assert bad.value.http_status == 500
        assert bad.value.details["reason"] == "invalid_engine_output"
        assert bad.value.details["exception"] == "ZeroDivisionError"
    finally:
        engine.close()
    assert run_directory is not None
    assert_run_ended(stub, engine, run_directory)
