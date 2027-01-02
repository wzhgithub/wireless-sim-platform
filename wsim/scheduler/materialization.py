"""One computation per materialization input, however many runs need it at once.

The ``MaterializationCache`` is content-addressed and lives in the store, so a run that compiles a
scenario an earlier run has already compiled gets its ``Materialized IR`` from the cache
(``cache_hit=True``). Two runs compiling the *same* input *at the same time* are the gap: both look
the cache up before either has written it, so both would run the ``Materialized Plugin`` and only
the second store write would reveal the duplication — correct, because the plugin is deterministic,
but the expensive computation (a ray-traced channel on the RTX 5090, say) ran twice.

:class:`SingleFlightMaterializer` closes that gap for the runs of one scheduling process: it
serialises them per cache key, so the first computes and every other run of the same input then
finds the result in the cache. The key is the one :class:`~wsim.materializer.MaterializationRunner`
hashes — plugin, version, dependency lock, canonical params, upstream asset digests, seed and
hardware profile — computed with the runner's own method, so it can never drift from the cache's.
"""

from __future__ import annotations

import fcntl
import hashlib
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from wsim.contracts import (
    CollectedDataAsset,
    MaterializedIrArtifact,
    PluginManifest,
    sha256_canonical,
)
from wsim.contracts.protocols import MaterializedPlugin, Materializer
from wsim.materializer import MaterializationRunner

__all__ = ["MaterializationLocks", "SingleFlightMaterializer"]


class MaterializationLocks:
    """One lock per cache key, reference-counted and evicted when idle (zero leak).

    When ``lock_dir`` is supplied, also takes an advisory ``fcntl.flock`` lock on a per-key lock
    file so concurrent ``ProcessPoolExecutor`` workers share cross-process single-flight
    materialization instead of duplicating expensive Sionna RT / ray-casting builds.
    """

    def __init__(self, *, lock_dir: Path | None = None) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, tuple[threading.Lock, int]] = {}
        self._lock_dir = lock_dir

    @contextmanager
    def hold(self, key: str) -> Iterator[None]:
        with self._guard:
            existing = self._locks.get(key)
            if existing is None:
                lock = threading.Lock()
                self._locks[key] = (lock, 1)
            else:
                lock, refs = existing
                self._locks[key] = (lock, refs + 1)
        try:
            with lock:
                if self._lock_dir is not None:
                    self._lock_dir.mkdir(parents=True, exist_ok=True)
                    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
                    lock_path = self._lock_dir / f"mat-{digest}.lock"
                    with lock_path.open("a+b") as handle:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                        try:
                            yield
                        finally:
                            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                else:
                    yield
        finally:
            with self._guard:
                current = self._locks.get(key)
                if current is not None:
                    cur_lock, refs = current
                    if refs <= 1:
                        self._locks.pop(key, None)
                    else:
                        self._locks[key] = (cur_lock, refs - 1)


class SingleFlightMaterializer:
    """A ``Materializer`` that lets one computation of a cache key run at a time."""

    def __init__(self, inner: Materializer, locks: MaterializationLocks) -> None:
        self._inner = inner
        self._locks = locks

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
        key = sha256_canonical(
            MaterializationRunner.cache_key(
                manifest, params, upstream_assets, seed, hardware_profile_tag
            )
        )
        with self._locks.hold(f"{manifest.plugin_id}@{manifest.version}:{key}"):
            return self._inner.resolve_or_materialize(
                plugin,
                manifest,
                params,
                upstream_assets,
                seed,
                hardware_profile_tag=hardware_profile_tag,
                no_cache=no_cache,
            )
