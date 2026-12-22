"""``MaterializationRunner``: run pure ``Materialized Plugin`` modules behind a cache.

A ``Materialized Plugin`` must be a pure function of ``(params, upstream assets, seed)``.
The runner turns that into a content-addressed cache:

1. Build a :class:`MaterializationCacheKey` from the plugin identity, its dependency lock,
   the canonical params digest, the upstream asset digests, the seed, and the hardware
   profile, then hash it with ``sha256_canonical``.
2. Unless ``no_cache`` is set, return the cached artifact for that key (``cache_hit=True``).
   The store has already verified the cached bytes against their ``sha256``.
3. Otherwise give the plugin a private work directory and a deterministic RNG stream,
   validate what it produced as a canonical ``Materialized IR``, store the bytes in the
   content-addressed object store, and record the cache entry.

Before the plugin runs (step 3 only — never on a cache hit, where the plugin does not run
at all), the runner offers the plugin the store through the optional ``bind_store(store)``
hook. A registry is built before any store exists, so a plugin that must read its upstream
assets' bytes — a replay of a registered asset, say — cannot receive a store at construction
time; it binds the runner's store there and then reads every asset through the store's public
seam (``ArtifactStore.verify_file_sha256``), which refuses damaged bytes at the read. A plugin
without the hook is unaffected.

Nothing is cached for a plugin whose output fails validation, so a bad plugin can never
poison the cache.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from wsim.contracts import (
    CollectedDataAsset,
    MaterializationCacheKey,
    MaterializedIrArtifact,
    MaterializedIrKind,
    PluginManifest,
    SchemaValidationError,
    SemanticValidationError,
    WsimError,
    sha256_canonical,
)
from wsim.contracts.enums import PluginKind
from wsim.contracts.protocols import ArtifactStore, MaterializedPlugin, Materializer
from wsim.materializer.ir_formats import read_ir_parquet
from wsim.store.rng import SeededRng

#: Object-store category that holds every ``Materialized IR`` file.
IR_CATEGORY = "ir"
IR_ID_DIGEST_CHARS = 16


class MaterializationRunner(Materializer):
    """Resolve a ``Materialized Plugin`` invocation to a verified ``MaterializedIrArtifact``."""

    def __init__(self, store: ArtifactStore, *, work_root: Path | None = None) -> None:
        """Bind the runner to ``store``; plugin work directories live under ``work_root``."""
        self._store = store
        self._work_root = None if work_root is None else Path(work_root)
        if self._work_root is not None:
            self._work_root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def cache_key(
        manifest: PluginManifest,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        seed: int,
        hardware_profile_tag: str = "cpu-generic",
    ) -> MaterializationCacheKey:
        """Build the frozen cache key model of one plugin invocation.

        Parameters and upstream assets are hashed canonically and assets are ordered by
        name, so dictionary insertion order never changes the key. An upstream asset is
        represented by its name and its content digest.
        """
        upstream_digests = tuple(
            sha256_canonical([name, asset.sha256])
            for name, asset in sorted(upstream_assets.items())
        )
        return MaterializationCacheKey(
            plugin_id=manifest.plugin_id,
            plugin_version=manifest.version,
            dependencies_lock_hash=manifest.dependencies_lock_hash,
            canonical_params_sha256=sha256_canonical(params),
            upstream_asset_digests=upstream_digests,
            materialization_seed=seed,
            hardware_profile_tag=hardware_profile_tag,
        )

    def resolve_or_materialize(
        self,
        plugin: MaterializedPlugin,
        manifest: PluginManifest,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        seed: int,
        hardware_profile_tag: str = "cpu-generic",
        no_cache: bool = False,
    ) -> MaterializedIrArtifact:
        """Return the IR artifact of one plugin invocation, computing it only when needed.

        ``no_cache=True`` skips the lookup and runs the plugin again; the fresh result
        replaces the cache entry under the same key.
        """
        if manifest.kind is not PluginKind.MATERIALIZED_MODEL:
            raise SemanticValidationError(
                f"plugin ({manifest.plugin_id}, {manifest.version}) has kind"
                f" {manifest.kind.value}; only {PluginKind.MATERIALIZED_MODEL.value} plugins"
                " can be materialized",
                details={
                    "plugin_id": manifest.plugin_id,
                    "plugin_version": manifest.version,
                    "kind": manifest.kind.value,
                },
            )
        key = self.cache_key(manifest, params, upstream_assets, seed, hardware_profile_tag)
        cache_key_sha256 = sha256_canonical(key)

        if not no_cache:
            cached = self._store.get_cached_ir(cache_key_sha256)
            if cached is not None:
                return cached.model_copy(update={"cache_hit": True})

        # Registering is an idempotent no-op for a known plugin version and refuses a
        # version that is already stored under a different manifest, before any compute
        # is spent. It also satisfies the cache row's foreign key to the plugin table.
        self._store.register_plugin(manifest)
        artifact = self._materialize(
            plugin, manifest, params, upstream_assets, seed, cache_key_sha256
        )
        self._store.put_cached_ir(
            artifact, manifest.plugin_id, manifest.version, hardware_profile_tag
        )
        return artifact

    def _materialize(
        self,
        plugin: MaterializedPlugin,
        manifest: PluginManifest,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        seed: int,
        cache_key_sha256: str,
    ) -> MaterializedIrArtifact:
        """Run the plugin once and archive its validated output in the object store."""
        rng = SeededRng(seed, f"materialize/{manifest.plugin_id}@{manifest.version}")
        with tempfile.TemporaryDirectory(prefix="wsim-materialize-", dir=self._work_root) as work:
            out_dir = Path(work) / "out"
            out_dir.mkdir()
            _offer_store(plugin, self._store)
            returned_kind, artifact_path, declared_version = plugin.materialize(
                params, upstream_assets, rng, out_dir
            )
            kind = _as_ir_kind(returned_kind, manifest)
            path = Path(artifact_path)
            if not path.is_file():
                raise WsimError(
                    f"materialized plugin ({manifest.plugin_id}, {manifest.version}) did not"
                    f" produce its artifact {path}",
                    details={
                        "plugin_id": manifest.plugin_id,
                        "plugin_version": manifest.version,
                        "artifact_path": str(path),
                    },
                )
            # One pass of validation covers the file's own declaration and the plugin's.
            read_ir_parquet(path, expected_kind=kind, expected_schema_version=declared_version)
            data = path.read_bytes()
        uri, digest = self._store.put_bytes(IR_CATEGORY, data, ".parquet")
        return MaterializedIrArtifact(
            ir_id=f"{kind.value}:{digest[:IR_ID_DIGEST_CHARS]}",
            kind=kind,
            ir_schema_version=declared_version,
            cache_key_sha256=cache_key_sha256,
            artifact_sha256=digest,
            uri=uri,
            cache_hit=False,
        )


def _offer_store(plugin: MaterializedPlugin, store: ArtifactStore) -> None:
    """Call ``plugin.bind_store(store)`` when the plugin offers that optional hook.

    See the module docstring: the binding covers exactly the ``materialize`` call that
    follows, so a plugin reads its upstream assets through the store that owns them instead
    of guessing at filesystem paths. Plugins without the hook — the pure compute kind — are
    never touched.
    """
    binder = getattr(plugin, "bind_store", None)
    if callable(binder):
        binder(store)


def _as_ir_kind(
    returned_kind: MaterializedIrKind | str, manifest: PluginManifest
) -> MaterializedIrKind:
    """Check the IR kind a plugin reported against its manifest."""
    try:
        kind = MaterializedIrKind(returned_kind)
    except ValueError as exc:
        raise SchemaValidationError(
            f"materialized plugin ({manifest.plugin_id}, {manifest.version}) reported an"
            f" unknown ir_kind {returned_kind!r}",
            details={"reported_ir_kind": str(returned_kind)},
        ) from exc
    declared = manifest.produces_ir_kind
    if declared is not None and kind is not declared:
        raise SemanticValidationError(
            f"materialized plugin ({manifest.plugin_id}, {manifest.version}) produced a"
            f" {kind.value} IR but its manifest declares produces_ir_kind={declared.value}",
            details={
                "plugin_id": manifest.plugin_id,
                "plugin_version": manifest.version,
                "produced_ir_kind": kind.value,
                "declared_ir_kind": declared.value,
            },
        )
    return kind
