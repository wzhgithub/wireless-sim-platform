"""The official reference plugins as the platform's default ``PluginCatalog``.

A run, an experiment, the CLI and the gateway all need a plugin registry: the manifests a scenario
may name, and the implementations behind them. The official reference plugins of
``plugins_examples`` — one per ``PluginKind`` — are that registry unless a host supplies its own.
They are imported here, and only here, so the scheduler itself stays independent of any particular
plugin set.
"""

from __future__ import annotations

from plugins_examples import PATCH_ANTENNA, PLUGIN_VERSION, official_manifests
from plugins_examples.analyzers import COMPARISON_ANALYZER, ComparisonAnalyzerPlugin
from plugins_examples.channel_trace import RAY_TRACED_CHANNEL, RayTracedChannelPlugin
from plugins_examples.control_policies import (
    ANTI_JAMMING_HOP,
    PER_TARGET_MARL_POWER,
    SPECTRUM_SENSING,
    AntiJammingHopPolicy,
    PerTargetMarlPowerPolicy,
    SpectrumSensingPolicy,
)
from plugins_examples.data_adapters import VENDOR_TELEMETRY, VendorTelemetryAdapter
from plugins_examples.patch_antenna import DirectionalPatchAntennaPlugin
from wsim.contracts import RunManifest
from wsim.contracts.protocols import AnalyzerPlugin
from wsim.scheduler.plugins import PluginCatalog

__all__ = ["official_plugins"]


def comparison_analyzer(baseline: RunManifest | None) -> AnalyzerPlugin:
    """The official analyzer, comparing each run with ``baseline`` when the experiment names one."""
    return ComparisonAnalyzerPlugin(baseline=baseline)


def official_plugins() -> PluginCatalog:
    """Manifests and implementations of every official reference plugin."""
    version = PLUGIN_VERSION
    return PluginCatalog(
        manifests=official_manifests(),
        materialized_plugins={
            (PATCH_ANTENNA, version): DirectionalPatchAntennaPlugin(),
            (RAY_TRACED_CHANNEL, version): RayTracedChannelPlugin(),
        },
        # Classes, not instances: the bridge builds one policy object per run, so no run can share
        # a policy's state with another — and a class is plain data a worker process can rebuild.
        control_plugins={
            (SPECTRUM_SENSING, version): SpectrumSensingPolicy,
            (ANTI_JAMMING_HOP, version): AntiJammingHopPolicy,
            (PER_TARGET_MARL_POWER, version): PerTargetMarlPowerPolicy,
        },
        pool_policies={(PER_TARGET_MARL_POWER, version): PerTargetMarlPowerPolicy},
        analyzer_factories={(COMPARISON_ANALYZER, version): comparison_analyzer},
        data_adapters={VENDOR_TELEMETRY: VendorTelemetryAdapter()},
        default_analyzer=(COMPARISON_ANALYZER, version),
    )
