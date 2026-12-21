"""``Ns3EngineAdapter`` as a ``SimulationEngineAdapter``: the lifecycle of a run.

The happy path is exercised twice: against the executable engine stub (on every host) and
against the engine built from ``engine/src`` (where a host compiler is available). What the
adapter guarantees in between — an isolated run directory, verified Materialized IR, a plan that
matches the engine's capabilities, and a result that provably belongs to this run — is asserted
on the real process boundary in both cases.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest

from wsim.compiler import build_plan_digest_payload, compile_scenario
from wsim.contracts import (
    ArtifactIntegrityError,
    BuildPlan,
    CapabilityMismatchError,
    EngineExecutionError,
    MaterializedIrArtifact,
    MaterializedIrKind,
    ResourceNotFoundError,
    ScheduledKnobCommit,
    SchemaValidationError,
    SimulationEngineAdapter,
    WsimError,
    sha256_canonical,
)
from wsim.engine_ns3 import (
    Ns3BackendConfig,
    Ns3EngineAdapter,
    load_bundled_capability_manifest,
)
from wsim.engine_ns3.backend import IR_MAP_FILE_NAME
from wsim.engine_ns3.manifest import BUNDLED_MANIFEST_PATH
from wsim.materializer import ir_arrow_schema, write_ir_parquet

from . import support

SEED = 42
PLAN = "build_plan.json"


class Engine:
    """An engine the adapter can run: the stub everywhere, the built engine where there is one.

    A host build of ``engine/src`` has no Parquet reader, so it takes Materialized IR through
    the JSON-lines mirror; the stub accepts either.
    """

    def __init__(self, program: Path, *, portable_ir_mirror: bool) -> None:
        self.program = program
        self.backend = Ns3BackendConfig.binary(
            program, timeout_s=60.0, portable_ir_mirror=portable_ir_mirror
        )

    def adapter(self, root: Path, **overrides: Any) -> Ns3EngineAdapter:
        """An adapter for this engine whose run directories are created under `root`."""
        return Ns3EngineAdapter(
            Ns3BackendConfig.binary(
                self.program, timeout_s=60.0, workspace_root=root, **self._ir(overrides)
            )
        )

    def _ir(self, overrides: dict[str, Any]) -> dict[str, Any]:
        settings: dict[str, Any] = {"portable_ir_mirror": self.backend.portable_ir_mirror}
        settings.update(overrides)
        return settings


@pytest.fixture
def stub_engine(tmp_path: Path) -> Engine:
    """The executable engine stub. Its configuration lives in ``tmp_path/stub_config.json``."""
    return Engine(support.make_stub(tmp_path), portable_ir_mirror=False)


@pytest.fixture
def built_engine(compiled_engine: Path) -> Engine:
    """The engine built from ``engine/src``; a host build has no Parquet reader, so it needs the
    JSON-lines mirror of Materialized IR."""
    return Engine(compiled_engine, portable_ir_mirror=True)


@pytest.fixture(params=["stub", "built"])
def engine(request: pytest.FixtureRequest, stub_engine: Engine, built_engine: Engine) -> Engine:
    return stub_engine if request.param == "stub" else built_engine


def run_directory_of(adapter: Ns3EngineAdapter, root: Path) -> Path:
    workspace = adapter.workspace
    assert workspace is not None
    assert workspace.parent == root
    return workspace


def drive(adapter: Ns3EngineAdapter, plan: BuildPlan, ir_paths: dict[str, Path]) -> Any:
    """The documented lifecycle: prepare, step, read, commit, step, collect."""
    adapter.prepare(plan, ir_paths, SEED)
    adapter.step_until(0.05)
    adapter.snapshot_views(["node:b", "iface:a:rf0"])
    adapter.apply_knob_commit(support.tx_power_commit())
    adapter.step_until(0.2)
    return adapter.collect_results()


# --------------------------------------------------------------------------
# the adapter is a SimulationEngineAdapter
# --------------------------------------------------------------------------


def test_adapter_satisfies_the_frozen_engine_protocol(tmp_path: Path) -> None:
    """Every operation of ``wsim.contracts.SimulationEngineAdapter``, with the same parameters.

    The frozen protocol is not ``runtime_checkable``, so the adapter is checked structurally:
    member by member, and parameter name by parameter name (callers pass them by keyword).
    """
    adapter = Ns3EngineAdapter(Ns3BackendConfig.binary(tmp_path / "wsim_engine"))
    operations = [name for name in vars(SimulationEngineAdapter) if not name.startswith("_")]
    assert sorted(operations) == [
        "apply_knob_commit",
        "capability_manifest",
        "close",
        "collect_results",
        "engine_image_digest",
        "prepare",
        "snapshot_views",
        "step_until",
    ]
    for name in operations:
        expected = inspect.signature(getattr(SimulationEngineAdapter, name))
        actual = inspect.signature(getattr(type(adapter), name))
        assert list(actual.parameters) == list(expected.parameters), name
    assert callable(adapter.prepare)


def test_the_adapter_is_accepted_wherever_the_engine_protocol_is_expected(tmp_path: Path) -> None:
    """mypy checks this assignment for what a type checker can see.

    ``make check`` runs mypy in strict mode over the tests, so an adapter whose operation types
    or return types drifted from the frozen ``wsim.contracts.SimulationEngineAdapter``, or that
    lost an operation, fails the gate. Parameter *names* are not a type-checker concern but
    matter to callers that pass them by keyword; the test below compares them explicitly.
    """
    engine_adapter: SimulationEngineAdapter = Ns3EngineAdapter(
        Ns3BackendConfig.binary(support.make_stub(tmp_path), timeout_s=30.0)
    )
    # The same object, used through the protocol's own type.
    assert engine_adapter.capability_manifest().primitives
    assert (
        engine_adapter.engine_image_digest()
        == f"sha256:{support.sha256(tmp_path / 'wsim_engine_stub')}"
    )


def test_the_public_names_the_platform_expects_are_exported() -> None:
    import wsim.engine_ns3 as engine_ns3

    assert engine_ns3.Ns3EngineAdapter is Ns3EngineAdapter
    assert engine_ns3.Ns3BackendConfig is Ns3BackendConfig
    assert callable(engine_ns3.build_docker_run_command)
    assert callable(engine_ns3.load_bundled_capability_manifest)
    assert engine_ns3.load_bundled_capability_manifest() == load_bundled_capability_manifest()


# --------------------------------------------------------------------------
# the lifecycle
# --------------------------------------------------------------------------


def test_happy_path_through_the_whole_lifecycle(engine: Engine, tmp_path: Path) -> None:
    adapter = engine.adapter(tmp_path)
    plan = support.compiled_plan()
    output = drive(adapter, plan, {})

    assert adapter.capability_manifest().model_dump(exclude={"cpu_arch"}) == (
        load_bundled_capability_manifest().model_dump(exclude={"cpu_arch"})
    )
    metrics = output.metrics_summary
    assert metrics.total_e2e_packets_sent == 10
    assert metrics.total_e2e_packets_delivered == 10
    assert metrics.control_decisions_count == 1
    assert metrics.control_fallback_count == 0
    assert output.termination_reason == "completed"
    assert len(output.packet_records) == 20  # a -> b -> c, ten packets
    assert all(record.delivered_hop for record in output.packet_records)
    assert all(record.failure_reason is None for record in output.packet_records)
    assert {record.lineage.hop_id for record in output.packet_records} == {0, 1}
    assert output.packet_records[0].lineage.flow_id == "f"

    workspace = run_directory_of(adapter, tmp_path)
    assert workspace.is_dir()
    adapter.close()
    assert adapter.workspace is None
    assert not workspace.exists()  # the temporary run directory is removed
    assert list(tmp_path.glob("wsim-ns3-run-*")) == []


def test_prepare_writes_an_isolated_run_directory(engine: Engine, tmp_path: Path) -> None:
    from wsim.contracts import canonical_json_bytes

    adapter = engine.adapter(tmp_path)
    plan = support.compiled_plan()
    adapter.prepare(plan, {}, SEED)
    workspace = run_directory_of(adapter, tmp_path)
    assert sorted(path.name for path in workspace.iterdir()) == ["ir", "out", "plan"]
    assert (workspace / "plan" / PLAN).read_bytes() == canonical_json_bytes(plan)
    assert (workspace / "ir" / IR_MAP_FILE_NAME).exists()
    assert (workspace / "out").is_dir()
    adapter.close()


def test_two_runs_at_the_same_time_never_share_a_directory(engine: Engine, tmp_path: Path) -> None:
    first = engine.adapter(tmp_path)
    second = engine.adapter(tmp_path)
    first.prepare(support.compiled_plan(), {}, SEED)
    second.prepare(support.compiled_plan(), {}, SEED + 1)
    try:
        left, right = run_directory_of(first, tmp_path), run_directory_of(second, tmp_path)
        assert left != right
        first.step_until(0.2)
        second.step_until(0.2)
        assert first.collect_results().metrics_summary.total_e2e_packets_delivered == 10
        assert second.collect_results().metrics_summary.total_e2e_packets_delivered == 10
    finally:
        first.close()
        second.close()


def test_stepping_in_pieces_reaches_the_same_result_as_one_pass(
    engine: Engine, tmp_path: Path
) -> None:
    """Tick-batched control steps the engine many times; that must not change the outcome."""
    plan = support.compiled_plan()
    stepped = engine.adapter(tmp_path)
    stepped.prepare(plan, {}, SEED)
    try:
        for target in (0.03, 0.03, 0.1, 0.15, 0.2, 0.2):
            stepped.step_until(target)
        piecewise = stepped.collect_results()
    finally:
        stepped.close()
    direct = engine.adapter(tmp_path)
    direct.prepare(plan, {}, SEED)
    try:
        direct.step_until(0.2)
        single = direct.collect_results()
    finally:
        direct.close()
    assert piecewise.metrics_summary == single.metrics_summary
    assert piecewise.packet_records == single.packet_records


def test_step_until_never_runs_past_the_end_of_the_scenario(engine: Engine, tmp_path: Path) -> None:
    adapter = engine.adapter(tmp_path)
    adapter.prepare(support.compiled_plan(), {}, SEED)  # 0.2 s long
    adapter.step_until(99.0)
    output = adapter.collect_results()
    assert output.termination_reason == "completed"
    assert adapter.snapshot_views(["global"])["global"].sim_time_s == 0.2
    assert output.metrics_summary.total_e2e_packets_sent == 10
    adapter.close()


def test_snapshot_views_returns_a_view_per_requested_target(engine: Engine, tmp_path: Path) -> None:
    from wsim.contracts import SimViewSnapshot

    adapter = engine.adapter(tmp_path)
    adapter.prepare(support.compiled_plan(), {}, SEED)
    try:
        adapter.step_until(0.1)
        targets = ["node:a", "node:b", "node:c", "iface:a:rf0", "subnet:alpha", "global"]
        views = adapter.snapshot_views(targets)
        assert list(views) == targets
        for target_id, view in views.items():
            assert isinstance(view, SimViewSnapshot)
            assert view.target_id == target_id
            assert view.sim_time_s == pytest.approx(0.1)
            assert isinstance(view.queue_depth, int)
        assert views["subnet:alpha"].interface_state == {
            "a/rf0": views["iface:a:rf0"].interface_state["a/rf0"]
        }
        assert views["global"].interface_state == {
            "a/rf0": views["node:a"].interface_state["a/rf0"],
            "b/rf0": views["node:b"].interface_state["b/rf0"],
            "c/rf0": views["node:c"].interface_state["c/rf0"],
        }
        # Asking twice yields the same views; nothing is consumed by reading.
        assert adapter.snapshot_views(["node:b"]) == {"node:b": views["node:b"]}
    finally:
        adapter.close()


def test_a_knob_commit_reaches_the_engine_and_is_counted(engine: Engine, tmp_path: Path) -> None:
    adapter = engine.adapter(tmp_path)
    adapter.prepare(support.compiled_plan(), {}, SEED)
    try:
        before = adapter.snapshot_views(["iface:a:rf0"])["iface:a:rf0"]
        adapter.apply_knob_commit(support.tx_power_commit(apply_at_s=0.0, tx_power_dbm=7.0))
        adapter.step_until(0.2)
        after = adapter.snapshot_views(["iface:a:rf0"])["iface:a:rf0"]
        output = adapter.collect_results()
        assert output.metrics_summary.control_decisions_count == 1
    finally:
        adapter.close()
    assert before.interface_state["a/rf0"]["tx_power_dbm"] == 20.0
    assert after.interface_state["a/rf0"]["tx_power_dbm"] == 7.0


def test_control_decisions_are_the_commits_this_adapter_handed_over(
    engine: Engine, tmp_path: Path
) -> None:
    adapter = engine.adapter(tmp_path)
    adapter.prepare(support.compiled_plan(), {}, SEED)
    try:
        assert adapter.collect_results().metrics_summary.control_decisions_count == 0
        for index in range(3):
            adapter.apply_knob_commit(
                support.tx_power_commit(apply_at_s=0.0, tx_power_dbm=float(index))
            )
        assert adapter.collect_results().metrics_summary.control_decisions_count == 3
    finally:
        adapter.close()


def test_results_can_be_collected_more_than_once(engine: Engine, tmp_path: Path) -> None:
    adapter = engine.adapter(tmp_path)
    adapter.prepare(support.compiled_plan(), {}, SEED)
    try:
        adapter.step_until(0.05)
        early = adapter.collect_results()
        assert early.termination_reason == "stopped_early"
        adapter.step_until(0.2)
        final = adapter.collect_results()
        assert final.termination_reason == "completed"
        assert len(final.packet_records) > len(early.packet_records)
    finally:
        adapter.close()


def test_the_engine_reports_that_it_is_a_stand_in_for_ns3(engine: Engine, tmp_path: Path) -> None:
    adapter = engine.adapter(tmp_path)
    output = drive(adapter, support.compiled_plan(), {})
    adapter.close()
    assert output.warnings, "an engine that is not ns-3 must say so in every result"


def test_context_management_closes_the_run(engine: Engine, tmp_path: Path) -> None:
    with engine.adapter(tmp_path) as adapter:
        adapter.prepare(support.compiled_plan(), {}, SEED)
        workspace = run_directory_of(adapter, tmp_path)
    assert not workspace.exists()


# --------------------------------------------------------------------------
# Materialized IR
# --------------------------------------------------------------------------


def per_table_run(tmp_path: Path) -> tuple[BuildPlan, MaterializedIrArtifact, Path]:
    artifact, ir_path = support.per_table(tmp_path / "store")
    return support.with_per_table(support.compiled_plan(), artifact), artifact, ir_path


def test_materialized_ir_is_verified_copied_and_handed_to_the_engine(
    engine: Engine, tmp_path: Path
) -> None:
    plan, artifact, ir_path = per_table_run(tmp_path)
    adapter = engine.adapter(tmp_path)
    adapter.prepare(plan, {artifact.ir_id: ir_path}, SEED)
    workspace = run_directory_of(adapter, tmp_path)
    try:
        shipped = workspace / "ir"
        # A copy with a neutral name, the byte-identical original, and a map that names it.
        assert (shipped / "0000.parquet").read_bytes() == ir_path.read_bytes()
        assert support.sha256(shipped / "0000.parquet") == artifact.artifact_sha256
        ir_map = (shipped / IR_MAP_FILE_NAME).read_text(encoding="utf-8")
        assert artifact.ir_id in ir_map and artifact.artifact_sha256 in ir_map
        # The engine actually used the table: its top row gives every reception a PER of 0.
        adapter.step_until(0.2)
        output = adapter.collect_results()
        assert {record.per for record in output.packet_records} == {0.0}
    finally:
        adapter.close()


def test_engine_digest_identifies_the_program_that_runs(tmp_path: Path) -> None:
    program = support.make_stub(tmp_path)
    digest = Ns3EngineAdapter(Ns3BackendConfig.binary(program)).engine_image_digest()
    assert digest == f"sha256:{support.sha256(program)}"
    # The program changed (a rebuilt engine), so did the digest that identifies it.
    program.write_text(program.read_text(encoding="utf-8") + "\n# rebuilt\n", encoding="utf-8")
    rebuilt = Ns3EngineAdapter(Ns3BackendConfig.binary(program)).engine_image_digest()
    assert rebuilt != digest and rebuilt.startswith("sha256:")


def test_a_digest_of_an_unreadable_engine_program_is_an_engine_error(tmp_path: Path) -> None:
    adapter = Ns3EngineAdapter(Ns3BackendConfig.binary(tmp_path / "absent" / "wsim_engine"))
    with pytest.raises(EngineExecutionError) as failed:
        adapter.engine_image_digest()
    assert failed.value.details["reason"] == "engine_not_found"


def test_prepare_refuses_ir_the_plan_does_not_declare(engine: Engine, tmp_path: Path) -> None:
    adapter = engine.adapter(tmp_path)
    artifact, ir_path = support.per_table(tmp_path / "store")
    with pytest.raises(SchemaValidationError) as invalid:
        adapter.prepare(support.compiled_plan(), {artifact.ir_id: ir_path}, SEED)
    assert invalid.value.details["unknown_ir_ids"] == [artifact.ir_id]
    assert adapter.workspace is None


def test_prepare_refuses_a_plan_whose_ir_is_not_provided(engine: Engine, tmp_path: Path) -> None:
    plan, artifact, _ = per_table_run(tmp_path)
    adapter = engine.adapter(tmp_path)
    with pytest.raises(ResourceNotFoundError) as missing:
        adapter.prepare(plan, {}, SEED)
    assert missing.value.details["missing_ir_ids"] == [artifact.ir_id]
    assert adapter.workspace is None


@pytest.mark.parametrize(
    ("damage", "error", "status", "reason"),
    [
        ("absent", ResourceNotFoundError, 404, "is not at"),
        ("tampered", ArtifactIntegrityError, 409, "does not hash to the sha256"),
        ("wrong kind", SchemaValidationError, 400, "is not a valid per_lookup_table IR"),
    ],
)
def test_prepare_refuses_a_damaged_ir_file(
    engine: Engine,
    tmp_path: Path,
    damage: str,
    error: type[WsimError],
    status: int,
    reason: str,
) -> None:
    plan, artifact, ir_path = per_table_run(tmp_path)
    if damage == "absent":
        ir_path.unlink()
    elif damage == "tampered":
        # Whatever the tampering does to the file, it is first and foremost not the artifact the
        # plan recorded: the digest is checked before the file's structure.
        ir_path.write_bytes(ir_path.read_bytes()[:-4] + b"\x00\x00\x00\x01")
    else:
        # A valid Materialized IR of another kind, whose digest the plan records under the
        # declared kind: the structure check is what refuses it.
        grid = tmp_path / "store" / "antenna.parquet"
        table = pa.Table.from_pylist(
            [{"theta_deg": 0.0, "phi_deg": 0.0, "gain_db": 1.0}],
            schema=ir_arrow_schema(MaterializedIrKind.ANTENNA_GAIN_GRID),
        )
        digest = write_ir_parquet(MaterializedIrKind.ANTENNA_GAIN_GRID, table, grid)
        recorded = artifact.model_copy(update={"artifact_sha256": digest})
        plan = plan.model_copy(update={"materialized_irs": (recorded,)})
        plan = plan.model_copy(
            update={"build_plan_digest": sha256_canonical(build_plan_digest_payload(plan))}
        )
        ir_path = grid
    adapter = engine.adapter(tmp_path)
    with pytest.raises(error) as refused:
        adapter.prepare(plan, {artifact.ir_id: ir_path}, SEED)
    assert refused.value.http_status == status
    assert reason in refused.value.message
    assert refused.value.details["ir_id"] == artifact.ir_id
    assert adapter.workspace is None  # nothing is left behind by a refused prepare


# --------------------------------------------------------------------------
# the plan must match the engine
# --------------------------------------------------------------------------


def manifest_with_api(api: str, path: Path) -> Path:
    """A manifest like the bundled one, for another capability API version."""
    document = json.loads(BUNDLED_MANIFEST_PATH.read_text(encoding="utf-8"))
    document["engine_capability_api"] = api
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def plan_compiled_for(manifest_path: Path) -> BuildPlan:
    from wsim.engine_ns3.manifest import load_manifest_file

    return compile_scenario(support.line_scenario(), load_manifest_file(manifest_path))


def test_a_plan_for_another_major_version_of_the_engine_is_refused(
    stub_engine: Engine, tmp_path: Path
) -> None:
    plan = plan_compiled_for(manifest_with_api("2.0.0", tmp_path / "engine-2.json"))
    adapter = stub_engine.adapter(tmp_path)
    with pytest.raises(CapabilityMismatchError) as mismatch:
        adapter.prepare(plan, {}, SEED)
    assert mismatch.value.http_status == 422
    assert mismatch.value.details == {"plan_api": "2.0.0", "engine_api": "1.0.0"}
    assert adapter.workspace is None


def test_a_plan_for_an_older_minor_version_runs_on_a_newer_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A minor engine upgrade only adds capabilities, so it does not break existing plans."""
    newer = manifest_with_api("1.1.0", tmp_path / "engine-1.1.json")
    program = support.make_stub(tmp_path, {"manifest_path": str(newer)})
    adapter = Ns3EngineAdapter(Ns3BackendConfig.binary(program, workspace_root=tmp_path))
    assert adapter.capability_manifest().engine_capability_api == "1.1.0"
    plan = support.compiled_plan()  # compiled for 1.0.0
    adapter.prepare(plan, {}, SEED)
    adapter.step_until(0.2)
    assert adapter.collect_results().metrics_summary.total_e2e_packets_delivered == 10
    adapter.close()


