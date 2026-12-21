"""``MaterializedPlugin`` example: a ray-traced channel as a ``CHANNEL_TRACE_TENSOR`` IR.

Real deployments trace channels on a GPU ray tracer (Sionna-RT on an RTX 5090 or a DGX Spark) and
must keep that toolchain — CUDA 12.8+, PyTorch, Mitsuba, Dr.Jit — out of the lean runner
environment (ADR-0009). This plugin is the *shim* between the two: it runs once, at compile time,
behind the content-addressed ``MaterializationCache``, and leaves behind nothing but a canonical
``Materialized IR`` the CPU-only engine reads.

The channel model is a small deterministic ray tracer in the image method. For every directed link
it sums a handful of rays in amplitude and phase — the direct ray, the ground reflection (the
source's mirror image), and ``scatterer_count`` single-bounce rays off scatterers whose positions
are drawn from the injected ``DeterministicRng`` — and writes the resulting path loss at each
sample time as ``CHANNEL_TRACE_TENSOR`` rows::

    a_k = Γ_k · λ / (4π·L_k),      PL(dB) = −20·log10(|Σ_k a_k·e^(−j·2π·L_k/λ)|)

The same expression runs on NumPy everywhere and on CuPy where it is installed: the whole
``(links × times)`` tensor is evaluated in one vectorised pass through
:func:`wsim.gpu_pool.array_backend`. A backend is named explicitly in the plugin's parameters and
is never substituted silently, so an invocation's output depends only on its parameters, its seed
and its hardware profile — which is what lets the cache reuse it.

The traced loss is the authority for a ``MEASURED_LOSS_TRACE`` Radio Interface, so a scenario that
binds this plugin pairs it with a passthrough propagation model (ADR-0006).
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa

from wsim.contracts import (
    CollectedDataAsset,
    DataAssetKind,
    DeterministicRng,
    MaterializedIrKind,
    PluginKind,
    PluginManifest,
    SemanticValidationError,
    sha256_canonical,
)
from wsim.gpu_pool import array_backend
from wsim.materializer import IR_SCHEMA_VERSION, write_ir_parquet
from wsim.materializer.ir_formats import ir_arrow_schema

#: ``plugin_id`` of the example, for the manifest and the plugin registry.
RAY_TRACED_CHANNEL = "plugins_examples.ray_traced_channel"

#: Reflection coefficients of the two indirect ray families (typical values for a rough site:
#: a near-grazing ground reflection and weak single-bounce scattering).
GROUND_REFLECTION = -0.6
SCATTERER_REFLECTION = 0.3
_SPEED_OF_LIGHT_MPS = 299_792_458.0

_LINK_FIELDS = ("src_node_id", "src_interface_id", "dst_node_id", "dst_interface_id")

CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["links", "frequency_hz", "sample_times_s"],
    "properties": {
        "links": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [*_LINK_FIELDS, "distance_m", "src_height_m", "dst_height_m"],
                "properties": {
                    "src_node_id": {"type": "string", "minLength": 1},
                    "src_interface_id": {"type": "string"},
                    "dst_node_id": {"type": "string", "minLength": 1},
                    "dst_interface_id": {"type": "string"},
                    "distance_m": {"type": "number", "exclusiveMinimum": 0},
                    "src_height_m": {"type": "number", "minimum": 0},
                    "dst_height_m": {"type": "number", "minimum": 0},
                },
            },
        },
        "frequency_hz": {"type": "number", "exclusiveMinimum": 0},
        "sample_times_s": {
            "type": "array",
            "minItems": 1,
            "items": {"type": "number", "minimum": 0},
        },
        "scatterer_count": {"type": "integer", "minimum": 0, "maximum": 64},
        "scatterer_radius_m": {"type": "number", "exclusiveMinimum": 0},
        "backend": {"enum": ["numpy", "cupy"]},
        "calibration_asset_id": {
            "type": "string",
            "minLength": 1,
            "description": "A Collected Data Asset whose path loss is measured in dB; its digest"
            " enters the cache key, so a recalibrated trace is materialized anew.",
        },
    },
}

DEFAULTS: dict[str, Any] = {
    "scatterer_count": 6,
    "scatterer_radius_m": 40.0,
    "backend": "numpy",
}


def traced_path_loss_db(
    distances_m: Any,
    heights_m: Any,
    *,
    frequency_hz: float,
    scatterers: Any,
    xp: Any = np,
    ground_reflection: float = GROUND_REFLECTION,
) -> Any:
    """Path loss of every ``(link, time)`` entry, summing all rays in amplitude and phase.

    ``ground_reflection`` is the coefficient of the specular ground ray; ``0.0`` removes it, which
    leaves the direct ray (and the scatterers) alone.

    Each link lies along its own ``x`` axis from the source to the destination. ``distances_m`` is
    ``(links, times)``, ``heights_m`` is ``(links, 2)`` — the source and destination heights — and
    ``scatterers`` is ``(links, scatterers, 2)`` — each scatterer's offset along the link and its
    height. The result has the shape of ``distances_m``, on the array module ``xp``.
    """
    wavelength_m = _SPEED_OF_LIGHT_MPS / frequency_hz
    distances = xp.asarray(distances_m, dtype=xp.float64)
    heights = xp.asarray(heights_m, dtype=xp.float64)
    points = xp.asarray(scatterers, dtype=xp.float64)
    source_height, target_height = heights[:, 0:1], heights[:, 1:2]  # (links, 1) each

    def ray(lengths: Any, reflection: float) -> Any:
        """Γ · λ / (4π·L) · e^(−j·2π·L/λ): the amplitude of one ray per (link, time, ray)."""
        phase = xp.exp((-2j * math.pi / wavelength_m) * lengths)
        return (reflection * wavelength_m / (4.0 * math.pi * lengths)) * phase

    direct = ray(distances[:, :, None], 1.0)
    # Image method: the source mirrored in the ground plane sits 2·h_s below itself.
    ground_length = xp.sqrt(distances**2 + (source_height + target_height) ** 2)
    reflected = ray(ground_length[:, :, None], ground_reflection)
    along, height = points[:, :, 0], points[:, :, 1]  # (links, scatterers)
    to_point = xp.sqrt(along**2 + (height - source_height) ** 2)  # (links, scatterers)
    from_point = xp.sqrt(
        (distances[:, :, None] - along[:, None, :]) ** 2
        + (height[:, None, :] - target_height[:, :, None]) ** 2
    )  # (links, times, scatterers)
    scattered = ray(to_point[:, None, :] + from_point, SCATTERER_REFLECTION)
    summed = direct[:, :, 0] + reflected[:, :, 0] + scattered.sum(axis=2)
    amplitude = xp.abs(summed)
    return -20.0 * xp.log10(amplitude)


class RayTracedChannelPlugin:
    """``materialize(params, upstream_assets, rng, out_dir) -> (kind, path, schema version)``."""

    def materialize(
        self,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        rng: DeterministicRng,
        out_dir: Path,
    ) -> tuple[MaterializedIrKind, Path, str]:
        links = params["links"]
        frequency_hz = float(params["frequency_hz"])
        times = [float(value) for value in params["sample_times_s"]]
        scatterer_count = int(params.get("scatterer_count", DEFAULTS["scatterer_count"]))
        radius_m = float(params.get("scatterer_radius_m", DEFAULTS["scatterer_radius_m"]))
        xp = array_backend(str(params.get("backend", DEFAULTS["backend"])))
        self._check_calibration(params, upstream_assets)

        count = len(links)
        distances = np.asarray(
            [[float(link["distance_m"]) for _ in times] for link in links], dtype=np.float64
        )
        heights = np.asarray(
            [[float(link["src_height_m"]), float(link["dst_height_m"])] for link in links]
        )
        # Scatterer positions are a pure function of the seed: one sub-stream per link, drawn in
        # link order, so adding a link never moves another link's scatterers.
        scatterers = np.zeros((count, scatterer_count, 2), dtype=np.float64)
        for index in range(count):
            stream = rng.fork(f"scatterers-{index}")
            for scatterer in range(scatterer_count):
                scatterers[index, scatterer] = (
                    radius_m * (2.0 * stream.random() - 1.0),
                    1.0 + 10.0 * stream.random(),
                )
        losses = traced_path_loss_db(
            distances, heights, frequency_hz=frequency_hz, scatterers=scatterers, xp=xp
        )
        loss_rows = np.asarray(_to_numpy(losses, xp))

        columns: dict[str, Any] = {name: [] for name in self._schema().names}
        for index, link in enumerate(links):
            for column, value in enumerate(times):
                columns["src_node_id"].append(str(link["src_node_id"]))
                columns["src_interface_id"].append(str(link["src_interface_id"]))
                columns["dst_node_id"].append(str(link["dst_node_id"]))
                columns["dst_interface_id"].append(str(link["dst_interface_id"]))
                columns["sim_time_s"].append(value)
                columns["path_loss_db"].append(float(loss_rows[index, column]))
                for name in ("sinr_db", "ref_signal_power_dbm", "noise_plus_interference_dbm"):
                    columns[name].append(None)
                for name in (
                    "ref_signal_psd_dbm_per_hz",
                    "noise_plus_interference_psd_dbm_per_hz",
                    "psd_freq_centers_hz",
                    "psd_bin_bandwidth_hz",
                ):
                    columns[name].append(None)
                columns["sample_source"].append("model")
        table = pa.table(
            {
                name: pa.array(values, type=self._schema().field(name).type)
                for name, values in columns.items()
            },
            schema=self._schema(),
        )
        path = out_dir / "ray_traced_channel_trace.parquet"
        write_ir_parquet(MaterializedIrKind.CHANNEL_TRACE_TENSOR, table, path)
        return MaterializedIrKind.CHANNEL_TRACE_TENSOR, path, IR_SCHEMA_VERSION

    # -- internals ------------------------------------------------------------------

    @staticmethod
    def _schema() -> pa.Schema:
        return ir_arrow_schema(MaterializedIrKind.CHANNEL_TRACE_TENSOR)

    @staticmethod
    def _check_calibration(
        params: dict[str, Any], upstream_assets: dict[str, CollectedDataAsset]
    ) -> None:
        """A named calibration asset must exist, and must measure path loss in dB."""
        asset_id = params.get("calibration_asset_id")
        if asset_id is None:
            return
        asset = upstream_assets.get(str(asset_id))
        if asset is None:
            raise SemanticValidationError(
                f"calibration asset '{asset_id}' is not bound by the scenario; a Materialized"
                " Plugin receives exactly the bound assets its parameters name",
                details={"reason": "calibration_asset_not_bound", "asset_id": asset_id},
            )
        if (
            asset.kind is not DataAssetKind.LINK_LOSS_OR_SNR
            or asset.unit_map.get("path_loss_db") != "dB"
        ):
            raise SemanticValidationError(
                f"calibration asset '{asset_id}' must be a LINK_LOSS_OR_SNR asset that measures"
                " path_loss_db in dB",
                details={"reason": "calibration_asset_unusable", "asset_id": asset_id},
            )


def _to_numpy(values: Any, xp: Any) -> Any:
    """Bring a result computed on ``xp`` back to the host (a no-op for NumPy)."""
    get = getattr(values, "get", None)
    return get() if callable(get) else values


def ray_traced_channel_manifest() -> PluginManifest:
    """The ``PluginManifest`` under which the plugin is registered and locked into a BuildPlan."""
    return PluginManifest(
        plugin_id=RAY_TRACED_CHANNEL,
        version="1.0.0",
        kind=PluginKind.MATERIALIZED_MODEL,
        entrypoint="plugins_examples.channel_trace:RayTracedChannelPlugin",
        config_schema=CONFIG_SCHEMA,
        dependencies_lock_hash=sha256_canonical(
            {"requirements": ["numpy>=2.0", "pyarrow>=18.0"], "optional": ["cupy-cuda12x"]}
        ),
        produces_ir_kind=MaterializedIrKind.CHANNEL_TRACE_TENSOR,
        requires_gpu=False,  # the CPU/NumPy backend is the default; CuPy is opt-in per invocation
    )


__all__ = [
    "CONFIG_SCHEMA",
    "DEFAULTS",
    "GROUND_REFLECTION",
    "RAY_TRACED_CHANNEL",
    "RayTracedChannelPlugin",
    "SCATTERER_REFLECTION",
    "ray_traced_channel_manifest",
    "traced_path_loss_db",
]
