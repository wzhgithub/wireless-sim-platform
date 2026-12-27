"""The official reference plugins as the platform's default ``PluginCatalog``.

A run, an experiment, the CLI and the gateway all need a plugin registry: the manifests a scenario
may name, and the implementations behind them. The official reference plugins of
``plugins_examples`` — one per ``PluginKind`` — are that registry unless a host supplies its own.
They are imported here, and only here, so the scheduler itself stays independent of any particular
plugin set.

The registry serves the official ``Scenario Preset`` bundles too: the ids the bundles name
(``spectrum.sensing``, ``spectrum.power_control``, ``jam.reactive``, ``analyzer.delivery_stats``)
all resolve here, so ``wsim validate`` / ``wsim run --preset`` accept any scenario that references
one of them.

A control policy's manifest is offered together with its implementation, never without it: a
manifest alone would let a scenario compile and then finish with every decision answered by a
fallback action — a run that looks done and was never controlled. That holds for the policy
trained beforehand (``plugins_examples.trained_mcs``, ADR-0016) as for every other: it is listed
in ``control_plugins`` and, since it runs through the inference pool, in ``pool_policies``, and
its manifest is among ``official_manifests()`` for that reason.
"""

from __future__ import annotations

from typing import Any

from plugins_examples import PATCH_ANTENNA, PLUGIN_VERSION, official_manifests
from plugins_examples.analyzers import (
    COMPARISON_ANALYZER,
    DELIVERY_STATS,
    ComparisonAnalyzerPlugin,
    DeliveryStatsAnalyzer,
)
from plugins_examples.channel_trace import RAY_TRACED_CHANNEL, RayTracedChannelPlugin
from plugins_examples.control_policies import (
    ANTI_JAMMING_HOP,
    PER_TARGET_MARL_POWER,
    REACTIVE_JAMMING,
    SPECTRUM_POWER_CONTROL,
    SPECTRUM_SENSING,
    SPECTRUM_SENSING_PRESET,
    AntiJammingHopPolicy,
    PerTargetMarlPowerPolicy,
    ReactiveJammingPolicy,
    SpectrumSensingPolicy,
    TxPowerControlPolicy,
)
from plugins_examples.data_adapters import VENDOR_TELEMETRY, VendorTelemetryAdapter
from plugins_examples.geometry_propagation import PLUGIN_ID as GEOMETRY_PROPAGATION
from plugins_examples.geometry_propagation import PLUGIN_VERSION as GEOMETRY_PROPAGATION_VERSION
from plugins_examples.geometry_propagation import GeometryPropagationMaterializer
from plugins_examples.handover_a3 import PLUGIN_ID as HANDOVER_A3
from plugins_examples.handover_a3 import HandoverA3Policy
from plugins_examples.handover_satellite import PLUGIN_ID as SATELLITE_HANDOVER
from plugins_examples.handover_satellite import SatelliteHandoverPolicy
from plugins_examples.measured_replay import MEASURED_REPLAY, MeasuredReplayPlugin
from plugins_examples.patch_antenna import DirectionalPatchAntennaPlugin
from plugins_examples.sionna_rt_adapter import PLUGIN_ID as SIONNA_RT_CHANNEL
from plugins_examples.sionna_rt_adapter import PLUGIN_VERSION as SIONNA_RT_CHANNEL_VERSION
from plugins_examples.sionna_rt_adapter import SionnaRtMaterializer
from plugins_examples.trained_mcs_policy import TRAINED_MCS, TrainedMcsPolicy
from plugins_examples.twin_algorithms import (
    MC_FM,
    RA_CTC,
    VI_RT,
    BenchRun,
    McFmBenchmark,
    RaCtcBenchmark,
    VirtRtBenchmark,
)
from plugins_examples.twin_window_analyzer import PLUGIN_ID as TWIN_WINDOW_ANALYZER
from plugins_examples.twin_window_analyzer import TwinWindowAnalyzer
from wsim.adapters import ArchiveCurveAdapter
from wsim.contracts import DataAssetKind, RunManifest, VenueObstacle
from wsim.contracts.protocols import AnalyzerPlugin
from wsim.scheduler.plugins import PluginCatalog

__all__ = ["official_plugins"]


def comparison_analyzer(baseline: RunManifest | None) -> AnalyzerPlugin:
    """The official analyzer, comparing each run with ``baseline`` when the experiment names one."""
    return ComparisonAnalyzerPlugin(baseline=baseline)


def delivery_stats_analyzer(baseline: RunManifest | None) -> AnalyzerPlugin:
    """The preset bundles' delivery report: it stands alone and takes no baseline."""
    del baseline
    return DeliveryStatsAnalyzer()


