"""Boundary tests for ``SqliteArtifactStore``: content-addressed bytes, the 8-table
authoritative SQLite store, immutability, tampering, and idempotency."""

from __future__ import annotations

import hashlib
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
from pathlib import Path
from typing import Any

import pytest

from wsim.contracts import (
    ArtifactIntegrityError,
    ArtifactStore,
    CollectedDataAsset,
    DataAssetKind,
    IdempotencyConflictError,
    JobStatus,
    MaterializedIrArtifact,
    MaterializedIrKind,
    ResourceNotFoundError,
    RunnerState,
    ScenarioPreset,
    WsimError,
    sha256_canonical,
)
from wsim.store import SqliteArtifactStore

from .conftest import (
    IR_CATEGORY,
    build_asset,
    build_build_plan,
    build_experiment,
    build_job,
    build_plugin_manifest,
    build_preset,
    build_run_manifest,
    build_scenario,
    parquet_bytes,
)

ALL_TABLES = {
    "assets",
    "presets",
    "plugins",
    "materialization_cache",
    "build_plans",
    "experiments",
    "runs",
    "jobs",
}

# Static proof (checked by mypy) that the store satisfies the frozen protocol.
_STORE_PROTOCOL: type[ArtifactStore] = SqliteArtifactStore


def _flip_one_byte(path: Path) -> bytes:
    """Tamper with exactly one byte on disk and return the tampered content."""
    raw = bytearray(path.read_bytes())
    raw[len(raw) // 2] ^= 0x01
    tampered = bytes(raw)
    path.write_bytes(tampered)
    return tampered


# ---------------------------------------------------------------------------
# Content-addressed bytes
# ---------------------------------------------------------------------------


def test_put_bytes_is_content_addressed_and_idempotent(store: SqliteArtifactStore) -> None:
    data = parquet_bytes(5)
    uri, digest = store.put_bytes(IR_CATEGORY, data, ".parquet")
    again_uri, again_digest = store.put_bytes(IR_CATEGORY, data, ".parquet")

    assert digest == hashlib.sha256(data).hexdigest()
    assert (again_uri, again_digest) == (uri, digest)
    assert digest in uri and uri.endswith(".parquet")
    assert store.verify_file_sha256(uri, digest).read_bytes() == data


def test_objects_are_fanned_out_by_digest_under_the_store_root(store: SqliteArtifactStore) -> None:
    data = parquet_bytes(2)
    ir_uri, digest = store.put_bytes(IR_CATEGORY, data, ".parquet")
    trace_uri, trace_digest = store.put_bytes("packet_events", data, ".parquet")
    other_uri, other_digest = store.put_bytes(IR_CATEGORY, parquet_bytes(3), ".parquet")

    assert trace_digest == digest and trace_uri != ir_uri
    assert other_digest != digest and other_uri != ir_uri
    for uri, expected in ((ir_uri, digest), (trace_uri, trace_digest), (other_uri, other_digest)):
        path = store.verify_file_sha256(uri, expected)
        assert path.is_relative_to(store.root)
        assert path.parent.name == expected[:2] and path.name == f"{expected}.parquet"


@pytest.mark.parametrize("category", ["../escape", "a/b", "", "IR Category", ".hidden", "ir\n"])
def test_put_bytes_rejects_unsafe_categories(store: SqliteArtifactStore, category: str) -> None:
    with pytest.raises(ValueError, match="category"):
        store.put_bytes(category, b"x", ".bin")


@pytest.mark.parametrize("suffix", ["parquet", ".tar.gz", "/", ".bin/..", "", ".p q"])
def test_put_bytes_rejects_unsafe_suffixes(store: SqliteArtifactStore, suffix: str) -> None:
    with pytest.raises(ValueError, match="suffix"):
        store.put_bytes(IR_CATEGORY, b"x", suffix)


def test_verify_file_sha256_detects_a_single_tampered_byte(store: SqliteArtifactStore) -> None:
    uri, digest = store.put_bytes(IR_CATEGORY, parquet_bytes(4), ".parquet")
    _flip_one_byte(store.verify_file_sha256(uri, digest))

    with pytest.raises(ArtifactIntegrityError) as excinfo:
        store.verify_file_sha256(uri, digest)
    assert excinfo.value.http_status == 409
    assert excinfo.value.details["expected_sha256"] == digest
    assert (
        excinfo.value.details["actual_sha256"]
        == hashlib.sha256(store.root.joinpath(uri).read_bytes()).hexdigest()
    )


def test_put_bytes_refuses_to_overwrite_a_tampered_object(store: SqliteArtifactStore) -> None:
    data = parquet_bytes(4)
    uri, digest = store.put_bytes(IR_CATEGORY, data, ".parquet")
    tampered = _flip_one_byte(store.verify_file_sha256(uri, digest))

    with pytest.raises(ArtifactIntegrityError) as excinfo:
        store.put_bytes(IR_CATEGORY, data, ".parquet")
    assert excinfo.value.http_status == 409
    # A corrupted object is never silently healed: it is left for forensic inspection.
    assert store.root.joinpath(uri).read_bytes() == tampered


def test_verify_file_sha256_rejects_wrong_missing_and_malformed_digests(
    store: SqliteArtifactStore,
) -> None:
    uri, digest = store.put_bytes(IR_CATEGORY, parquet_bytes(4), ".parquet")
    with pytest.raises(ArtifactIntegrityError, match="digest"):
        store.verify_file_sha256(uri, "0" * 64)
    with pytest.raises(ArtifactIntegrityError, match="missing"):
        store.verify_file_sha256("objects/ir/00/" + "0" * 64 + ".parquet", "0" * 64)
    with pytest.raises(ArtifactIntegrityError, match="sha256"):
        store.verify_file_sha256(uri, "not-a-digest")


@pytest.mark.parametrize(
    "uri",
    [
        "../../../etc/passwd",
        "objects/ir/00/evil\x00.parquet",
        "",
    ],
    ids=["traversal", "nul_byte", "empty"],
)
def test_verify_file_sha256_rejects_URIs_that_cannot_name_a_stored_object(
    store: SqliteArtifactStore, uri: str
) -> None:
    with pytest.raises(ArtifactIntegrityError) as excinfo:
        store.verify_file_sha256(uri, "0" * 64)
    assert excinfo.value.details["reason"] == "unsafe_uri"


def test_verify_file_sha256_also_verifies_files_outside_the_object_store(
    store: SqliteArtifactStore, tmp_path: Path
) -> None:
    external = tmp_path / "external.bin"
    external.write_bytes(b"external-bytes")
    digest = hashlib.sha256(b"external-bytes").hexdigest()

    assert store.verify_file_sha256(str(external), digest) == external
    assert store.verify_file_sha256(external.as_uri(), digest) == external


def test_objects_persist_across_reconnect(store_root: Path) -> None:
    with SqliteArtifactStore(store_root) as store:
        uri, digest = store.put_bytes(IR_CATEGORY, parquet_bytes(6), ".parquet")
    with SqliteArtifactStore(store_root) as reopened:
        assert reopened.verify_file_sha256(uri, digest).read_bytes() == parquet_bytes(6)


# ---------------------------------------------------------------------------
# assets
# ---------------------------------------------------------------------------


def test_asset_round_trip_persists_across_reconnect(store_root: Path) -> None:
    with SqliteArtifactStore(store_root) as store:
        asset = build_asset(store, unit_map={"x_m": "m", "t": "s"}, source_note="campaign A")
        store.register_asset(asset)
    with SqliteArtifactStore(store_root) as reopened:
        assert reopened.get_asset("traj", "1") == asset


def test_register_asset_identical_version_is_idempotent(store: SqliteArtifactStore) -> None:
    asset = build_asset(store)
    store.register_asset(asset)
    store.register_asset(asset)
    assert store.get_asset("traj", "1") == asset


def test_register_asset_same_version_with_different_digest_conflicts(
    store: SqliteArtifactStore,
) -> None:
    registered = build_asset(store)
    store.register_asset(registered)
    conflicting = build_asset(store, rows=9)

    with pytest.raises(ArtifactIntegrityError) as excinfo:
        store.register_asset(conflicting)
    assert excinfo.value.http_status == 409
    assert excinfo.value.details["sha256"] == conflicting.sha256
    assert store.get_asset("traj", "1") == registered


def test_register_asset_same_version_with_same_digest_but_other_metadata_conflicts(
    store: SqliteArtifactStore,
) -> None:
    # Identical bytes re-ingested, but described differently: the version record is immutable.
    store.register_asset(build_asset(store))
    with pytest.raises(ArtifactIntegrityError, match="has_full_psd"):
        store.register_asset(build_asset(store, has_full_psd=True))


def test_register_asset_rejects_a_digest_that_does_not_match_the_bytes(
    store: SqliteArtifactStore,
) -> None:
    asset = build_asset(store)
    with pytest.raises(ArtifactIntegrityError):
        store.register_asset(asset.model_copy(update={"sha256": "b" * 64}))


def test_get_asset_missing_raises_404(store: SqliteArtifactStore) -> None:
    with pytest.raises(ResourceNotFoundError) as excinfo:
        store.get_asset("nope", "1")
    assert excinfo.value.http_status == 404
    assert excinfo.value.details["asset_id"] == "nope"


def test_get_asset_detects_a_tampered_asset_file(store: SqliteArtifactStore) -> None:
    asset = build_asset(store)
    store.register_asset(asset)
    _flip_one_byte(store.verify_file_sha256(asset.uri, asset.sha256))

    with pytest.raises(ArtifactIntegrityError) as excinfo:
        store.get_asset("traj", "1")
    assert excinfo.value.http_status == 409


def test_asset_capability_flags_and_metadata_are_stored_in_columns(
    store: SqliteArtifactStore,
) -> None:
    asset: CollectedDataAsset = build_asset(
        store,
        kind=DataAssetKind.LINK_LOSS_OR_SNR,
        has_reference_signal_power_s=True,
        has_noise_plus_interference=True,
        has_full_psd=False,
        unit_map={"ref_signal_power_dbm": "dBm"},
        source_note="S(t) + N+I trace",
    )
    store.register_asset(asset)

    with closing(sqlite3.connect(store.db_path)) as raw:
        row = raw.execute(
            "SELECT kind, sha256, has_ref_signal_s, has_noise_plus_interference, has_full_psd,"
            " metadata_json, schema_version, uri FROM assets WHERE asset_id=? AND version=?",
            ("traj", "1"),
        ).fetchone()
    assert row[0:2] == ("link_loss_or_snr", asset.sha256)
    assert tuple(row[2:5]) == (1, 1, 0)
    assert '"ref_signal_power_dbm":"dBm"' in row[5] and '"S(t) + N+I trace"' in row[5]
    assert (row[6], row[7]) == ("1.0", asset.uri)


# ---------------------------------------------------------------------------
# presets & plugins
# ---------------------------------------------------------------------------


def test_preset_round_trip_digest_and_idempotent_registration(store_root: Path) -> None:
    preset = build_preset()
    with SqliteArtifactStore(store_root) as store:
        digest = store.register_preset(preset)
        assert digest == sha256_canonical(preset)
        assert store.register_preset(preset) == digest
    with SqliteArtifactStore(store_root) as reopened:
        assert reopened.get_preset("baseline", "1.0.0") == preset


def test_preset_same_version_with_different_digest_conflicts(store: SqliteArtifactStore) -> None:
    original = build_preset()
    store.register_preset(original)
    with pytest.raises(ArtifactIntegrityError) as excinfo:
        store.register_preset(
            ScenarioPreset(preset_id="baseline", version="1.0.0", remove_ids={"nodes": ("other",)})
        )
    assert excinfo.value.http_status == 409
    assert store.get_preset("baseline", "1.0.0") == original


def test_list_presets_is_sorted_and_missing_preset_raises_404(
    store: SqliteArtifactStore,
) -> None:
    second = build_preset("alpha", "2.0.0")
    first = build_preset("alpha", "1.0.0")
    zeta = build_preset("zeta")
    for preset in (second, zeta, first):
        store.register_preset(preset)

    assert store.list_presets() == [
        ("alpha", "1.0.0", sha256_canonical(first)),
        ("alpha", "2.0.0", sha256_canonical(second)),
        ("zeta", "1.0.0", sha256_canonical(zeta)),
    ]
    with pytest.raises(ResourceNotFoundError) as excinfo:
        store.get_preset("alpha", "3.0.0")
    assert excinfo.value.http_status == 404


def test_plugin_round_trip_and_immutable_version(store_root: Path) -> None:
    manifest = build_plugin_manifest()
    with SqliteArtifactStore(store_root) as store:
        digest = store.register_plugin(manifest)
        assert digest == sha256_canonical(manifest)
        assert store.register_plugin(manifest) == digest

        with pytest.raises(ArtifactIntegrityError) as excinfo:
            store.register_plugin(build_plugin_manifest(requires_gpu=True))
        assert excinfo.value.http_status == 409
        with pytest.raises(ResourceNotFoundError) as missing:
            store.get_plugin("antenna.custom", "2.0.0")
        assert missing.value.http_status == 404
    with SqliteArtifactStore(store_root) as reopened:
        assert reopened.get_plugin("antenna.custom", "1.0.0") == manifest


# ---------------------------------------------------------------------------
# materialization cache
# ---------------------------------------------------------------------------


def test_all_eight_tables_survive_a_reconnect_with_exact_round_trips(
    store_root: Path,
) -> None:
    preset = build_preset("full", "1.0.0")
    manifest = build_plugin_manifest("antenna.full", "1.0.0")
    plan = build_build_plan(build_scenario("full"))
    experiment = build_experiment("exp-full")
    parent = build_run_manifest("run-parent", plan, experiment_id="exp-full")
    job = build_job(
        "job-full", "idem-full", status=JobStatus.RUNNING, result={"run_id": "run-parent"}
    )
    with SqliteArtifactStore(store_root) as store:
        store.register_preset(preset)
        store.register_plugin(manifest)
        asset = build_asset(store, "asset-full", "7", unit_map={"x_m": "m"}, source_note="full")
        store.register_asset(asset)
        artifact = _cache_artifact(store, rows=5)
        store.put_cached_ir(artifact, "antenna.full", "1.0.0", "cpu-generic")
        store.save_build_plan(plan)
        store.save_experiment(experiment, "running")
        store.save_run_manifest(parent)
        store.save_job(job)

    with SqliteArtifactStore(store_root) as reopened:
        assert reopened.get_asset("asset-full", "7") == asset
        assert reopened.get_preset("full", "1.0.0") == preset
        assert reopened.get_plugin("antenna.full", "1.0.0") == manifest
        cached = reopened.get_cached_ir(artifact.cache_key_sha256)
        assert cached == artifact.model_copy(update={"cache_hit": True})
        assert reopened.get_build_plan(plan.build_plan_digest) == plan
        assert reopened.get_experiment("exp-full") == (experiment, "running")
        assert reopened.get_run_manifest("run-parent") == parent
        assert reopened.get_job("job-full") == job


@pytest.mark.parametrize(
    ("lookup", "arguments"),
    [
        ("get_asset", ("ghost", "1")),
        ("get_preset", ("ghost", "1")),
        ("get_plugin", ("ghost", "1")),
        ("get_build_plan", ("f" * 64,)),
        ("get_run_manifest", ("ghost",)),
        ("get_job", ("ghost",)),
    ],
)
def test_looking_up_a_missing_entity_raises_resource_not_found(
    store: SqliteArtifactStore, lookup: str, arguments: tuple[str, ...]
) -> None:
    with pytest.raises(ResourceNotFoundError) as excinfo:
        getattr(store, lookup)(*arguments)
    assert excinfo.value.http_status == 404
    assert excinfo.value.error_code == "RESOURCE_NOT_FOUND"


def _cache_artifact(
    store: SqliteArtifactStore, *, rows: int = 4, cache_key: str | None = None
) -> MaterializedIrArtifact:
    uri, digest = store.put_bytes(IR_CATEGORY, parquet_bytes(rows, tag="ir"), ".parquet")
    return MaterializedIrArtifact(
        ir_id=f"per_lookup_table:{digest[:16]}",
        kind=MaterializedIrKind.PER_LOOKUP_TABLE,
        cache_key_sha256=cache_key or sha256_canonical({"key": rows}),
        artifact_sha256=digest,
        uri=uri,
    )


def test_cached_ir_round_trip_reports_cache_hit_and_persists(store_root: Path) -> None:
    with SqliteArtifactStore(store_root) as store:
        store.register_plugin(build_plugin_manifest())
        artifact = _cache_artifact(store)
        store.put_cached_ir(artifact, "antenna.custom", "1.0.0", "cpu-generic")
        store.put_cached_ir(artifact, "antenna.custom", "1.0.0", "cpu-generic")

    with SqliteArtifactStore(store_root) as reopened:
        cached = reopened.get_cached_ir(artifact.cache_key_sha256)
        assert cached == artifact.model_copy(update={"cache_hit": True})
        assert reopened.get_cached_ir(sha256_canonical({"key": "absent"})) is None


def test_put_cached_ir_requires_a_registered_plugin(store: SqliteArtifactStore) -> None:
    artifact = _cache_artifact(store)
    with pytest.raises(ResourceNotFoundError) as excinfo:
        store.put_cached_ir(artifact, "antenna.custom", "1.0.0", "cpu-generic")
    assert excinfo.value.http_status == 404


def test_reading_cached_ir_detects_a_tampered_parquet(store: SqliteArtifactStore) -> None:
    store.register_plugin(build_plugin_manifest())
    artifact = _cache_artifact(store)
    store.put_cached_ir(artifact, "antenna.custom", "1.0.0", "cpu-generic")
    _flip_one_byte(store.verify_file_sha256(artifact.uri, artifact.artifact_sha256))

    with pytest.raises(ArtifactIntegrityError) as excinfo:
        store.get_cached_ir(artifact.cache_key_sha256)
    assert excinfo.value.http_status == 409


def test_put_cached_ir_rejects_artifact_bytes_that_do_not_match_their_digest(
    store: SqliteArtifactStore,
) -> None:
    store.register_plugin(build_plugin_manifest())
    artifact = _cache_artifact(store)
    _flip_one_byte(store.verify_file_sha256(artifact.uri, artifact.artifact_sha256))

    with pytest.raises(ArtifactIntegrityError):
        store.put_cached_ir(artifact, "antenna.custom", "1.0.0", "cpu-generic")


def test_put_cached_ir_replaces_a_stale_entry_under_the_same_cache_key(
    store: SqliteArtifactStore,
) -> None:
    store.register_plugin(build_plugin_manifest())
    stale = _cache_artifact(store, rows=4)
    refreshed = _cache_artifact(store, rows=8, cache_key=stale.cache_key_sha256)
    store.put_cached_ir(stale, "antenna.custom", "1.0.0", "cpu-generic")

    store.put_cached_ir(refreshed, "antenna.custom", "1.0.0", "cuda-rtx5090")

    cached = store.get_cached_ir(stale.cache_key_sha256)
    assert cached is not None
    assert (cached.uri, cached.artifact_sha256) == (refreshed.uri, refreshed.artifact_sha256)


# ---------------------------------------------------------------------------
# build plans, experiments, runs, jobs
# ---------------------------------------------------------------------------


def test_build_plan_round_trip_is_idempotent_and_immutable_per_digest(store_root: Path) -> None:
    plan = build_build_plan(build_scenario())
    with SqliteArtifactStore(store_root) as store:
        store.save_build_plan(plan)
        store.save_build_plan(plan)
        with pytest.raises(ArtifactIntegrityError) as excinfo:
            store.save_build_plan(build_build_plan(build_scenario(), creation_order=("n1", "n0")))
        assert excinfo.value.http_status == 409
    with SqliteArtifactStore(store_root) as reopened:
        assert reopened.get_build_plan(plan.build_plan_digest) == plan
        with pytest.raises(ResourceNotFoundError) as missing:
            reopened.get_build_plan("f" * 64)
        assert missing.value.http_status == 404


def test_experiment_round_trip_and_status_update(store_root: Path) -> None:
    experiment = build_experiment()
    with SqliteArtifactStore(store_root) as store:
        store.save_experiment(experiment, "pending")
        store.update_experiment_status("exp-1", "running")
        store.update_experiment_status("exp-1", "succeeded")
        with pytest.raises(ResourceNotFoundError) as excinfo:
            store.update_experiment_status("missing", "running")
        assert excinfo.value.http_status == 404
    with SqliteArtifactStore(store_root) as reopened:
        assert reopened.get_experiment("exp-1") == (experiment, "succeeded")
        assert reopened.list_experiments() == [("exp-1", "succeeded")]


def test_run_manifest_round_trip_listing_and_foreign_keys(store_root: Path) -> None:
    plan = build_build_plan(build_scenario())
    experiment = build_experiment()
    parent = build_run_manifest("run-0", plan, experiment_id="exp-1")
    child = build_run_manifest(
        "run-1",
        plan,
        experiment_id="exp-1",
        parent_run_id="run-0",
        runner_state=RunnerState.RUNNING,
    )
    with SqliteArtifactStore(store_root) as store:
        store.save_build_plan(plan)
        store.save_experiment(experiment, "running")

        # Foreign keys are live on the store's own connection.
        with pytest.raises(ResourceNotFoundError, match="build_plan"):
            store.save_run_manifest(
                build_run_manifest("x", build_build_plan(build_scenario("other")))
            )
        with pytest.raises(ResourceNotFoundError, match="experiment"):
            store.save_run_manifest(build_run_manifest("x", plan, experiment_id="ghost"))
        with pytest.raises(ResourceNotFoundError, match="parent"):
            store.save_run_manifest(build_run_manifest("x", plan, parent_run_id="ghost"))

        store.save_run_manifest(parent)
        store.save_run_manifest(child)

    with SqliteArtifactStore(store_root) as reopened:
        assert reopened.get_run_manifest("run-1") == child
        assert reopened.get_run_manifest("run-0") == parent
        assert reopened.list_runs() == [parent, child]
        assert reopened.list_runs(experiment_id="exp-1") == [parent, child]
        assert reopened.list_runs(experiment_id="ghost") == []
        with pytest.raises(ResourceNotFoundError) as missing:
            reopened.get_run_manifest("ghost")
        assert missing.value.http_status == 404


def test_job_round_trip_update_and_idempotency_conflict(store_root: Path) -> None:
    updated = build_job("job-1", "idem-1", status=JobStatus.RUNNING, result={"run_id": "run-9"})
    with SqliteArtifactStore(store_root) as store:
        store.save_job(build_job("job-1", "idem-1"))
        store.save_job(updated)

        with pytest.raises(IdempotencyConflictError) as excinfo:
            store.save_job(build_job("job-2", "idem-1"))
        assert excinfo.value.http_status == 409
        assert excinfo.value.details["idempotency_key"] == "idem-1"

        assert store.get_job("job-1") == updated
        assert store.get_job_by_idempotency_key("idem-1") == updated
        assert store.get_job_by_idempotency_key("absent") is None
        with pytest.raises(ResourceNotFoundError) as missing:
            store.get_job("job-2")
        assert missing.value.http_status == 404
    with SqliteArtifactStore(store_root) as reopened:
        assert reopened.get_job("job-1") == updated


def test_job_idempotency_key_cannot_be_rebound_to_another_job(
    store: SqliteArtifactStore,
) -> None:
    store.save_job(build_job("job-1", "idem-1"))
    with pytest.raises(IdempotencyConflictError):
        store.save_job(build_job("job-1", "idem-other"))


def test_schema_applies_frozen_ddl_with_eight_tables(store: SqliteArtifactStore) -> None:
    with closing(sqlite3.connect(store.db_path)) as raw:
        tables = {
            row[0]
            for row in raw.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert tables >= ALL_TABLES


# ---------------------------------------------------------------------------
# concurrency: one idempotency key, many writers
# ---------------------------------------------------------------------------


def _try_save_job(store: SqliteArtifactStore, job_id: str) -> bool:
    try:
        store.save_job(build_job(job_id, "shared-key"))
    except IdempotencyConflictError:
        return False
    return True


def test_concurrent_threads_submitting_one_idempotency_key_admit_exactly_one_job(
    store: SqliteArtifactStore,
) -> None:
    attempts = 24
    with ThreadPoolExecutor(max_workers=attempts) as pool:
        outcomes = list(pool.map(lambda i: _try_save_job(store, f"job-{i}"), range(attempts)))

    assert outcomes.count(True) == 1
    winner = store.get_job_by_idempotency_key("shared-key")
    assert winner is not None and winner.job_id == f"job-{outcomes.index(True)}"


def test_concurrent_threads_put_the_same_bytes_once(store: SqliteArtifactStore) -> None:
    data = parquet_bytes(7)
    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(
            pool.map(lambda _: store.put_bytes(IR_CATEGORY, data, ".parquet"), range(16))
        )

    assert len(set(results)) == 1
    uri, digest = results[0]
    assert store.verify_file_sha256(uri, digest).read_bytes() == data
    object_dir = store.root.joinpath(uri).parent
    assert [path.name for path in object_dir.iterdir()] == [f"{digest}.parquet"]


_PROCESS_PROGRAM = """
import sys
from wsim.contracts import IdempotencyConflictError, JobRecord
from wsim.store import SqliteArtifactStore

root, job_id = sys.argv[1], sys.argv[2]
store = SqliteArtifactStore(root)
try:
    store.save_job(JobRecord(job_id=job_id, idempotency_key="shared-key", job_kind="single_run"))
    outcome = "admitted"
except IdempotencyConflictError:
    outcome = "conflict"
finally:
    store.close()
print(outcome)
"""


def test_concurrent_processes_share_one_authoritative_store(store_root: Path) -> None:
    workers = 6
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", _PROCESS_PROGRAM, str(store_root), f"proc-job-{index}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for index in range(workers)
    ]
    outputs: list[tuple[str, str]] = []
    for process in processes:
        stdout, stderr = process.communicate(timeout=120)
        assert process.returncode == 0, stderr
        outputs.append((stdout, stderr))
    outcomes = [stdout.strip().splitlines()[-1] for stdout, _ in outputs]

    assert outcomes.count("admitted") == 1
    assert outcomes.count("conflict") == workers - 1
    with SqliteArtifactStore(store_root) as store:
        winner = store.get_job_by_idempotency_key("shared-key")
        assert winner is not None and winner.job_id.startswith("proc-job-")


def test_openers_that_find_a_run_column_missing_do_not_both_add_it(
    store_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On every open, steps read the columns a table has and add the ones a later release gave
    it, among them the two Data Origin (ADR-0016) gave a run. Two openers of one store that both
    find the same column missing would both add it, and the second would fail on a duplicate
    column name. The steps run under the write lock: the second opener waits for the first, and
    then finds the column there, so exactly one of the two adds it.

    The schedule is forced. An opener about to add the first of the run's new columns waits,
    for a moment, for the other opener to come to the same statement. Only an opener that read
    the columns while another was adding them can be met there; under the lock the wait always
    ends by itself, and one opener alone adds the column."""
    both_about_to_add = threading.Barrier(2)
    added_by: list[int] = []
    connect = sqlite3.connect

    def connect_and_wait_before_adding(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        conn: sqlite3.Connection = connect(*args, **kwargs)

        def wait_for_the_other_opener(statement: str) -> None:
            if statement.startswith("ALTER TABLE runs ADD COLUMN tracers"):
                added_by.append(threading.get_ident())
                # The other opener cannot arrive while this one holds the write lock, so the
                # wait always ends by itself: it is what leaves exactly one opener adding.
                with suppress(threading.BrokenBarrierError):
                    both_about_to_add.wait(timeout=1.0)

        conn.set_trace_callback(wait_for_the_other_opener)
        return conn

    monkeypatch.setattr(sqlite3, "connect", connect_and_wait_before_adding)

    def open_and_close(_: int) -> None:
        with SqliteArtifactStore(store_root):
            pass

    with ThreadPoolExecutor(max_workers=2) as pool:
        openings = [pool.submit(open_and_close, index) for index in range(2)]
        for opening in openings:
            opening.result()

    assert len(added_by) == 1
    with SqliteArtifactStore(store_root) as store, closing(sqlite3.connect(store.db_path)) as raw:
        columns = [row[1] for row in raw.execute("PRAGMA table_info(runs)")]
    assert columns.count("tracers") == 1
    assert columns.count("tracer_fallback_reasons") == 1


def test_closed_store_reports_a_clear_error(store_root: Path) -> None:
    store = SqliteArtifactStore(store_root)
    store.close()
    with pytest.raises(WsimError, match="closed"):
        store.list_presets()