def test_a_plan_for_a_newer_minor_version_needs_that_engine(
    stub_engine: Engine, tmp_path: Path
) -> None:
    plan = plan_compiled_for(manifest_with_api("1.4.0", tmp_path / "engine-1.4.json"))
    adapter = stub_engine.adapter(tmp_path)
    with pytest.raises(CapabilityMismatchError):
        adapter.prepare(plan, {}, SEED)


def test_the_engine_must_confirm_that_it_loaded_this_run(
    stub_engine: Engine, tmp_path: Path
) -> None:
    support.stub_config_file(tmp_path, {"greeting": {"build_plan_digest": "0" * 64}})
    adapter = stub_engine.adapter(tmp_path)
    with pytest.raises(EngineExecutionError) as mismatch:
        adapter.prepare(support.compiled_plan(), {}, SEED)
    assert mismatch.value.details["reason"] == "greeting_mismatch"
    assert mismatch.value.details["member"] == "build_plan_digest"
    assert adapter.workspace is None


def test_the_engine_must_confirm_the_seed(stub_engine: Engine, tmp_path: Path) -> None:
    support.stub_config_file(tmp_path, {"greeting": {"seed": 43}})
    adapter = stub_engine.adapter(tmp_path)
    with pytest.raises(EngineExecutionError) as mismatch:
        adapter.prepare(support.compiled_plan(), {}, SEED)
    assert mismatch.value.details["member"] == "seed"


