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

import threading
from collections.abc import Iterator
from contextlib import contextmanager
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
    """One lock per cache key, created on first use and shared by every run naming that key.

    Share one instance between everything that materializes into the same store in one process:
    that is what makes the single flight hold across the concurrent runs of one experiment and
    across experiments.
    """

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    @contextmanager
    def hold(self, key: str) -> Iterator[None]:
        with self._guard:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            yield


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
