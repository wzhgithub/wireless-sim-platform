"""The C++20 engine core, built and run with nothing but a host compiler.

``WSIM_WITH_NS3=OFF`` is the configuration every host can build: the sources under
``engine/src`` compile as plain C++20 without ns-3 or any third-party library. These tests build
them that way (see ``conftest.py``), run the engine's own C++ self-tests, and drive the
resulting ``wsim_engine`` binary through its command line.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from wsim.contracts import BuildPlan, MaterializedIrArtifact, canonical_json_bytes
from wsim.engine_ns3 import load_bundled_capability_manifest
from wsim.engine_ns3.backend import IR_MAP_FILE_NAME
from wsim.engine_ns3.results import RESULT_FORMAT, load_run_output
from wsim.engine_ns3.workspace import IR_MAP_FORMAT, RunWorkspace

from . import support
from .conftest import summary_of

SEED = 42

# What the C++ self-tests must cover: at least these behaviours, by test name.
REQUIRED_SELF_TESTS = (
    "canonical_json_uses_the_python_float_spelling",
    "sha256_matches_the_published_vectors",
    "stream_seeds_follow_the_platform_sha256_rule",
    "a_new_primitive_needs_only_a_registration",
    "layout_check_reports_every_way_a_file_can_drift",
    "per_table_interpolates_and_honours_the_out_of_range_policy",
    "interference_coupling_needs_no_logical_link",
    "lowering_the_in_threshold_adds_distant_couplings",
    "logical_links_route_over_the_fewest_hops",
    "mac_gates_reject_before_the_phy_stages_run",
    "measured_loss_trace_is_the_only_loss_authority",
    "measured_sinr_takes_dpsd_only_with_reference_power",
    "relays_carry_packets_end_to_end_with_lineage",
    "stepping_in_pieces_matches_one_pass",
    "a_jammer_outside_the_logical_graph_still_jams",
    "a_knob_waits_for_the_transmission_in_progress",
    "a_frame_aligned_knob_waits_for_the_frame_boundary",
    "commits_that_break_the_manifest_are_refused",
    "canonical_target_ids_have_four_levels",
)


def run_engine(engine: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(engine), *arguments], capture_output=True, text=True, check=False)


def error_of(completed: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    document = json.loads(completed.stderr)
    assert isinstance(document, dict)
    error = document["error"]
    assert isinstance(error, dict)
    return error


def write_plan(plan: BuildPlan, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(canonical_json_bytes(plan))
    return path


def run_batch(engine: Path, plan: BuildPlan, directory: Path, seed: int = SEED) -> Path:
    """Run `plan` to completion; return the directory the result was written to."""
    out_dir = directory / f"out-{seed}"
    completed = run_engine(
        engine,
        "--run",
        "--plan",
        str(write_plan(plan, directory / "build_plan.json")),
        "--seed",
        str(seed),
        "--out-dir",
        str(out_dir),
    )
    assert completed.returncode == 0, completed.stderr
    return out_dir


# --------------------------------------------------------------------------
# the engine's own C++ self-tests
# --------------------------------------------------------------------------


def test_engine_self_tests_pass(engine_tests: Path) -> None:
    completed = subprocess.run([str(engine_tests)], capture_output=True, text=True, check=False)
    tests, failures = summary_of(completed.stdout)
    assert failures == 0, completed.stdout[-3000:]
    assert completed.returncode == 0
    assert tests >= len(REQUIRED_SELF_TESTS)


def test_engine_self_tests_cover_every_module(engine_tests: Path) -> None:
    passed = {
        line.split()[1]
        for line in subprocess.run(
            [str(engine_tests)], capture_output=True, text=True, check=True
        ).stdout.splitlines()
        if line.startswith("[ok]")
    }
    assert passed >= set(REQUIRED_SELF_TESTS)


# --------------------------------------------------------------------------
# the command line
# --------------------------------------------------------------------------


def test_engine_documents_its_command_line(compiled_engine: Path) -> None:
    completed = run_engine(compiled_engine, "--help")
    assert completed.returncode == 0
    for action in ("--export-manifest", "--run", "--ir-dir", "--serve", "--seed", "--version"):
        assert action in completed.stdout


def test_engine_rejects_a_malformed_command_line(compiled_engine: Path) -> None:
    unknown = run_engine(compiled_engine, "--no-such-option")
    assert unknown.returncode == 2
    assert "--help" in unknown.stderr
    incomplete = run_engine(compiled_engine, "--run")
    assert incomplete.returncode == 2
    two_actions = run_engine(compiled_engine, "--version", "--help")
    assert two_actions.returncode == 2
    bad_seed = run_engine(compiled_engine, "--run", "--plan", "p", "--seed", "x", "--out-dir", "o")
    assert bad_seed.returncode == 2


# --------------------------------------------------------------------------
# --run: a deterministic, valid result
# --------------------------------------------------------------------------


def test_run_is_deterministic_and_valid(compiled_engine: Path, tmp_path: Path) -> None:
    plan = support.compiled_plan()
    first = run_batch(compiled_engine, plan, tmp_path)
    again = run_batch(compiled_engine, plan, tmp_path)
    other = run_batch(compiled_engine, plan, tmp_path, seed=SEED + 1)

    result = (first / "run_result.json").read_bytes()
    assert result == (again / "run_result.json").read_bytes()  # same plan, same seed
    assert result != (other / "run_result.json").read_bytes()  # another seed: CRC draws differ

    output = load_run_output(
        first / "run_result.json",
        out_dir=first,
        build_plan_digest=plan.build_plan_digest,
        seed=SEED,
        control_decisions=0,
    )
    metrics = output.metrics_summary
    assert metrics.total_e2e_packets_sent == 10  # 50 pps over 0.2 s
    assert metrics.total_e2e_packets_delivered == 10
    assert metrics.total_hop_transmissions == 20  # a -> b -> c
    assert metrics.total_hop_successes == 20
    assert metrics.failure_reason_counts == {}
    assert metrics.mean_sinr_db is not None and metrics.mean_sinr_db > 20.0
    assert metrics.interference_edges_evaluated == 6  # every ordered pair of 3 nodes
    assert output.termination_reason == "completed"
    assert len(output.packet_records) == 20
    # Each packet is relayed once (hop 0, then hop 1) and counts as delivered on its last hop only.
    endings: dict[str, list[tuple[int, bool]]] = {}
    for record in output.packet_records:
        endings.setdefault(record.lineage.flow_packet_id, []).append(
            (record.lineage.hop_id, record.delivered_e2e)
        )
    assert len(endings) == 10
    assert all(hops == [(0, False), (1, True)] for hops in endings.values())


def test_result_names_the_run_and_the_engine_that_produced_it(
    compiled_engine: Path, tmp_path: Path
) -> None:
    plan = support.compiled_plan()
    out_dir = run_batch(compiled_engine, plan, tmp_path)
    document = json.loads((out_dir / "run_result.json").read_text(encoding="utf-8"))
    assert document["format"] == RESULT_FORMAT
    assert document["build_plan_digest"] == plan.build_plan_digest
    assert document["seed"] == SEED
    assert document["termination_reason"] == "completed"
    assert document["packet_trace"] is None
    engine = document["engine"]
    assert engine["engine_capability_api"] == "1.0.0"
    assert engine["ns3_baseline_id"] == "ns3-3.43-wsim-1"
    # A host build must say what it is: its results are not ns-3's.
    assert engine["runtime"] == "standalone-scaffold"
    assert any("ns-3 is not linked" in warning for warning in document["warnings"])


def test_engine_refuses_a_plan_edited_after_compilation(
    compiled_engine: Path, tmp_path: Path
) -> None:
    plan_path = write_plan(support.compiled_plan(), tmp_path / "build_plan.json")
    document = json.loads(plan_path.read_text(encoding="utf-8"))
    document["expanded_scenario"]["duration_s"] = 99.0
    plan_path.write_text(json.dumps(document), encoding="utf-8")
    completed = run_engine(
        compiled_engine,
        "--run",
        "--plan",
        str(plan_path),
        "--seed",
        str(SEED),
        "--out-dir",
        str(tmp_path / "out"),
    )
    assert completed.returncode == 1
    error = error_of(completed)
    assert error["code"] == "ENGINE_VALIDATION_ERROR"
    assert "build_plan_digest mismatch" in error["message"]
    assert not (tmp_path / "out" / "run_result.json").exists()


@pytest.mark.parametrize(
    ("content", "reported"),
    [
        ("{not json", "is not valid JSON"),
        (json.dumps({"something": "else"}), "not a BuildPlan"),
        (None, "cannot open"),
    ],
    ids=["not json", "not a plan", "no file"],
)
def test_engine_reports_an_unusable_plan(
    compiled_engine: Path, tmp_path: Path, content: str | None, reported: str
) -> None:
    plan_path = tmp_path / "build_plan.json"
    if content is not None:
        plan_path.write_text(content, encoding="utf-8")
    completed = run_engine(
        compiled_engine,
        "--run",
        "--plan",
        str(plan_path),
        "--seed",
        str(SEED),
        "--out-dir",
        str(tmp_path / "out"),
    )
    assert completed.returncode == 1
    error = error_of(completed)
    assert error["code"] == "ENGINE_VALIDATION_ERROR"
    assert reported in error["message"]


# --------------------------------------------------------------------------
# Materialized IR: the run directory the adapter writes
# --------------------------------------------------------------------------


def per_table_workspace(
    plan: BuildPlan,
    artifact: MaterializedIrArtifact,
    ir_path: Path,
    directory: Path,
    *,
    mirror: bool,
) -> RunWorkspace:
    return RunWorkspace.create(
        plan,
        {artifact.ir_id: ir_path},
        supported_ir_versions=dict(load_bundled_capability_manifest().supported_ir_versions),
        mirror_ir=mirror,
        root=directory,
    )


def test_engine_adjudicates_with_a_per_table_from_the_ir_directory(
    compiled_engine: Path, tmp_path: Path
) -> None:
    artifact, ir_path = support.per_table(tmp_path / "store")
    plan = support.with_per_table(support.compiled_plan(), artifact)
    workspace = per_table_workspace(plan, artifact, ir_path, tmp_path, mirror=True)

    # Without the table the engine uses its built-in curve; with it, the table's top row (PER 0).
    without_table = json.loads(
        (
            run_batch(compiled_engine, support.compiled_plan(), tmp_path / "plain")
            / "run_result.json"
        ).read_text()
    )

    assert all(0.0 < record["per"] < 1.0 for record in without_table["packet_records"])

    completed = run_engine(
        compiled_engine,
        "--run",
        "--plan",
        str(workspace.plan_path),
        "--ir-dir",
        str(workspace.ir_dir),
        "--seed",
        str(SEED),
        "--out-dir",
        str(workspace.out_dir),
    )
    assert completed.returncode == 0, completed.stderr
    bound = json.loads(workspace.result_path.read_text(encoding="utf-8"))
    assert [record["per"] for record in bound["packet_records"]] == [0.0] * 20
    assert bound["build_plan_digest"] == plan.build_plan_digest

    # The run directory holds exactly the contract: the plan, the IR and its map, the mirror.
    assert sorted(path.name for path in workspace.root.iterdir()) == ["ir", "out", "plan"]
    assert sorted(path.name for path in workspace.ir_dir.iterdir()) == [
        "0000.jsonl",
        "0000.parquet",
        IR_MAP_FILE_NAME,
    ]
    ir_map = json.loads(workspace.ir_map_path.read_text(encoding="utf-8"))
    assert ir_map["format"] == IR_MAP_FORMAT
    assert ir_map["ir"] == [
        {
            "ir_id": artifact.ir_id,
            "kind": "per_lookup_table",
            "ir_schema_version": "1.0",
            "artifact_sha256": artifact.artifact_sha256,
            "path": "0000.parquet",
            "portable_path": "0000.jsonl",
        }
    ]
    # The mirror is the same rows as the Parquet file, and the Parquet file is the original bytes.
    assert (workspace.ir_dir / "0000.parquet").read_bytes() == ir_path.read_bytes()
    header = json.loads(
        (workspace.ir_dir / "0000.jsonl").read_text(encoding="utf-8").splitlines()[0]
    )
    assert header == {
        "format": "wsim-materialized-ir-jsonl/1",
        "ir_kind": "per_lookup_table",
        "ir_schema_version": "1.0",
        "columns": ["mcs", "snr_db", "per"],
    }


def test_engine_refuses_an_ir_that_does_not_match_its_digest(
    compiled_engine: Path, tmp_path: Path
) -> None:
    artifact, ir_path = support.per_table(tmp_path / "store")
    plan = support.with_per_table(support.compiled_plan(), artifact)
    workspace = per_table_workspace(plan, artifact, ir_path, tmp_path, mirror=True)
    shipped = workspace.ir_dir / "0000.parquet"
    shipped.write_bytes(shipped.read_bytes()[:-8] + b"\x00" * 8)  # a truncated, patched file
    completed = run_engine(
        compiled_engine,
        "--run",
        "--plan",
        str(workspace.plan_path),
        "--ir-dir",
        str(workspace.ir_dir),
        "--seed",
        str(SEED),
        "--out-dir",
        str(workspace.out_dir),
    )
    assert completed.returncode == 1
    error = error_of(completed)
    assert error["code"] == "ENGINE_VALIDATION_ERROR"
    assert "does not match its declared sha256" in error["message"]
    assert error["details"]["ir_id"] == artifact.ir_id


def test_engine_without_a_parquet_reader_needs_the_mirror(
    compiled_engine: Path, tmp_path: Path
) -> None:
    version = json.loads(run_engine(compiled_engine, "--version").stdout)
    if version["parquet_ir"]:
        pytest.skip("this engine build reads Parquet natively")
    artifact, ir_path = support.per_table(tmp_path / "store")
    plan = support.with_per_table(support.compiled_plan(), artifact)
    workspace = per_table_workspace(plan, artifact, ir_path, tmp_path, mirror=False)
    completed = run_engine(
        compiled_engine,
        "--run",
        "--plan",
        str(workspace.plan_path),
        "--ir-dir",
        str(workspace.ir_dir),
        "--seed",
        str(SEED),
        "--out-dir",
        str(workspace.out_dir),
    )
    assert completed.returncode == 1
    error = error_of(completed)
    assert error["code"] == "ENGINE_UNSUPPORTED"
    assert "no Parquet reader" in error["message"]
    assert error["details"]["ir_id"] == artifact.ir_id


def test_engine_refuses_a_mirror_that_breaks_the_format(
    compiled_engine: Path, tmp_path: Path
) -> None:
    artifact, ir_path = support.per_table(tmp_path / "store")
    plan = support.with_per_table(support.compiled_plan(), artifact)
    workspace = per_table_workspace(plan, artifact, ir_path, tmp_path, mirror=True)
    mirror = workspace.ir_dir / "0000.jsonl"
    header, *rows = mirror.read_text(encoding="utf-8").splitlines()
    # A column that is not part of the per_lookup_table format.
    mirror.write_text(
        "\n".join(
            [
                json.dumps(
                    {**json.loads(header), "columns": [*json.loads(header)["columns"], "bler"]}
                ),
                *[json.dumps({**json.loads(row), "bler": 0.5}) for row in rows],
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    completed = run_engine(
        compiled_engine,
        "--run",
        "--plan",
        str(workspace.plan_path),
        "--ir-dir",
        str(workspace.ir_dir),
        "--seed",
        str(SEED),
        "--out-dir",
        str(workspace.out_dir),
    )
    assert completed.returncode == 1
    error = error_of(completed)
    assert error["code"] == "ENGINE_VALIDATION_ERROR"
    assert "break the per_lookup_table format" in error["message"]
    assert "unknown column 'bler'" in error["message"]