def test_prepare_accepts_only_a_build_plan_and_a_64_bit_seed(
    stub_engine: Engine, tmp_path: Path
) -> None:

    adapter = stub_engine.adapter(tmp_path)
    with pytest.raises(SchemaValidationError):
        adapter.prepare({"not": "a plan"}, {}, SEED)  # type: ignore[arg-type]
    for seed in (True, 1.5, "42", None, 2**64, -(2**64)):
        with pytest.raises(SchemaValidationError):
            adapter.prepare(support.compiled_plan(), {}, seed)  # type: ignore[arg-type]
    assert adapter.workspace is None


def test_prepare_can_be_retried_after_the_engine_refused_a_plan(
    stub_engine: Engine, tmp_path: Path
) -> None:
    support.stub_config_file(tmp_path, {"greeting": {"seed": 1}})
    adapter = stub_engine.adapter(tmp_path)
    with pytest.raises(EngineExecutionError):
        adapter.prepare(support.compiled_plan(), {}, SEED)
    support.stub_config_file(tmp_path, None)
    adapter.prepare(support.compiled_plan(), {}, SEED)  # the engine was fixed: try again
    adapter.close()


# --------------------------------------------------------------------------
# arguments are checked before the engine is bothered
# --------------------------------------------------------------------------


@pytest.mark.parametrize("target", [-1.0, float("nan"), float("inf"), "0.1", True, None])
def test_step_until_rejects_a_time_that_is_not_a_finite_non_negative_number(
    stub_engine: Engine, tmp_path: Path, target: Any
) -> None:
    adapter = stub_engine.adapter(tmp_path)
    adapter.prepare(support.compiled_plan(), {}, SEED)
    try:
        with pytest.raises(SchemaValidationError) as invalid:
            adapter.step_until(target)
        assert invalid.value.http_status == 400
        # Nothing reached the engine: it is still where it was.
        assert adapter.snapshot_views(["global"])["global"].sim_time_s == 0.0
    finally:
        adapter.close()


