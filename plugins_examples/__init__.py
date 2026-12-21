"""Official reference ``Python Plugin`` examples: one per ``PluginKind``, zero C++ changes.

Every plugin here extends the platform through a frozen public seam only — the ``Python Plugin``
contracts of :mod:`wsim.contracts.protocols`, the canonical ``Materialized IR`` codecs and the
``TickBatchRequest`` / ``TickBatchResponse`` wire models — and never touches the ``Simulation
Engine``. See ``README.md`` for the map of plugins to seams.

Manifest builders
-----------------
Each module exposes ``<name>_manifest()`` builders returning the ``PluginManifest`` a scenario
compiler or a ``TickBatchedControlBridge`` needs, and :func:`official_manifests` returns them all.
"""

from plugins_examples.analyzers import COMPARISON_ANALYZER, comparison_analyzer_manifest
from plugins_examples.channel_trace import RAY_TRACED_CHANNEL, ray_traced_channel_manifest
from plugins_examples.control_policies import (
    ANTI_JAMMING_HOP,
    PER_TARGET_MARL_POWER,
    SPECTRUM_SENSING,
    anti_jamming_hop_manifest,
    per_target_marl_power_manifest,
    spectrum_sensing_manifest,
)
from plugins_examples.data_adapters import VENDOR_TELEMETRY, vendor_telemetry_manifest
from plugins_examples.patch_antenna import PATCH_ANTENNA, patch_antenna_manifest
from plugins_examples.scenario_generator import MESH_GENERATOR, mesh_generator_manifest
from wsim.contracts import PluginManifest

#: Version of every official reference plugin.
PLUGIN_VERSION = "1.0.0"


def official_manifests() -> dict[tuple[str, str], PluginManifest]:
    """Manifests of all official reference plugins, keyed ``(plugin_id, version)``."""
    manifests: dict[tuple[str, str], PluginManifest] = {}
    for builder in (
        vendor_telemetry_manifest,
        patch_antenna_manifest,
        ray_traced_channel_manifest,
        mesh_generator_manifest,
        spectrum_sensing_manifest,
        anti_jamming_hop_manifest,
        per_target_marl_power_manifest,
        comparison_analyzer_manifest,
    ):
        manifest = builder()
        manifests[(manifest.plugin_id, manifest.version)] = manifest
    return manifests


__all__ = [
    "ANTI_JAMMING_HOP",
    "COMPARISON_ANALYZER",
    "MESH_GENERATOR",
    "PATCH_ANTENNA",
    "PER_TARGET_MARL_POWER",
    "PLUGIN_VERSION",
    "RAY_TRACED_CHANNEL",
    "SPECTRUM_SENSING",
    "VENDOR_TELEMETRY",
    "anti_jamming_hop_manifest",
    "comparison_analyzer_manifest",
    "mesh_generator_manifest",
    "official_manifests",
    "patch_antenna_manifest",
    "per_target_marl_power_manifest",
    "ray_traced_channel_manifest",
    "spectrum_sensing_manifest",
    "vendor_telemetry_manifest",
]
