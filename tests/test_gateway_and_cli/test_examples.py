"""Seam S5 — the example scenarios under ``scenarios_examples/``.

Every document there is loaded, validated and run through the ``wsim`` command line, the way its
README tells a newcomer to, so an example cannot silently stop running. An example that references
a ``Scenario Preset`` bundle is run with that bundle registered through ``--preset`` — the way the
``official_plugins()`` registry and the ``presets_examples/`` bundles intend. The raw exports and
Binding Maps an example needs are shipped next to the documents, under ``scenarios_examples/data/``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from wsim.contracts import ConfidenceLevel, RunManifest, ScenarioSpec
from wsim.scheduler import ExperimentReport

EXAMPLES = Path(__file__).resolve().parents[2] / "scenarios_examples"
PRESETS = Path(__file__).resolve().parents[2] / "presets_examples"
DATA = EXAMPLES / "data"
DOCUMENT_SUFFIXES = frozenset({".yaml", ".yml", ".json"})

# What each example scenario must produce: its Confidence Level, the packets its flows send and the
# packets that arrive. A scenario joins the directory together with its line here.
EXPECTED: dict[str, tuple[ConfidenceLevel, int, int]] = {
    "plain_link.yaml": (ConfidenceLevel.MODEL_ASSUMPTION, 5, 5),
    "tdma_backbone.yaml": (ConfidenceLevel.MODEL_ASSUMPTION, 10, 10),
    # The jammer stands by until the blue link is active: three packets get through, then jammed.
    "red_blue_jamming.yaml": (ConfidenceLevel.MODEL_ASSUMPTION, 5, 3),
    # A measured trace reaches the engine through a plugin, so the run is graded hybrid.
    "measured_link_replay.yaml": (ConfidenceLevel.HYBRID_CALIBRATED, 5, 5),
    # The scene of the reference page 课题四 under each turn, with the central building's blockage
    # carried by a channel trace the built-in ray caster casts along the walk. Four flows send
    # 700 packets a second for a minute. The trace is computed and nothing measured stands behind
    # it, so the run is a model's. Pedestrian A is behind the building from 15 s to 35 s, where
    # about half of its uplink packets fail and are sent again, each attempt taking a slot of its
    # turn: under the alike turn A's uplink delivers 12,442 of its 18,000 packets and Terminal B's
    # all 15,000; under the turn that favours A, A's delivers 14,912 and B's 12,000 of 15,000. The
    # packets not delivered are nearly all waiting in a queue when the run ends; 7 of A's under
    # the alike turn and 78 under the other are lost behind the building after their last attempt.
    # Without the blockage the same scenes deliver 39,000 and 38,999.
    "campus_walk.yaml": (ConfidenceLevel.MODEL_ASSUMPTION, 42000, 36374),
    "campus_walk_pedestrian_first.yaml": (ConfidenceLevel.MODEL_ASSUMPTION, 42000, 35844),
    # The first validation experiment of the satellite line (ADR-0015): one terminal, one pass of
    # a satellite, and its traffic to a gateway through the satellite. The two flows send 10,000
    # packets over the pass; the satellite's beams sweep over the park in seconds, and the
    # eighty-odd sent while it serves the park are delivered.
    "leo_single_pass.yaml": (ConfidenceLevel.MODEL_ASSUMPTION, 10_000, 84),
    # The second scenario of the satellite line: a terminal's traffic to a gateway through one
    # Transparent Payload. The two flows send 3,400 packets; the satellite's beams sweep over the
    # park in seconds, and the nine hundred-odd sent while it serves the park are delivered.
    "leo_bent_pipe.yaml": (ConfidenceLevel.MODEL_ASSUMPTION, 3400, 921),
}
# The preset bundle files each example references, as ``--preset`` arguments. A scenario that
# references a bundle is validated and run with that bundle registered; this table names, for each
# such example, the bundle files it needs (a test below checks the table covers exactly the
# examples that reference one).
BUNDLE_PRESETS: dict[str, tuple[str, ...]] = {
    "tdma_backbone.yaml": ("tdma_backbone.yaml",),
    "red_blue_jamming.yaml": ("red_blue_jamming.json",),
    "campus_walk.yaml": ("campus_walk.yaml",),
    "campus_walk_pedestrian_first.yaml": ("campus_walk.yaml",),
}
# The examples whose channel is a trace a tracer computes, and who computed it, as the run's
# manifest records it (the Data Origin of ADR-0016).
TRACERS: dict[str, tuple[str, ...]] = {
    "campus_walk.yaml": ("builtin_ray_caster",),
    "campus_walk_pedestrian_first.yaml": ("builtin_ray_caster",),
}
# The examples built on a bundle that runs a control loop, which ``wsim run`` must carry through:
# the run's control decision count is above zero. The campus walk bundles fix their turns in slot
# tables and bind no policy.
CONTROL_LOOP_EXAMPLES = ("tdma_backbone.yaml", "red_blue_jamming.yaml")
# The examples submitted to a Remote Job Gateway with their bundles, besides being run locally:
# `red_blue_jamming.yaml` exercises the `jamming_decision` windowed event there, and
# `tdma_backbone.yaml` the power loop and the delivery report its bundle names as default analyzer.
GATEWAY_EXAMPLES = ("red_blue_jamming.yaml", "tdma_backbone.yaml")
# The Collected Data Assets the examples bind. For each asset id: the raw export under ``data/``,
# the data adapter that ingests it, and its Binding Map.
INGESTS: dict[str, tuple[str, str, str]] = {
    "measured-link-loss": (
        "measured_loss_trace.csv",
        "link_loss_or_snr",
        "measured_loss_trace_binding.yaml",
    ),
}


def _document(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    document = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
    assert isinstance(document, dict), f"{path} is not a mapping at the top level"
    return document


def _is_experiment(path: Path) -> bool:
    return "experiment_id" in _document(path)


DOCUMENTS = sorted(path for path in EXAMPLES.iterdir() if path.suffix in DOCUMENT_SUFFIXES)
SCENARIOS = [path for path in DOCUMENTS if not _is_experiment(path)]
EXPERIMENTS = [path for path in DOCUMENTS if _is_experiment(path)]


def _preset_refs(path: Path) -> list[dict[str, Any]]:
    """The ``preset_refs`` of the scenario ``path`` holds (an experiment embeds its scenario)."""
    document = _document(path)
    embedded = document["scenario"] if _is_experiment(path) else document
    return list(embedded.get("preset_refs") or ())


def _bound_assets(path: Path) -> frozenset[str]:
    """The assets ``path`` binds: the scenario itself, or the one an experiment embeds."""
    document = _document(path)
    embedded = document["scenario"] if _is_experiment(path) else document
    scenario = ScenarioSpec.model_validate(embedded)
    return frozenset(entry.asset_id for entry in scenario.data_bindings)


@pytest.fixture
def store_root(tmp_path: Path) -> Path:
    return tmp_path / "authority"


def _invoke(runner: CliRunner, store_root: Path, *args: str) -> Any:
    from wsim.cli.main import app

    return runner.invoke(app, [*args, "--store-root", str(store_root)])


def _invoke_scenario(
    runner: CliRunner, store_root: Path, command: str, path: Path, *extra: str
) -> Any:
    """Run one ``wsim`` command on a scenario, registering the bundles it references."""
    presets: list[str] = []
    for bundle in BUNDLE_PRESETS.get(path.name, ()):
        presets.extend(("--preset", str(PRESETS / bundle)))
    return _invoke(runner, store_root, command, str(path), *presets, *extra)


def _output_json(result: Any) -> Any:
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def _ingest_what_it_binds(runner: CliRunner, store_root: Path, path: Path) -> None:
    for asset_id in sorted(_bound_assets(path)):
        raw, adapter, binding = INGESTS[asset_id]
        ingested = _output_json(
            _invoke(
                runner,
                store_root,
                "ingest",
                str(DATA / raw),
                "--adapter",
                adapter,
                "--asset-id",
                asset_id,
                "--binding",
                str(DATA / binding),
                "--json",
            )
        )
        assert ingested["asset_id"] == asset_id


def test_every_example_is_known_to_this_module() -> None:
    """A new scenario must say what it produces and which assets it ingests; a removed one must not
    linger here. At least one experiment ships, so the sweep path is shown too."""
    assert {path.name for path in SCENARIOS} == set(EXPECTED)
    assert {asset for path in SCENARIOS for asset in _bound_assets(path)} == set(INGESTS)
    assert EXPERIMENTS


def test_the_preset_table_covers_exactly_the_examples_that_reference_a_bundle() -> None:
    """Every scenario whose ``preset_refs`` name a bundle is in ``BUNDLE_PRESETS`` with the bundle
    files it needs, and every table entry really does reference one."""
    referencing = {path.name for path in SCENARIOS if _preset_refs(path)}

    assert set(BUNDLE_PRESETS) == referencing
    for name, bundles in BUNDLE_PRESETS.items():
        assert bundles, f"{name} references a bundle but the table names no bundle file"
        refs = {ref["preset_id"] for ref in _preset_refs(EXAMPLES / name)}
        for bundle in bundles:
            preset = _document(PRESETS / bundle)
            assert preset["preset_id"] in refs, f"{name} does not reference {bundle}"


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda path: path.name)
def test_an_example_scenario_validates_runs_deterministically_and_reproduces(
    runner: CliRunner, store_root: Path, path: Path
) -> None:
    _ingest_what_it_binds(runner, store_root, path)

    summary = _invoke_scenario(runner, store_root, "validate", path)

    assert summary.exit_code == 0, summary.output
    assert summary.stdout.startswith("valid: build plan ")

    first = RunManifest.model_validate(
        _output_json(_invoke_scenario(runner, store_root, "run", path, "--json"))
    )
    again = RunManifest.model_validate(
        _output_json(_invoke_scenario(runner, store_root, "run", path, "--json"))
    )

    confidence, sent, delivered = EXPECTED[path.name]
    assert first.confidence_level is confidence
    metrics = first.metrics_summary
    assert metrics.total_e2e_packets_sent == sent
    assert metrics.total_e2e_packets_delivered == delivered
    if path.name in TRACERS:
        # The channel of the campus walk examples is a trace the built-in ray caster computes, and
        # the manifest says who computed it, as a measurement is never claimed for it.
        assert first.tracers == TRACERS[path.name]
        assert "measured" not in first.tracers
    assert again.run_id == first.run_id
    assert again.artifact_checksums == first.artifact_checksums

    reproduced = RunManifest.model_validate(
        _output_json(_invoke(runner, store_root, "reproduce", first.run_id, "--json"))
    )

    assert reproduced.parent_run_id == first.run_id
    assert reproduced.artifact_checksums == first.artifact_checksums


@pytest.mark.parametrize("name", CONTROL_LOOP_EXAMPLES, ids=lambda name: name)
def test_a_bundle_scenario_executes_its_control_loop(
    runner: CliRunner, store_root: Path, name: str
) -> None:
    """A scenario built on a preset bundle must actually run its control loop through ``wsim run``:
    the run's ``control_decisions_count`` is above zero, and no decision needed a fallback."""
    manifest = RunManifest.model_validate(
        _output_json(_invoke_scenario(runner, store_root, "run", EXAMPLES / name, "--json"))
    )

    assert manifest.metrics_summary.control_decisions_count > 0
    assert manifest.metrics_summary.control_fallback_count == 0