def test_step_until_forwards_a_step_backwards_as_the_engines_refusal(
    stub_engine: Engine, tmp_path: Path
) -> None:
    adapter = stub_engine.adapter(tmp_path)
    adapter.prepare(support.compiled_plan(), {}, SEED)
    try:
        adapter.step_until(0.1)
        with pytest.raises(EngineExecutionError) as refused:
            adapter.step_until(0.05)
        assert refused.value.details["reason"] == "engine_refused"
        assert refused.value.details["engine_error_code"] == "ENGINE_STATE_ERROR"
        assert refused.value.http_status == 500
        # A refused command is not fatal: the session is still usable.
        adapter.step_until(0.2)
        assert adapter.collect_results().termination_reason == "completed"
    finally:
        adapter.close()


@pytest.mark.parametrize("targets", [["node:b", ""], ["node:b", 7], [None], [b"node:b"]])
def test_snapshot_views_rejects_target_ids_that_are_not_strings(
    stub_engine: Engine, tmp_path: Path, targets: list[Any]
) -> None:
    adapter = stub_engine.adapter(tmp_path)
    adapter.prepare(support.compiled_plan(), {}, SEED)
    try:
        with pytest.raises(SchemaValidationError):
            adapter.snapshot_views(targets)
    finally:
        adapter.close()


