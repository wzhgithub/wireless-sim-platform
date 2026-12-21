"""Shared fixtures for the store / adapters / materializer boundary tests."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.csv
import pyarrow.parquet as pq
import pytest

from wsim.contracts import (
    BuildPlan,
    CollectedDataAsset,
    CpuArch,
    DataAssetKind,
    DataBindingEntry,
    EnvironmentSpec,
    ExperimentSpec,
    JobKind,
    JobRecord,
    JobStatus,
    MaterializedIrKind,
    ModelSpecRef,
    PluginKind,
    PluginManifest,
    ReplayMode,
    RunManifest,
    ScenarioPreset,
    ScenarioSpec,
    sha256_canonical,
)
from wsim.store import SqliteArtifactStore

IR_CATEGORY = "ir"


def parquet_bytes(rows: int, *, tag: str = "t") -> bytes:
    """Serialize a small, valid Parquet table to bytes (distinct per ``rows``/``tag``)."""
    table = pa.table({"value": list(range(rows)), "tag": [tag] * rows})
    sink = pa.BufferOutputStream()
    pq.write_table(table, sink)
    return bytes(sink.getvalue().to_pybytes())


def build_scenario(scenario_id: str = "smoke") -> ScenarioSpec:
    return ScenarioSpec(
        scenario_id=scenario_id,
        duration_s=10.0,
        environment=EnvironmentSpec(
            propagation=ModelSpecRef(type="prop.log_distance.v1", version="1.0.0")
        ),
        data_bindings=(
            DataBindingEntry(
                asset_id="traj",
                asset_version="1",
            ),
        ),
    )


def build_plugin_manifest(
    plugin_id: str = "antenna.custom",
    version: str = "1.0.0",
    **overrides: Any,
) -> PluginManifest:
    fields: dict[str, Any] = {
        "plugin_id": plugin_id,
        "version": version,
        "kind": PluginKind.MATERIALIZED_MODEL,
        "entrypoint": "plugins_examples.antenna_custom:CustomAntennaPlugin",
        "dependencies_lock_hash": "lock-" + "a" * 63,
        "produces_ir_kind": MaterializedIrKind.ANTENNA_GAIN_GRID,
    }
    fields.update(overrides)
    return PluginManifest(**fields)


def build_preset(preset_id: str = "baseline", version: str = "1.0.0") -> ScenarioPreset:
    return ScenarioPreset(preset_id=preset_id, version=version, remove_ids={"nodes": ("n9",)})


def build_build_plan(scenario: ScenarioSpec, **overrides: Any) -> BuildPlan:
    fields: dict[str, Any] = {
        "build_plan_digest": sha256_canonical({"plan": scenario.scenario_id}),
        "scenario_canonical_digest": sha256_canonical(scenario),
        "engine_capability_api": "1.0.0",
        "expanded_scenario": scenario,
        "creation_order": ("n0", "n1"),
        "scoped_knob_owners": {"node:n1::radio.tx_power_dbm": "policy-a"},
    }
    fields.update(overrides)
    return BuildPlan(**fields)


def build_run_manifest(
    run_id: str,
    plan: BuildPlan,
    *,
    experiment_id: str | None = None,
    parent_run_id: str | None = None,
    **overrides: Any,
) -> RunManifest:
    fields: dict[str, Any] = {
        "run_id": run_id,
        "scenario_id": plan.expanded_scenario.scenario_id,
        "experiment_id": experiment_id,
        "parent_run_id": parent_run_id,
        "engine_image_digest": "sha256:" + "e" * 64,
        "ns3_baseline_id": "ns3-3.43-wsim-1",
        "engine_capability_api": "1.0.0",
        "sdk_version": "1.0.0",
        "cpu_arch": CpuArch.DARWIN_ARM64,
        "scenario_canonical_digest": plan.scenario_canonical_digest,
        "build_plan_digest": plan.build_plan_digest,
        "replay_mode": ReplayMode.LIVE_REEXEC,
        "artifact_checksums": {"packet_events": "a" * 64},
    }
    fields.update(overrides)
    return RunManifest(**fields)


def build_experiment(experiment_id: str = "exp-1") -> ExperimentSpec:
    return ExperimentSpec(experiment_id=experiment_id, scenario=build_scenario())


def build_job(
    job_id: str,
    idempotency_key: str,
    *,
    status: JobStatus = JobStatus.PENDING,
    **overrides: Any,
) -> JobRecord:
    fields: dict[str, Any] = {
        "job_id": job_id,
        "idempotency_key": idempotency_key,
        "job_kind": JobKind.SINGLE_RUN,
        "status": status,
    }
    fields.update(overrides)
    return JobRecord(**fields)


@pytest.fixture
def store_root(tmp_path: Path) -> Path:
    return tmp_path / "wsim-store"


@pytest.fixture
def store(store_root: Path) -> Iterator[SqliteArtifactStore]:
    with SqliteArtifactStore(store_root) as opened:
        yield opened


def build_asset(
    store: SqliteArtifactStore,
    asset_id: str = "traj",
    version: str = "1",
    *,
    rows: int = 3,
    kind: DataAssetKind = DataAssetKind.TRAJECTORY_ATTITUDE,
    **overrides: Any,
) -> CollectedDataAsset:
    """Store canonical bytes and build a ``CollectedDataAsset`` record pointing at them."""
    uri, digest = store.put_bytes("assets", parquet_bytes(rows, tag=asset_id), ".parquet")
    fields: dict[str, Any] = {
        "asset_id": asset_id,
        "version": version,
        "kind": kind,
        "uri": uri,
        "sha256": digest,
        "unit_map": {"x_m": "m"},
        "source_note": "field campaign A",
    }
    fields.update(overrides)
    return CollectedDataAsset(**fields)


class RawFiles:
    """Write the same records as CSV, JSON, or Parquet raw input for adapter tests."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def _path(self, name: str, suffix: str) -> Path:
        path = self._root / f"{name}{suffix}"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def csv(self, name: str, rows: list[dict[str, Any]]) -> str:
        path = self._path(name, ".csv")
        pa.csv.write_csv(pa.Table.from_pylist(rows), path)
        return str(path)

    def json(self, name: str, rows: list[dict[str, Any]]) -> str:
        path = self._path(name, ".json")
        path.write_text(json.dumps(rows), encoding="utf-8")
        return str(path)

    def parquet(self, name: str, rows: list[dict[str, Any]]) -> str:
        path = self._path(name, ".parquet")
        pq.write_table(pa.Table.from_pylist(rows), path)
        return str(path)


@pytest.fixture
def raw(tmp_path: Path) -> RawFiles:
    return RawFiles(tmp_path / "raw")
