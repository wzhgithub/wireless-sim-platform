"""Official reference ``Python Plugin`` examples: one per ``PluginKind``, no engine change.

Every plugin here extends the platform through a frozen public seam only — the ``Python Plugin``
contracts of :mod:`wsim.contracts.protocols`, the canonical ``Materialized IR`` codecs and the
``TickBatchRequest`` / ``TickBatchResponse`` wire models — and never touches the ``Simulation
Engine``. See ``README.md`` for the map of plugins to seams.

Manifest builders
-----------------
Each module exposes ``<name>_manifest()`` builders returning the ``PluginManifest`` a scenario
compiler or a ``TickBatchedControlBridge`` needs, and :func:`official_manifests` returns them all —
each plugin under its example id and, where the official ``Scenario Preset`` bundles name it by a
platform id (``spectrum.sensing``, ``spectrum.power_control``, ``jam.reactive``,
``analyzer.delivery_stats``), under that id too.
"""

from functools import partial

from plugins_examples.analyzers import (
    COMPARISON_ANALYZER,
    DELIVERY_STATS,
    comparison_analyzer_manifest,
    delivery_stats_manifest,
)
from plugins_examples.channel_trace import RAY_TRACED_CHANNEL, ray_traced_channel_manifest
from plugins_examples.control_policies import (
    ANTI_JAMMING_HOP,
    PER_TARGET_MARL_POWER,
    REACTIVE_JAMMING,
    SPECTRUM_POWER_CONTROL,
    SPECTRUM_SENSING,
    SPECTRUM_SENSING_PRESET,
    anti_jamming_hop_manifest,
    per_target_marl_power_manifest,
    power_control_manifest,
    reactive_jamming_manifest,
    spectrum_sensing_manifest,
    spectrum_sensing_preset_manifest,
)
from plugins_examples.data_adapters import VENDOR_TELEMETRY, vendor_telemetry_manifest
from plugins_examples.geometry_propagation import (
    PLUGIN_ID as GEOMETRY_PROPAGATION,
)
from plugins_examples.geometry_propagation import geometry_propagation_manifest
from plugins_examples.handover_a3 import PLUGIN_ID as HANDOVER_A3
from plugins_examples.handover_a3 import handover_a3_manifest
from plugins_examples.handover_satellite import PLUGIN_ID as SATELLITE_HANDOVER
from plugins_examples.handover_satellite import satellite_handover_manifest
from plugins_examples.measured_replay import MEASURED_REPLAY, measured_replay_manifest
from plugins_examples.patch_antenna import PATCH_ANTENNA, patch_antenna_manifest
from plugins_examples.scenario_generator import MESH_GENERATOR, mesh_generator_manifest
from plugins_examples.sionna_rt_adapter import PLUGIN_ID as SIONNA_RT_CHANNEL
from plugins_examples.sionna_rt_adapter import sionna_rt_manifest
from plugins_examples.trained_mcs_policy import (
    TRAINED_MCS,
    trained_mcs_manifest,
)
from plugins_examples.twin_algorithms import (
    MC_FM,
    RA_CTC,
    VI_RT,
    mc_fm_manifest,
    ra_ctc_manifest,
    virt_rt_manifest,
)
from plugins_examples.twin_window_analyzer import (
    PLUGIN_ID as TWIN_WINDOW_ANALYZER,
)
from plugins_examples.twin_window_analyzer import twin_window_analyzer_manifest
from wsim.contracts import PluginManifest

#: Version of every official reference plugin but the two channel tracers, which say their own in
#: their modules: their manifests changed when a traced link learned to follow an end that walks,
#: and a plugin whose manifest changes takes a version of its own.
PLUGIN_VERSION = "1.0.0"