def test_an_unknown_target_is_reported_as_the_engines_refusal(
    stub_engine: Engine, tmp_path: Path
) -> None:
    adapter = stub_engine.adapter(tmp_path)
    adapter.prepare(support.compiled_plan(), {}, SEED)
    try:
        with pytest.raises(EngineExecutionError) as refused:
            adapter.snapshot_views(["node:nobody"])
        assert refused.value.details["engine_error_code"] == "ENGINE_STATE_ERROR"
        assert "node:nobody" in refused.value.message
    finally:
        adapter.close()


def test_a_knob_commit_must_be_a_scheduled_commit(stub_engine: Engine, tmp_path: Path) -> None:
    adapter = stub_engine.adapter(tmp_path)
    adapter.prepare(support.compiled_plan(), {}, SEED)
    try:
        commit = support.tx_power_commit().model_dump(mode="json")
        with pytest.raises(SchemaValidationError):
            adapter.apply_knob_commit(commit)  # type: ignore[arg-type]
        assert adapter.collect_results().metrics_summary.control_decisions_count == 0
    finally:
        adapter.close()


def test_a_commit_the_engine_refuses_is_not_counted(stub_engine: Engine, tmp_path: Path) -> None:
    support.stub_config_file(tmp_path, {"refuse_knobs": True})
    adapter = stub_engine.adapter(tmp_path)
    adapter.prepare(support.compiled_plan(), {}, SEED)
    try:
        with pytest.raises(EngineExecutionError) as refused:
            adapter.apply_knob_commit(support.tx_power_commit())
        assert refused.value.details["engine_error_code"] == "ENGINE_VALIDATION_ERROR"
        assert "radio.tx_power_dbm" in refused.value.message
        assert adapter.collect_results().metrics_summary.control_decisions_count == 0
    finally:
        adapter.close()