def twin_window_analyzer(baseline: RunManifest | None) -> AnalyzerPlugin:
    """The window analyzer, folding a run into 100 ms windows; it takes no baseline."""
    del baseline
    return TwinWindowAnalyzer()


class _NoBenchmarkData:
    """What the catalog's own algorithm benchmarks read: nothing, for a catalog that is data."""

    def run(self, run_id: str) -> BenchRun | None:
        return None

    def venue_obstacles(self, venue_id: str) -> tuple[VenueObstacle, ...]:
        return ()

    def archive(self, dataset_uri: str, dataset_sha256: str | None) -> Any:
        return None


def official_plugins() -> PluginCatalog:
    """Manifests and implementations of every official reference plugin.

    Each implementation stands under the version its manifest says: the one every official plugin
    shares, but for the two channel tracers. Their manifests changed when a traced link learned to
    follow an end that walks, so they took a version of their own; the registry serves that one
    alone — a scenario naming the earlier version is told so by the compiler — and a store seeded
    by the earlier build keeps what it registered under it.
    """
    version = PLUGIN_VERSION
    return PluginCatalog(
        manifests=official_manifests(),
        materialized_plugins={
            (PATCH_ANTENNA, version): DirectionalPatchAntennaPlugin(),
            (RAY_TRACED_CHANNEL, version): RayTracedChannelPlugin(),
            # The Digital Twin (ADR-0013): a venue's buildings as two materializers write them.
            (GEOMETRY_PROPAGATION, GEOMETRY_PROPAGATION_VERSION): GeometryPropagationMaterializer(),
            (SIONNA_RT_CHANNEL, SIONNA_RT_CHANNEL_VERSION): SionnaRtMaterializer(),
            # Built without a store: the MaterializationRunner hands it the store it reads from.
            (MEASURED_REPLAY, version): MeasuredReplayPlugin(),
        },
        # Classes, not instances: the bridge builds one policy object per run, so no run can share
        # a policy's state with another — and a class is plain data a worker process can rebuild.
        control_plugins={
            (SPECTRUM_SENSING, version): SpectrumSensingPolicy,
            (SPECTRUM_SENSING_PRESET, version): SpectrumSensingPolicy,
            (ANTI_JAMMING_HOP, version): AntiJammingHopPolicy,
            (SPECTRUM_POWER_CONTROL, version): TxPowerControlPolicy,
            (REACTIVE_JAMMING, version): ReactiveJammingPolicy,
            (PER_TARGET_MARL_POWER, version): PerTargetMarlPowerPolicy,
            (HANDOVER_A3, version): HandoverA3Policy,
            # The policy trained beforehand (ADR-0016): the copy the bridge keeps answers its
            # fallbacks; the batches are computed by the pool's own instances, built from
            # ``pool_policies`` below.
            (TRAINED_MCS, version): TrainedMcsPolicy,
            # For a constellation (ADR-0015): its manifest is among ``official_manifests()``, and
            # the implementation here is what lets a run, an experiment and the gateway drive it.
            (SATELLITE_HANDOVER, version): SatelliteHandoverPolicy,
        },
        pool_policies={
            (PER_TARGET_MARL_POWER, version): PerTargetMarlPowerPolicy,
            # Built once on every slot the pool serves the policy on, and handed there the device
            # the host has — CUDA where PyTorch reports it, the CPU elsewhere — so that the
            # weights go to the device once per slot and each batch is computed inside the slot.
            (TRAINED_MCS, version): TrainedMcsPolicy,
        },
        analyzer_factories={
            (COMPARISON_ANALYZER, version): comparison_analyzer,
            (DELIVERY_STATS, version): delivery_stats_analyzer,
            (TWIN_WINDOW_ANALYZER, version): twin_window_analyzer,
        },
        # The algorithm benchmarks of the comparison page, with their manifests. These read
        # nothing from a store: a gateway's own registry builds them again over its store, and
        # the ones here let the catalog — which is data — be pickled to a worker process. Their
        # manifests are not among ``official_manifests()``: no scenario binds an algorithm, and
        # the kinds of the manifests a scenario may bind are a contract that predates them.
        algorithm_plugins={
            (VI_RT, version): VirtRtBenchmark(_NoBenchmarkData()),
            (MC_FM, version): McFmBenchmark(),
            (RA_CTC, version): RaCtcBenchmark(_NoBenchmarkData()),
        },
        # The archive curve is named by its kind: the command line and the gateway's upload
        # both fall back to these adapters when a name is not in their own tables.
        data_adapters={
            VENDOR_TELEMETRY: VendorTelemetryAdapter(),
            DataAssetKind.ARCHIVE_CURVE.value: ArchiveCurveAdapter(),
        },
        default_analyzer=(COMPARISON_ANALYZER, version),
    )