@pytest.mark.parametrize("path", EXPERIMENTS, ids=lambda path: path.name)
def test_an_example_experiment_runs_its_whole_sweep(
    runner: CliRunner, store_root: Path, path: Path
) -> None:
    _ingest_what_it_binds(runner, store_root, path)

    report = ExperimentReport.model_validate(
        _output_json(_invoke(runner, store_root, "experiment", str(path), "--json"))
    )

    assert report.status == "succeeded"
    assert report.succeeded == len(report.variants) > 1
    assert all(variant.run_id is not None for variant in report.variants)


# --------------------------------------------------------------------------
# The gateway: a bundle scenario submitted with its bundle
# --------------------------------------------------------------------------


def _remote(runner: CliRunner, gateway_url: str, *args: str) -> Any:
    from wsim.cli.main import app

    return runner.invoke(app, [*args, "--gateway-url", gateway_url])


def test_a_bundle_scenario_is_submitted_through_the_gateway_with_its_bundle(
    runner: CliRunner, service: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dual-host flow with a preset: ``gateway submit --scenario ... --preset ...`` registers
    the bundle on the compute host and runs the scenario there against the official plugins —
    and the run's analyzers (its bundle's default ones, else the platform default) report on it."""
    from wsim.contracts import JobResponse, JobStatus
    from wsim.gateway import GATEWAY_CA_FILE_ENV, TOKEN_ENV, GatewayClient

    from .support import live_gateway, make_access_token, make_user

    token = make_access_token(service.store, make_user(service.store))
    with live_gateway(service) as live:
        cert_path = live.cert_path
        assert cert_path is not None  # the live gateway generates its certificate before serving
        monkeypatch.setenv(GATEWAY_CA_FILE_ENV, str(cert_path))
        monkeypatch.setenv(TOKEN_ENV, token)
        submitted_runs: dict[str, RunManifest] = {}
        for name in GATEWAY_EXAMPLES:
            submitted = _output_json(
                _remote(
                    runner,
                    live.url,
                    "gateway",
                    "submit",
                    "--scenario",
                    str(EXAMPLES / name),
                    *[
                        flag
                        for bundle in BUNDLE_PRESETS[name]
                        for flag in ("--preset", str(PRESETS / bundle))
                    ],
                    "--submitted-host",
                    "dgx-spark",
                    "--json",
                )
            )
            job = JobResponse.model_validate(submitted["job"])
            run = RunManifest.model_validate(submitted["run"])
            assert job.status is JobStatus.SUCCEEDED, job.error_code
            assert job.submitted_host == "dgx-spark"
            assert job.target_ref_id == run.run_id
            submitted_runs[name] = run

        # The TDMA bundle locks `analyzer.delivery_stats` as its default analyzer, so the gateway
        # computed its report from the archived packet trace.
        with GatewayClient(live.url, verify=live.cert_path, token=token, timeout_s=60.0) as client:
            metrics = client.get_run_metrics(submitted_runs["tdma_backbone.yaml"].run_id)

    for name, run in submitted_runs.items():
        confidence, sent, delivered = EXPECTED[name]
        assert run.confidence_level is confidence, name
        assert run.metrics_summary.total_e2e_packets_sent == sent, name
        assert run.metrics_summary.total_e2e_packets_delivered == delivered, name
        assert run.metrics_summary.control_decisions_count > 0, name
    delivery = "analyzer.delivery_stats@1.0.0"
    assert delivery in metrics.analysis_reports
    report = metrics.analysis_reports[delivery]
    assert report["totals"]["packets_delivered"] == EXPECTED["tdma_backbone.yaml"][2]
    assert report["plugin_id"] == "analyzer.delivery_stats"
