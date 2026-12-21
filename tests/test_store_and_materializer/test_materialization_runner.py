"""Boundary tests for the ``MaterializationRunner`` and its content-addressed cache."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest

from wsim.contracts import (
    ArtifactIntegrityError,
    CollectedDataAsset,
    MaterializationCacheKey,
    MaterializedIrKind,
    PluginKind,
    PluginManifest,
    SchemaValidationError,
    SemanticValidationError,
    WsimError,
    sha256_canonical,
)
from wsim.contracts.protocols import DeterministicRng, Materializer
from wsim.materializer import MaterializationRunner, write_ir_parquet
from wsim.store import SqliteArtifactStore

from .conftest import build_asset, build_plugin_manifest

_MATERIALIZER_PROTOCOL: type[Materializer] = MaterializationRunner


class AntennaPlugin:
    """A pure ``MaterializedPlugin``: a deterministic gain grid that depends on every input."""

    kind = MaterializedIrKind.ANTENNA_GAIN_GRID

    def __init__(self, *, gain_column: str = "gain_db") -> None:
        self.calls = 0
        self.rng_stream_ids: list[str] = []
        self.work_dirs: list[Path] = []
        self.gain_column = gain_column

    def materialize(
        self,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        rng: DeterministicRng,
        out_dir: Path,
    ) -> tuple[MaterializedIrKind, Path, str]:
        self.calls += 1
        self.rng_stream_ids.append(rng.stream_id)
        self.work_dirs.append(out_dir)
        # Every cache key component leaves a trace in the produced bytes.
        upstream_term = sum(int(asset.sha256[:2], 16) for asset in upstream_assets.values())
        base = 12.0 + float(params.get("tilt_db", 0.0)) + rng.uniform(-1.0, 1.0) + upstream_term
        rows = [
            (theta, phi, base - 0.01 * phi) for theta in (0.0, 90.0, 180.0) for phi in (0.0, 180.0)
        ]
        table = pa.table(
            {
                "theta_deg": [row[0] for row in rows],
                "phi_deg": [row[1] for row in rows],
                self.gain_column: [row[2] for row in rows],
            }
        )
        path = out_dir / "antenna.parquet"
        write_ir_parquet(self.kind, table, path)
        return self.kind, path, "1.0"


class PerPlugin(AntennaPlugin):
    """Writes a valid PER table while the manifest promises an antenna grid."""

    kind = MaterializedIrKind.PER_LOOKUP_TABLE

    def materialize(
        self,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        rng: DeterministicRng,
        out_dir: Path,
    ) -> tuple[MaterializedIrKind, Path, str]:
        self.calls += 1
        table = pa.table(
            {"mcs": pa.array([0, 0], pa.int32()), "snr_db": [0.0, 5.0], "per": [1.0, 0.2]}
        )
        path = out_dir / "per.parquet"
        write_ir_parquet(self.kind, table, path)
        return self.kind, path, "1.0"


def _resolve(
    runner: MaterializationRunner,
    plugin: AntennaPlugin,
    manifest: PluginManifest,
    **overrides: Any,
) -> Any:
    arguments: dict[str, Any] = {
        "plugin": plugin,
        "manifest": manifest,
        "params": {"tilt_db": 3.0},
        "upstream_assets": {},
        "seed": 42,
    }
    arguments.update(overrides)
    return runner.resolve_or_materialize(**arguments)


def _cache_key_of(manifest: PluginManifest, **overrides: Any) -> str:
    arguments: dict[str, Any] = {"params": {"tilt_db": 3.0}, "upstream_assets": {}, "seed": 42}
    arguments.update(overrides)
    return sha256_canonical(MaterializationRunner.cache_key(manifest, **arguments))


# ---------------------------------------------------------------------------
# cache hit / miss
# ---------------------------------------------------------------------------


def test_first_call_materializes_and_an_identical_second_call_hits_the_cache(
    store: SqliteArtifactStore,
) -> None:
    plugin = AntennaPlugin()
    manifest = build_plugin_manifest()
    runner = MaterializationRunner(store)

    first = _resolve(runner, plugin, manifest)
    second = _resolve(runner, plugin, manifest)

    assert first.cache_hit is False and plugin.calls == 1
    assert second.cache_hit is True and plugin.calls == 1
    assert (second.ir_id, second.artifact_sha256, second.uri, second.cache_key_sha256) == (
        first.ir_id,
        first.artifact_sha256,
        first.uri,
        first.cache_key_sha256,
    )
    assert store.verify_file_sha256(first.uri, first.artifact_sha256).is_file()


def test_cache_survives_a_new_runner_and_a_store_reconnect(store_root: Path) -> None:
    plugin = AntennaPlugin()
    manifest = build_plugin_manifest()
    with SqliteArtifactStore(store_root) as store:
        first = _resolve(MaterializationRunner(store), plugin, manifest)

    with SqliteArtifactStore(store_root) as reopened:
        second = _resolve(MaterializationRunner(reopened), plugin, manifest)

    assert second == first.model_copy(update={"cache_hit": True})
    assert plugin.calls == 1


@pytest.mark.parametrize(
    ("changed", "manifest"),
    [
        ({"params": {"tilt_db": 4.0}}, build_plugin_manifest()),
        ({"seed": 43}, build_plugin_manifest()),
        ({"hardware_profile_tag": "cuda-rtx5090"}, build_plugin_manifest()),
        ({}, build_plugin_manifest(version="1.1.0")),
    ],
    ids=["params", "seed", "hardware_profile_tag", "plugin_version"],
)
def test_changing_any_cache_key_component_recomputes(
    store: SqliteArtifactStore,
    changed: dict[str, Any],
    manifest: PluginManifest,
) -> None:
    runner = MaterializationRunner(store)
    baseline = AntennaPlugin()
    first = _resolve(runner, baseline, build_plugin_manifest())
    other = AntennaPlugin()

    second = _resolve(runner, other, manifest, **changed)

    assert second.cache_hit is False and other.calls == 1
    assert second.cache_key_sha256 != first.cache_key_sha256


def test_cache_key_covers_the_dependency_lock_hash(store: SqliteArtifactStore) -> None:
    arguments: dict[str, Any] = {"params": {"tilt_db": 3.0}, "upstream_assets": {}, "seed": 42}
    pinned = MaterializationRunner.cache_key(build_plugin_manifest(), **arguments)
    relocked = MaterializationRunner.cache_key(
        build_plugin_manifest(dependencies_lock_hash="lock-" + "b" * 63), **arguments
    )
    same = MaterializationRunner.cache_key(build_plugin_manifest(requires_gpu=True), **arguments)

    assert sha256_canonical(relocked) != sha256_canonical(pinned)
    # Fields outside the frozen key model (such as requires_gpu) do not address the cache.
    assert sha256_canonical(same) == sha256_canonical(pinned)


def test_a_plugin_version_is_refused_under_a_second_manifest_before_any_compute(
    store: SqliteArtifactStore,
) -> None:
    plugin = AntennaPlugin()
    runner = MaterializationRunner(store)
    _resolve(runner, plugin, build_plugin_manifest())
    relocked = build_plugin_manifest(dependencies_lock_hash="lock-" + "b" * 63)

    with pytest.raises(ArtifactIntegrityError) as excinfo:
        _resolve(runner, plugin, relocked, seed=99)
    assert excinfo.value.http_status == 409
    assert plugin.calls == 1


def test_upstream_asset_content_is_part_of_the_cache_key(store: SqliteArtifactStore) -> None:
    plugin = AntennaPlugin()
    runner = MaterializationRunner(store)
    manifest = build_plugin_manifest()
    asset = build_asset(store, "traj", "1")
    # The same bytes under another identity: content is what the cache addresses.
    same_content = asset.model_copy(update={"asset_id": "other-id", "version": "2"})
    changed = build_asset(store, "traj", "1", rows=8)

    first = _resolve(runner, plugin, manifest, upstream_assets={"traj": asset})
    hit = _resolve(runner, plugin, manifest, upstream_assets={"traj": same_content})
    recomputed = _resolve(runner, plugin, manifest, upstream_assets={"traj": changed})

    assert hit.cache_hit is True and hit.artifact_sha256 == first.artifact_sha256
    assert recomputed.cache_hit is False
    assert recomputed.artifact_sha256 != first.artifact_sha256
    assert plugin.calls == 2


def test_no_cache_recomputes_and_leaves_a_usable_cache_entry(store: SqliteArtifactStore) -> None:
    plugin = AntennaPlugin()
    manifest = build_plugin_manifest()
    runner = MaterializationRunner(store)
    first = _resolve(runner, plugin, manifest)

    forced = _resolve(runner, plugin, manifest, no_cache=True)
    afterwards = _resolve(runner, plugin, manifest)

    assert forced.cache_hit is False and plugin.calls == 2
    assert forced.artifact_sha256 == first.artifact_sha256
    assert afterwards.cache_hit is True and plugin.calls == 2


def test_corrupted_cached_file_is_rejected_with_artifact_integrity_error(
    store: SqliteArtifactStore,
) -> None:
    plugin = AntennaPlugin()
    runner = MaterializationRunner(store)
    artifact = _resolve(runner, plugin, build_plugin_manifest())
    path = store.verify_file_sha256(artifact.uri, artifact.artifact_sha256)
    raw = bytearray(path.read_bytes())
    raw[len(raw) // 2] ^= 0x01
    path.write_bytes(bytes(raw))

    with pytest.raises(ArtifactIntegrityError) as excinfo:
        _resolve(runner, plugin, build_plugin_manifest())
    assert excinfo.value.http_status == 409
    assert plugin.calls == 1


def test_deleted_cached_file_is_reported_as_an_integrity_failure(
    store: SqliteArtifactStore,
) -> None:
    plugin = AntennaPlugin()
    runner = MaterializationRunner(store)
    artifact = _resolve(runner, plugin, build_plugin_manifest())
    store.verify_file_sha256(artifact.uri, artifact.artifact_sha256).unlink()

    with pytest.raises(ArtifactIntegrityError) as excinfo:
        _resolve(runner, plugin, build_plugin_manifest())
    assert excinfo.value.http_status == 409


# ---------------------------------------------------------------------------
# cache key composition
# ---------------------------------------------------------------------------


def test_cache_key_is_the_canonical_digest_of_the_frozen_key_model(
    store: SqliteArtifactStore,
) -> None:
    manifest = build_plugin_manifest()
    artifact = _resolve(MaterializationRunner(store), AntennaPlugin(), manifest, seed=7)

    expected_key = MaterializationCacheKey(
        plugin_id="antenna.custom",
        plugin_version="1.0.0",
        dependencies_lock_hash=manifest.dependencies_lock_hash,
        canonical_params_sha256=sha256_canonical({"tilt_db": 3.0}),
        upstream_asset_digests=(),
        materialization_seed=7,
        hardware_profile_tag="cpu-generic",
    )
    assert artifact.cache_key_sha256 == sha256_canonical(expected_key)


def test_cache_key_ignores_dictionary_insertion_order(store: SqliteArtifactStore) -> None:
    plugin = AntennaPlugin()
    runner = MaterializationRunner(store)
    manifest = build_plugin_manifest()
    first = runner.resolve_or_materialize(plugin, manifest, {"tilt_db": 1.0, "beams": 8}, {}, 42)
    second = runner.resolve_or_materialize(plugin, manifest, {"beams": 8, "tilt_db": 1.0}, {}, 42)

    assert second.cache_hit is True and plugin.calls == 1
    assert second.cache_key_sha256 == first.cache_key_sha256


def test_each_upstream_asset_contributes_its_own_digest_to_the_key(
    store: SqliteArtifactStore,
) -> None:
    manifest = build_plugin_manifest()
    first = build_asset(store, "a", "1")
    second = build_asset(store, "b", "1", rows=5)
    alone = MaterializationRunner.cache_key(
        manifest, {"tilt_db": 3.0}, {"a": first}, 42, "cpu-generic"
    )
    both = MaterializationRunner.cache_key(
        manifest, {"tilt_db": 3.0}, {"a": first, "b": second}, 42, "cpu-generic"
    )
    reordered = MaterializationRunner.cache_key(
        manifest, {"tilt_db": 3.0}, {"b": second, "a": first}, 42, "cpu-generic"
    )

    assert len(alone.upstream_asset_digests) == 1
    assert both.upstream_asset_digests == reordered.upstream_asset_digests
    assert both.upstream_asset_digests != alone.upstream_asset_digests


# ---------------------------------------------------------------------------
# plugin contract enforcement
# ---------------------------------------------------------------------------


def test_manifest_must_belong_to_a_materialized_plugin(store: SqliteArtifactStore) -> None:
    runner = MaterializationRunner(store)
    control_policy = build_plugin_manifest(kind=PluginKind.CONTROL_POLICY)
    with pytest.raises(SemanticValidationError, match="materialized_model"):
        _resolve(runner, AntennaPlugin(), control_policy)


def test_plugin_output_kind_must_match_the_manifest_declaration(
    store: SqliteArtifactStore,
) -> None:
    manifest = build_plugin_manifest(produces_ir_kind=MaterializedIrKind.ANTENNA_GAIN_GRID)
    plugin = PerPlugin()
    with pytest.raises(SemanticValidationError, match="per_lookup_table"):
        _resolve(MaterializationRunner(store), plugin, manifest)
    assert plugin.calls == 1
    assert store.get_cached_ir(_cache_key_of(manifest)) is None


def test_plugin_output_is_validated_before_it_is_cached(store: SqliteArtifactStore) -> None:
    manifest = build_plugin_manifest()
    broken = AntennaPlugin(gain_column="gain")  # not the canonical column name
    with pytest.raises(SchemaValidationError, match="gain_db") as excinfo:
        _resolve(MaterializationRunner(store), broken, manifest)
    assert excinfo.value.http_status == 400
    assert broken.calls == 1
    assert store.get_cached_ir(_cache_key_of(manifest)) is None


def test_plugin_must_declare_a_supported_ir_schema_version(
    store: SqliteArtifactStore,
) -> None:
    class FutureVersionPlugin(AntennaPlugin):
        def materialize(
            self,
            params: dict[str, Any],
            upstream_assets: dict[str, CollectedDataAsset],
            rng: DeterministicRng,
            out_dir: Path,
        ) -> tuple[MaterializedIrKind, Path, str]:
            kind, path, _ = super().materialize(params, upstream_assets, rng, out_dir)
            return kind, path, "2.0"

    manifest = build_plugin_manifest()
    with pytest.raises(SchemaValidationError, match="ir_schema_version"):
        _resolve(MaterializationRunner(store), FutureVersionPlugin(), manifest)
    assert store.get_cached_ir(_cache_key_of(manifest)) is None


def test_plugin_that_produces_no_file_is_a_platform_error(store: SqliteArtifactStore) -> None:
    class VanishingPlugin(AntennaPlugin):
        def materialize(
            self,
            params: dict[str, Any],
            upstream_assets: dict[str, CollectedDataAsset],
            rng: DeterministicRng,
            out_dir: Path,
        ) -> tuple[MaterializedIrKind, Path, str]:
            self.calls += 1
            return self.kind, out_dir / "never-written.parquet", "1.0"

    with pytest.raises(WsimError, match="never-written"):
        _resolve(MaterializationRunner(store), VanishingPlugin(), build_plugin_manifest())


# ---------------------------------------------------------------------------
# provenance recorded by the runner
# ---------------------------------------------------------------------------


def test_runner_registers_the_plugin_and_persists_a_verifiable_cache_row(
    store_root: Path,
) -> None:
    manifest = build_plugin_manifest()
    with SqliteArtifactStore(store_root) as store:
        artifact = _resolve(MaterializationRunner(store), AntennaPlugin(), manifest)

    with SqliteArtifactStore(store_root) as reopened:
        assert reopened.get_plugin("antenna.custom", "1.0.0") == manifest
        cached = reopened.get_cached_ir(artifact.cache_key_sha256)
        assert cached is not None and cached.artifact_sha256 == artifact.artifact_sha256


def test_ir_id_is_derived_from_kind_and_artifact_digest(store: SqliteArtifactStore) -> None:
    artifact = _resolve(MaterializationRunner(store), AntennaPlugin(), build_plugin_manifest())
    assert artifact.ir_id == f"antenna_gain_grid:{artifact.artifact_sha256[:16]}"
    assert artifact.kind is MaterializedIrKind.ANTENNA_GAIN_GRID
    assert artifact.ir_schema_version == "1.0"


def test_plugin_receives_a_rng_stream_named_after_the_plugin_version(
    store: SqliteArtifactStore,
) -> None:
    plugin = AntennaPlugin()
    runner = MaterializationRunner(store)
    manifest = build_plugin_manifest()
    _resolve(runner, plugin, manifest)
    _resolve(runner, plugin, manifest, no_cache=True)

    assert plugin.rng_stream_ids == ["materialize/antenna.custom@1.0.0"] * 2


def test_work_directories_are_removed_after_materialization(
    store: SqliteArtifactStore, tmp_path: Path
) -> None:
    work_root = tmp_path / "materialization-work"
    plugin = AntennaPlugin()
    runner = MaterializationRunner(store, work_root=work_root)

    _resolve(runner, plugin, build_plugin_manifest())

    assert not plugin.work_dirs[0].exists()
    assert list(work_root.iterdir()) == []


def test_concurrent_materialization_of_one_key_leaves_one_consistent_cache_entry(
    store: SqliteArtifactStore,
) -> None:
    plugin = AntennaPlugin()
    manifest = build_plugin_manifest()
    runner = MaterializationRunner(store)

    with ThreadPoolExecutor(max_workers=8) as pool:
        artifacts = list(pool.map(lambda _: _resolve(runner, plugin, manifest), range(8)))

    assert {artifact.cache_key_sha256 for artifact in artifacts} == {artifacts[0].cache_key_sha256}
    assert {artifact.artifact_sha256 for artifact in artifacts} == {artifacts[0].artifact_sha256}
    # Racing callers may all compute, or some may see the first result, but never more than 8.
    assert 1 <= plugin.calls <= 8
    cached = store.get_cached_ir(artifacts[0].cache_key_sha256)
    assert cached is not None and cached.artifact_sha256 == artifacts[0].artifact_sha256
