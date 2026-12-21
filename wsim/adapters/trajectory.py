"""``TRAJECTORY_ATTITUDE``: node positions and attitudes over time.

Raw input (CSV, JSON, or Parquet) holds one row per sample with the columns

- ``timestamp``   numeric seconds since the capture origin, or ISO-8601 text,
- ``node_id``     raw device id, translated through ``BindingMap.raw_to_node_id``,
- ``x_m``, ``y_m``, ``z_m``   position in metres (required),
- ``yaw_deg``, ``pitch_deg``, ``roll_deg``   attitude in degrees (all optional).

The canonical asset has the columns ``node_id``, ``sim_time_s``, ``x_m``, ``y_m``,
``z_m``, ``yaw_deg``, ``pitch_deg``, ``roll_deg``, and ``sample_source``. Attitude
columns the raw data does not have are null throughout.
"""

from __future__ import annotations

import numpy as np

from wsim.adapters.alignment import resolve_sim_times
from wsim.adapters.canonical import (
    TRAJECTORY_SCHEMA,
    Sample,
    TimeSeriesAdapter,
    map_raw_id,
)
from wsim.adapters.raw import RawTable
from wsim.contracts import BindingMap, DataAlignmentPolicy, DataAssetKind, SchemaValidationError

_NODE_COLUMN = "node_id"
_POSITION_COLUMNS = ("x_m", "y_m", "z_m")
_ATTITUDE_COLUMNS = ("yaw_deg", "pitch_deg", "roll_deg")


class TrajectoryAttitudeAdapter(TimeSeriesAdapter):
    """Turn a raw trajectory export into a canonical ``TRAJECTORY_ATTITUDE`` asset."""

    kind = DataAssetKind.TRAJECTORY_ATTITUDE
    schema = TRAJECTORY_SCHEMA
    required_columns = ("timestamp", _NODE_COLUMN, *_POSITION_COLUMNS)
    measurement_columns = (*_POSITION_COLUMNS, *_ATTITUDE_COLUMNS)

    def extract_samples(
        self, raw: RawTable, binding: BindingMap, policy: DataAlignmentPolicy
    ) -> list[Sample]:
        sim_times = resolve_sim_times(raw, binding, policy)
        nodes = [
            map_raw_id(
                raw_id,
                binding,
                binding_field="raw_to_node_id",
                column=_NODE_COLUMN,
                row=row,
            )
            for row, raw_id in enumerate(raw.texts(_NODE_COLUMN))
        ]
        values = {
            name: self._column(raw, name, required=name in _POSITION_COLUMNS)
            for name in self.measurement_columns
        }
        return [
            Sample(
                (nodes[row],),
                float(sim_times[row]),
                [
                    {
                        _NODE_COLUMN: nodes[row],
                        **{name: values[name][row] for name in self.measurement_columns},
                    }
                ],
            )
            for row in range(raw.num_rows)
        ]

    @staticmethod
    def _column(raw: RawTable, name: str, *, required: bool) -> list[float | None]:
        """A measurement column as Python floats, ``None`` where the raw value is null."""
        if not raw.has(name):
            if required:
                raise SchemaValidationError(f"raw data is missing required column {name!r}")
            return [None] * raw.num_rows
        numbers = raw.floats(name)
        missing = np.flatnonzero(~np.isfinite(numbers))
        if required and missing.size:
            raise SchemaValidationError(
                f"raw column {name!r} has a missing or non-finite value at row"
                f" {int(missing[0])}: a measured position needs every coordinate",
                details={"column": name, "row": int(missing[0])},
            )
        return [float(value) if np.isfinite(value) else None for value in numbers]