def test_a_commit_with_another_boundary_than_the_knob_declares_is_refused(
    stub_engine: Engine, tmp_path: Path
) -> None:
    adapter = stub_engine.adapter(tmp_path)
    adapter.prepare(support.compiled_plan(), {}, SEED)
    try:
        wrong = ScheduledKnobCommit(
            apply_at_s=0.0,
            target_id="iface:a:rf0",
            knob_id=support.TX_POWER_KNOB,
            value=5.0,
            apply_boundary="next_frame_boundary",  # type: ignore[arg-type]
            source_instance_id="power",
        )
        with pytest.raises(EngineExecutionError):
            adapter.apply_knob_commit(wrong)
    finally:
        adapter.close()


# --------------------------------------------------------------------------
# closing
# --------------------------------------------------------------------------


def test_close_is_idempotent_and_leaves_the_identity_readable(
    stub_engine: Engine, tmp_path: Path
) -> None:
    adapter = stub_engine.adapter(tmp_path)
    adapter.prepare(support.compiled_plan(), {}, SEED)
    digest = adapter.engine_image_digest()
    adapter.close()
    adapter.close()
    assert adapter.engine_image_digest() == digest
    assert adapter.capability_manifest() == load_bundled_capability_manifest()


def test_close_without_a_run_does_nothing(tmp_path: Path) -> None:
    Ns3EngineAdapter(Ns3BackendConfig.binary(tmp_path / "wsim_engine")).close()
