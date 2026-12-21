"""Seam S5 — the ``wsim`` CLI on this host: ``ingest``, ``validate``, ``compile``, ``run``,
``reproduce`` and ``experiment``, with a summary for a person or ``--json`` for a script.

Every command is driven through ``typer.testing.CliRunner`` against a real store: what it prints
is checked against what the store then holds.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from wsim.contracts import (
    BuildPlan,
    CollectedDataAsset,
    ReplayMode,
    ResourceNotFoundError,
    RunManifest,
    ScenarioPreset,
    ValidateResponse,
)
from wsim.scheduler import ExperimentReport
from wsim.scheduler.store_root import STORE_ROOT_ENV
from wsim.store import SqliteArtifactStore

from .support import VENDOR_BINDING, ScenarioBuilder, terminal_profile, write_yaml

COMMANDS = ["ingest", "validate", "compile", "run", "reproduce", "experiment"]
GATEWAY_COMMANDS = ["serve", "capabilities", "submit", "status", "metrics"]


@pytest.fixture
def store_root(tmp_path: Path) -> Path:
    return tmp_path / "authority"


def invoke(runner: CliRunner, store_root: Path, *args: str) -> Any:
    return runner.invoke(app(), [*args, "--store-root", str(store_root)])


def app() -> Any:
    from wsim.cli.main import app as wsim

    return wsim


def output_json(result: Any) -> Any:
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


# --------------------------------------------------------------------------
# Help
# --------------------------------------------------------------------------


def test_help_lists_every_command_and_every_command_explains_itself(runner: CliRunner) -> None:
    listed = runner.invoke(app(), ["--help"])

    assert listed.exit_code == 0
    for command in COMMANDS:
        assert command in listed.stdout
    for command in GATEWAY_COMMANDS:
        explained = runner.invoke(app(), ["gateway", command, "--help"])
        assert explained.exit_code == 0, command
    for command in COMMANDS:
        explained = runner.invoke(app(), [command, "--help"])
        assert explained.exit_code == 0, command
        assert "--json" in explained.stdout, command
    assert "Remote Job Gateway" in runner.invoke(app(), ["gateway", "--help"]).stdout


def test_the_console_script_itself_answers_help() -> None:
    """``uv run wsim --help``: the installed entry point, not the module imported here."""
    import subprocess
    import sys

    script = Path(sys.executable).with_name("wsim")

    answered = subprocess.run(
        [str(script), "--help"], capture_output=True, text=True, check=False, timeout=120
    )

    assert answered.returncode == 0, answered.stderr
    assert "wsim [OPTIONS] COMMAND" in answered.stdout
    for command in COMMANDS + ["gateway"]:
        assert command in answered.stdout


# --------------------------------------------------------------------------
# The local workflow
# --------------------------------------------------------------------------


def test_ingest_validate_compile_run_reproduce_experiment_work_end_to_end(
    runner: CliRunner, store_root: Path, files: dict[str, Path]
) -> None:
    # ingest: a raw field export becomes an immutable Collected Data Asset.
    ingested = output_json(
        invoke(
            runner,
            store_root,
            "ingest",
            str(files["raw"]),
            "--adapter",
            "plugins_examples.vendor_telemetry",
            "--asset-id",
            "vendor-link-01",
            "--binding",
            json.dumps(VENDOR_BINDING),
            "--json",
        )
    )
    assert ingested["asset_id"] == "vendor-link-01"
    assert ingested["kind"] == "link_loss_or_snr" and len(ingested["sha256"]) == 64

    # validate: the scenario compiles; --json is the same ValidateResponse the gateway returns.
    summary = invoke(runner, store_root, "validate", str(files["scenario"]))
    validated = ValidateResponse.model_validate(
        output_json(invoke(runner, store_root, "validate", str(files["scenario"]), "--json"))
    )
    assert summary.exit_code == 0 and summary.stdout.startswith("valid: build plan ")
    assert validated.valid and validated.build_plan is not None

    # compile: the BuildPlan, on standard output or in a file.
    plan = BuildPlan.model_validate(
        output_json(invoke(runner, store_root, "compile", str(files["scenario"])))
    )
    assert plan == validated.build_plan
    out = store_root.parent / "plan.json"
    written = invoke(runner, store_root, "compile", str(files["scenario"]), "--out", str(out))
    assert written.exit_code == 0 and written.stdout == ""
    assert BuildPlan.model_validate_json(out.read_text(encoding="utf-8")) == plan

    # run: one archived run; its RunManifest is what the store holds.
    run = RunManifest.model_validate(
        output_json(invoke(runner, store_root, "run", str(files["scenario"]), "--json"))
    )
    with SqliteArtifactStore(store_root) as store:
        assert store.get_run_manifest(run.run_id) == run
        assert run.metrics_summary.total_e2e_packets_delivered == 5
        assert run.build_plan_digest == plan.build_plan_digest
    reseeding = RunManifest.model_validate(
        output_json(
            invoke(runner, store_root, "run", str(files["scenario"]), "--seed", "7", "--json")
        )
    )
    assert reseeding.base_seed == 7 and reseeding.run_id != run.run_id

    # reproduce: from the recorded decisions, and live; both reproduce the original bit for bit.
    for mode in ("action_log_replay", "live_reexec"):
        reproduced = RunManifest.model_validate(
            output_json(
                invoke(runner, store_root, "reproduce", run.run_id, "--replay-mode", mode, "--json")
            )
        )
        assert reproduced.parent_run_id == run.run_id
        assert reproduced.replay_mode is ReplayMode(mode)
        assert reproduced.artifact_checksums == run.artifact_checksums
    text = invoke(runner, store_root, "reproduce", run.run_id)
    assert text.exit_code == 0
    assert f"reproduction of {run.run_id} (action_log_replay)" in text.stdout

    # experiment: the sweep, locally.
    report = ExperimentReport.model_validate(
        output_json(invoke(runner, store_root, "experiment", str(files["experiment"]), "--json"))
    )
    assert report.experiment_id == "cli-sweep" and report.succeeded == 4  # 2 rates x 2 seeds
    assert [v.seed for v in report.variants] == [42, 43] * 2
    with SqliteArtifactStore(store_root) as store:
        assert store.get_experiment("cli-sweep")[1] == "succeeded"
        assert len(store.list_runs("cli-sweep")) == 4


def test_ingest_offers_the_platform_adapters_and_refuses_an_unknown_one(
    runner: CliRunner, store_root: Path, tmp_path: Path
) -> None:
    raw = tmp_path / "per.csv"
    raw.write_text("mcs,snr_db,per\n0,-10,0.9\n0,0,0.5\n0,10,0.1\n1,-10,0.95\n1,0,0.6\n1,10,0.2\n")
    (tmp_path / "binding.json").write_text("{}", encoding="utf-8")

    asset = output_json(
        invoke(
            runner,
            store_root,
            "ingest",
            str(raw),
            "--adapter",
            "per_bler_table",
            "--asset-id",
            "per-01",
            "--binding",
            str(tmp_path / "binding.json"),
            "--json",
        )
    )
    unknown = invoke(
        runner,
        store_root,
        "ingest",
        str(raw),
        "--adapter",
        "nope",
        "--asset-id",
        "x",
        "--binding",
        "{}",
    )

    assert asset["kind"] == "per_bler_table" and asset["asset_id"] == "per-01"
    with SqliteArtifactStore(store_root) as store:
        stored = store.get_asset("per-01", "1.0.0")
        assert stored.kind.value == "per_bler_table" and stored.sha256 == asset["sha256"]
        assert CollectedDataAsset.model_validate(asset).uri == stored.uri
    assert unknown.exit_code == 1
    assert "RESOURCE_NOT_FOUND: unknown data adapter 'nope'" in unknown.output


def test_a_preset_file_is_registered_before_compiling_and_stays_registered(
    runner: CliRunner, store_root: Path, tmp_path: Path
) -> None:
    preset = ScenarioPreset(
        preset_id="tests.terminal", version="1.0.0", node_profiles={"terminal": terminal_profile()}
    )
    scenario = (
        ScenarioBuilder("with-preset", duration_s=0.3)
        .with_preset(preset)
        .with_node("a", "terminal", (0.0, 0.0, 1.5))
        .with_node("b", "terminal", (60.0, 0.0, 1.5))
        .with_link("a", "b")
        .build()
    )
    scenario_file = write_yaml(tmp_path, "scenario.yaml", scenario.model_dump(mode="json"))
    preset_file = write_yaml(tmp_path, "terminal.yaml", preset.model_dump(mode="json"))

    without = invoke(runner, store_root, "validate", str(scenario_file), "--json")
    with_preset = invoke(
        runner, store_root, "validate", str(scenario_file), "--preset", str(preset_file)
    )
    afterwards = invoke(runner, store_root, "validate", str(scenario_file))

    assert without.exit_code == 1
    refused = json.loads(without.stdout)
    assert refused["valid"] is False
    assert refused["error"]["error_code"] == "RESOURCE_NOT_FOUND"
    assert with_preset.exit_code == 0 and with_preset.stdout.startswith("valid:")
    assert afterwards.exit_code == 0  # the preset is in the store now
    with SqliteArtifactStore(store_root) as store:
        assert store.get_preset("tests.terminal", "1.0.0") == preset


# --------------------------------------------------------------------------
# Failures
# --------------------------------------------------------------------------


def test_an_invalid_scenario_is_reported_and_the_command_exits_1(
    runner: CliRunner, store_root: Path, tmp_path: Path
) -> None:
    broken = write_yaml(tmp_path, "broken.yaml", {"scenario_id": "broken", "duration_s": "long"})
    orphan = write_yaml(
        tmp_path, "orphan.yaml", {"scenario_id": "orphan", "duration_s": 1.0, "environment": {}}
    )

    for command in (["validate", str(broken)], ["compile", str(broken)], ["run", str(orphan)]):
        failed = invoke(runner, store_root, *command, "--json")
        assert failed.exit_code == 1, command
        envelope = json.loads(failed.stdout)
        assert envelope["error_code"] == "SCHEMA_VALIDATION_ERROR", command
    readable = invoke(runner, store_root, "run", str(broken))
    assert readable.exit_code == 1
    assert "SCHEMA_VALIDATION_ERROR" in readable.output and "Traceback" not in readable.output


def test_a_missing_file_is_a_validation_error_not_a_traceback(
    runner: CliRunner, store_root: Path
) -> None:
    missing = invoke(runner, store_root, "run", "nowhere.yaml")

    assert missing.exit_code == 1
    assert "SCHEMA_VALIDATION_ERROR" in missing.output and "nowhere.yaml" in missing.output


def test_reproducing_an_unknown_run_exits_1_with_its_envelope(
    runner: CliRunner, store_root: Path
) -> None:
    failed = invoke(runner, store_root, "reproduce", "run-nowhere", "--json")

    assert failed.exit_code == 1
    envelope = json.loads(failed.stdout)
    assert envelope["error_code"] == ResourceNotFoundError.error_code
    assert envelope["details"]["run_id"] == "run-nowhere"


def test_the_store_root_comes_from_the_environment_when_the_flag_is_absent(
    runner: CliRunner, store_root: Path, files: dict[str, Path]
) -> None:
    result = runner.invoke(
        app(), ["validate", str(files["scenario"])], env={STORE_ROOT_ENV: str(store_root)}
    )

    assert result.exit_code == 0, result.output
    assert (store_root / "authority.sqlite3").is_file()
