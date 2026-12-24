"""``MaterializedPlugin`` example: a custom directional patch antenna, with no engine change.

A microstrip patch over a ground plane radiates a broad main lobe and almost nothing behind it.
The reference engine ships an isotropic antenna and a built-in parabolic pattern; this plugin adds
a *patch* pattern the engine has never heard of, purely in Python::

    A(θ) = peak + 10·log10(max(cos^q(θ), 10^(−front_to-back/10)))

where ``q`` is chosen so the pattern is 3 dB down at ``beamwidth_3db_deg``. It writes one complete
``ANTENNA_GAIN_GRID`` — ``(theta_deg off boresight, phi_deg about it, gain_db)`` — as a canonical
``Materialized IR`` file.

A scenario uses it without naming the engine: bind the plugin in ``plugin_bindings`` and give the
Radio Interfaces that should use it the ``ant.directional.v1`` slot. The compiler materializes the
plugin once, the ``MaterializationCache`` serves it from then on, and the engine binds the plan's
single antenna grid to every directional antenna of the plan.

The plugin is a pure function of ``(params, seed)``: the only random element, an optional
measurement ``ripple_db``, comes from the injected ``DeterministicRng``.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa

from wsim.contracts import (
    CollectedDataAsset,
    DeterministicRng,
    MaterializedIrKind,
    PluginKind,
    PluginManifest,
    SchemaValidationError,
    sha256_canonical,
)
from wsim.materializer import IR_SCHEMA_VERSION, write_ir_parquet
from wsim.materializer.ir_formats import ir_arrow_schema

#: ``plugin_id`` of the example, for the manifest and the plugin registry.
PATCH_ANTENNA = "plugins_examples.patch_antenna"

#: What a ``plugin_bindings`` entry may pass to the plugin (validated by the compiler).
CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "peak_gain_db": {"type": "number", "description": "Gain on boresight."},
        "beamwidth_3db_deg": {
            "type": "number",
            "exclusiveMinimum": 0,
            "exclusiveMaximum": 180,
            "description": "Width of the main lobe measured 3 dB below the peak.",
        },
        "front_to_back_db": {
            "type": "number",
            "minimum": 0,
            "description": "Least attenuation behind the antenna (the ground-plane floor).",
        },
        "theta_step_deg": {"type": "number", "exclusiveMinimum": 0, "maximum": 180},
        "phi_step_deg": {"type": "number", "exclusiveMinimum": 0, "maximum": 360},
        "ripple_db": {
            "type": "number",
            "minimum": 0,
            "description": "RMS of a deterministic measurement ripple across the grid.",
        },
    },
}

DEFAULTS: dict[str, float] = {
    "peak_gain_db": 9.0,
    "beamwidth_3db_deg": 65.0,
    "front_to_back_db": 25.0,
    "theta_step_deg": 10.0,
    "phi_step_deg": 30.0,
    "ripple_db": 0.0,
}


def patch_gain_db(
    theta_deg: Any,
    *,
    peak_gain_db: float = DEFAULTS["peak_gain_db"],
    beamwidth_3db_deg: float = DEFAULTS["beamwidth_3db_deg"],
    front_to_back_db: float = DEFAULTS["front_to_back_db"],
) -> Any:
    """Gain of the patch pattern ``angle off boresight -> dB`` (vectorised)."""
    if not 0.0 < beamwidth_3db_deg < 180.0:
        raise SchemaValidationError(
            f"beamwidth_3db_deg must lie strictly between 0 and 180 degrees, got"
            f" {beamwidth_3db_deg!r}",
            details={"reason": "invalid_beamwidth", "beamwidth_3db_deg": beamwidth_3db_deg},
        )
    # cos^q(θ_3dB / 2) = 10^(-0.3): the lobe is 3 dB down at the edge of its beamwidth.
    exponent = -0.3 / math.log10(math.cos(math.radians(beamwidth_3db_deg / 2.0)))
    cosine = np.clip(np.cos(np.radians(np.asarray(theta_deg, dtype=np.float64))), 0.0, 1.0)
    main_lobe = np.power(cosine, exponent)
    back_floor = 10.0 ** (-front_to_back_db / 10.0)
    return peak_gain_db + 10.0 * np.log10(np.maximum(main_lobe, back_floor))


class DirectionalPatchAntennaPlugin:
    """``materialize(params, upstream_assets, rng, out_dir) -> (kind, path, schema version)``."""

    def materialize(
        self,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        rng: DeterministicRng,
        out_dir: Path,
    ) -> tuple[MaterializedIrKind, Path, str]:
        del upstream_assets  # the pattern is a model: no measured asset feeds it
        settings = {name: float(params.get(name, default)) for name, default in DEFAULTS.items()}
        theta_step, phi_step = settings["theta_step_deg"], settings["phi_step_deg"]
        if theta_step <= 0.0 or theta_step > 180.0 or phi_step <= 0.0 or phi_step > 360.0:
            raise SchemaValidationError(
                "theta_step_deg must lie in (0, 180] and phi_step_deg in (0, 360]",
                details={"reason": "invalid_grid_step", **settings},
            )
        thetas = np.arange(0.0, 180.0 + 1e-9, theta_step)  # never past 180 degrees
        phis = np.arange(0.0, 360.0, phi_step)
        gains = patch_gain_db(
            thetas,
            peak_gain_db=settings["peak_gain_db"],
            beamwidth_3db_deg=settings["beamwidth_3db_deg"],
            front_to_back_db=settings["front_to_back_db"],
        )
        ripple = settings["ripple_db"]
        if ripple > 0.0:
            gains = gains + np.asarray([rng.gauss(0.0, ripple) for _ in thetas])
        # One row per (theta, phi) cell: the pattern is the same at every azimuth about boresight.
        theta_column = np.repeat(thetas, phis.size)
        phi_column = np.tile(phis, thetas.size)
        gain_column = np.repeat(gains, phis.size)
        table = pa.table(
            {
                "theta_deg": theta_column,
                "phi_deg": phi_column,
                "gain_db": gain_column,
            },
            schema=ir_arrow_schema(MaterializedIrKind.ANTENNA_GAIN_GRID),
        )
        path = out_dir / "patch_antenna_gain_grid.parquet"
        write_ir_parquet(MaterializedIrKind.ANTENNA_GAIN_GRID, table, path)
        return MaterializedIrKind.ANTENNA_GAIN_GRID, path, IR_SCHEMA_VERSION


def patch_antenna_manifest() -> PluginManifest:
    """The ``PluginManifest`` under which the plugin is registered and locked into a BuildPlan."""
    return PluginManifest(
        plugin_id=PATCH_ANTENNA,
        version="1.0.0",
        kind=PluginKind.MATERIALIZED_MODEL,
        entrypoint="plugins_examples.patch_antenna:DirectionalPatchAntennaPlugin",
        config_schema=CONFIG_SCHEMA,
        dependencies_lock_hash=sha256_canonical({"requirements": ["numpy>=2.0", "pyarrow>=18.0"]}),
        produces_ir_kind=MaterializedIrKind.ANTENNA_GAIN_GRID,
    )


__all__ = [
    "CONFIG_SCHEMA",
    "DEFAULTS",
    "PATCH_ANTENNA",
    "DirectionalPatchAntennaPlugin",
    "patch_antenna_manifest",
    "patch_gain_db",
]