def official_manifests() -> dict[tuple[str, str], PluginManifest]:
    """Manifests of all official reference plugins, keyed ``(plugin_id, version)``."""
    manifests: dict[tuple[str, str], PluginManifest] = {}
    # The three algorithm benchmarks of the comparison page (VI_RT, MC_FM, RA_CTC) are not
    # among these: no scenario binds an algorithm, so its manifest is not stored with a
    # scenario's plugins. They are official plugins — ``wsim.scheduler.official_plugins`` holds
    # them under ``algorithm_plugins`` — and their manifests are built by ``virt_rt_manifest``,
    # ``mc_fm_manifest`` and ``ra_ctc_manifest``.
    #
    # A control policy's manifest is offered here together with its implementation there, and
    # never without it: a manifest offered alone would let a scenario bind the policy, compile,
    # and then finish with every decision answered by a fallback action. The policy trained
    # beforehand (``plugins_examples.trained_mcs``, ADR-0016) is offered on that term — its class
    # is registered in ``official_plugins`` — as every other control policy is.
    for builder in (
        vendor_telemetry_manifest,
        # A replayed asset is written as the Materialized IR kind its binding names — a loss trace
        # as a channel trace, a PER table as a lookup table — so no single kind is declared.
        partial(measured_replay_manifest, produces_ir_kind=None),
        patch_antenna_manifest,
        ray_traced_channel_manifest,
        mesh_generator_manifest,
        spectrum_sensing_manifest,
        spectrum_sensing_preset_manifest,
        anti_jamming_hop_manifest,
        power_control_manifest,
        reactive_jamming_manifest,
        per_target_marl_power_manifest,
        # The policy trained beforehand (ADR-0016): its weights are shipped under their digest.
        trained_mcs_manifest,
        comparison_analyzer_manifest,
        delivery_stats_manifest,
        # The Digital Twin (ADR-0013): the 3GPP Event A3 handover policy, and the two
        # materializers that trace a venue's buildings — the built-in ray caster and the one that
        # delegates to Sionna RT where it is installed.
        handover_a3_manifest,
        geometry_propagation_manifest,
        sionna_rt_manifest,
        # ... and, for a constellation (ADR-0015), the policy that hands a terminal from one
        # satellite to another, in a stage of its own.
        satellite_handover_manifest,
        # ... and the analyzer that folds a run into statistics windows for its playback.
        twin_window_analyzer_manifest,
    ):
        manifest = builder()
        manifests[(manifest.plugin_id, manifest.version)] = manifest
    return manifests


__all__ = [
    "ANTI_JAMMING_HOP",
    "COMPARISON_ANALYZER",
    "DELIVERY_STATS",
    "GEOMETRY_PROPAGATION",
    "HANDOVER_A3",
    "MC_FM",
    "MESH_GENERATOR",
    "MEASURED_REPLAY",
    "PATCH_ANTENNA",
    "PER_TARGET_MARL_POWER",
    "RA_CTC",
    "PLUGIN_VERSION",
    "RAY_TRACED_CHANNEL",
    "REACTIVE_JAMMING",
    "SATELLITE_HANDOVER",
    "SIONNA_RT_CHANNEL",
    "SPECTRUM_POWER_CONTROL",
    "SPECTRUM_SENSING",
    "SPECTRUM_SENSING_PRESET",
    "TRAINED_MCS",
    "TWIN_WINDOW_ANALYZER",
    "VI_RT",
    "VENDOR_TELEMETRY",
    "anti_jamming_hop_manifest",
    "comparison_analyzer_manifest",
    "delivery_stats_manifest",
    "geometry_propagation_manifest",
    "handover_a3_manifest",
    "mesh_generator_manifest",
    "mc_fm_manifest",
    "measured_replay_manifest",
    "official_manifests",
    "patch_antenna_manifest",
    "per_target_marl_power_manifest",
    "power_control_manifest",
    "ra_ctc_manifest",
    "ray_traced_channel_manifest",
    "reactive_jamming_manifest",
    "satellite_handover_manifest",
    "sionna_rt_manifest",
    "spectrum_sensing_manifest",
    "spectrum_sensing_preset_manifest",
    "trained_mcs_manifest",
    "twin_window_analyzer_manifest",
    "vendor_telemetry_manifest",
    "virt_rt_manifest",
]
