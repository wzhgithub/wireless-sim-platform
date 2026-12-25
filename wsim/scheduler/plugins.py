"""The plugin registry of a host: what the platform may compile and execute on this machine.

Everything a store-backed run needs about ``Python Plugin`` instances lives in one
:class:`PluginCatalog`:

* ``manifests`` — the ``PluginManifest`` of every plugin, registered in the authoritative store so
  that compilation (Seam S1) can resolve and lock them;
* the implementations behind those manifests: ``materialized_plugins`` (build-time),
  ``control_plugins`` (policies that run ``in_process``, and the fallback of an isolated policy),
  ``pool_policies`` (the factories a ``shared_gpu_pool`` builds its slot instances from) and
  ``analyzer_factories``;
* ``data_adapters`` — the ``DataAdapterPlugin`` instances an ingestion command can choose from;
* ``algorithm_plugins`` — the ``AlgorithmBenchmarkPlugin`` instances behind the manifests of kind
  ``ALGORITHM_BENCHMARK``, which a host's algorithm registry runs.

A catalog is data: it is safe to share between runs and threads, and it is picklable, which is what
lets process workers rebuild the same registry. :func:`wsim.scheduler.official_plugins` returns the
catalog of the official reference plugins; a host that needs others builds its own.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace

from wsim.contracts import PluginManifest, RunManifest
from wsim.contracts.protocols import (
    AlgorithmBenchmarkPlugin,
    AnalyzerPlugin,
    ControlPolicyPlugin,
    DataAdapterPlugin,
    MaterializedPlugin,
)
from wsim.gpu_pool import PolicyFactory

__all__ = ["AnalyzerFactory", "PluginCatalog", "PolicySource"]

#: Builds one analyzer. It receives the baseline run's manifest when the experiment names one.
AnalyzerFactory = Callable[[RunManifest | None], AnalyzerPlugin]

#: What ``control_plugins`` may hold for a plugin: an instance, a class, or a factory.
PolicySource = ControlPolicyPlugin | Callable[[], ControlPolicyPlugin]


@dataclass(frozen=True)
class PluginCatalog:
    """Manifests and implementations of the ``Python Plugin`` instances a host serves."""

    manifests: Mapping[tuple[str, str], PluginManifest] = field(default_factory=dict)
    materialized_plugins: Mapping[tuple[str, str], MaterializedPlugin] = field(default_factory=dict)
    control_plugins: Mapping[tuple[str, str], PolicySource] = field(default_factory=dict)
    pool_policies: Mapping[tuple[str, str], PolicyFactory] = field(default_factory=dict)
    analyzer_factories: Mapping[tuple[str, str], AnalyzerFactory] = field(default_factory=dict)
    data_adapters: Mapping[str, DataAdapterPlugin] = field(default_factory=dict)
    algorithm_plugins: Mapping[tuple[str, str], AlgorithmBenchmarkPlugin] = field(
        default_factory=dict
    )
    #: The algorithm benchmarks of the host, by ``(plugin_id, version)``.
    #: The analyzer an experiment runs when its plan locks none, as ``(plugin_id, version)``.
    default_analyzer: tuple[str, str] | None = None

    def with_manifests(self, manifests: Iterable[PluginManifest]) -> PluginCatalog:
        """A copy of this catalog holding each of ``manifests`` under its own ``(id, version)``.

        Registering a manifest here replaces the catalog's entry for that version, so a host can
        serve a tuned manifest of an official plugin (a longer request budget, say) without
        rebuilding the whole registry.
        """
        replaced = {(manifest.plugin_id, manifest.version): manifest for manifest in manifests}
        return replace(self, manifests={**self.manifests, **replaced})

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}({len(self.manifests)} manifests,"
            f" default_analyzer={self.default_analyzer!r})"
        )
