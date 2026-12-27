"""Coverage fields over a venue, the deltas between them, and their calibration by a measurement.

A ``Coverage Field`` is the value a propagation quantity takes at every point of a grid over a
``Twin Venue`` — here, the reference-signal power a terminal would receive there, from the
strongest of the venue's ``Base Station`` s. :class:`CoverageService` computes it with the scene's
propagation model and the venue's geometry:

* by the built-in ray caster, which traces every path through the venue's bodies
  (:mod:`wsim.twin._radio`); or
* through ``plugins_examples.sionna_rt_adapter``, which delegates to Sionna RT where it is
  installed and otherwise traces with the built-in caster itself. Whichever produced a field, the
  field says so in ``source``: one asked of Sionna RT on a host without it is answered by the
  built-in caster and labelled that way.

Two fields are compared by :meth:`CoverageService.delta`: at every point, the field minus the
baseline it was set from. One field is brought closer to a measured walk by
:meth:`CoverageService.fit_measured_bias`: a straight line is fitted from what the model says to
what was measured, and a field with that line applied is ``measured_calibrated`` and carries the
``HYBRID_CALIBRATED`` confidence level, as a model corrected by measurement should.

A field is an estimate in the same sense the live estimate is (``wsim.twin.estimator``): it is a
link budget, not a run of the ``Simulation Engine``.
"""

from __future__ import annotations

import logging
import math
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import pyarrow.parquet as pq

from plugins_examples.geometry_propagation import DEFAULTS as _GEOMETRY_DEFAULTS
from plugins_examples.sionna_rt_adapter import (
    FALLBACK_REASON_KEY,
    SionnaRtMaterializer,
)
from plugins_examples.sionna_rt_adapter import NOT_INSTALLED as _SIONNA_NOT_INSTALLED
from wsim.contracts import (
    RealtimeEventBatch,
    ScenarioSpec,
    TwinVenue,
    sha256_canonical,
)
from wsim.contracts.enums import ConfidenceLevel, RealtimeEventType
from wsim.contracts.errors import SchemaValidationError
from wsim.contracts.twin import (
    BiasRegressionResponse,
    CoverageDeltaResponse,
    CoverageFieldResponse,
    CoverageGridSpec,
)
from wsim.store.rng import SeededRng
from wsim.twin._radio import OcclusionCache, link_budget, transmitters_of

__all__ = [
    "MAX_GRID_POINTS",
    "CoverageService",
    "MeasuredPoint",
    "grid_points",
]

_logger = logging.getLogger(__name__)

#: The most points one coverage grid may hold: a field is computed for each of them, and a finer
#: grid than this is asked for with a smaller venue rather than waited for.
MAX_GRID_POINTS = 20_000

#: What names a field computed here, before the digest of what it is a field of.
_FIELD_PREFIX = "coverage"

#: Roles of the nodes whose transmitting makes a coverage field.
_STATION_ROLES = ("gateway", "relay")

#: Metadata key through which a channel trace says who computed it.
_METHOD_KEY = b"wsim.propagation_method"


@dataclass(frozen=True)
class MeasuredPoint:
    """One reading of a measured walk: where the probe stood, and what it measured."""

    position_m: tuple[float, float, float]
    rsrp_dbm: float


def grid_points(grid: CoverageGridSpec) -> tuple[npt.NDArray[np.float64], list[float], list[float]]:
    """The points of ``grid`` as rows, and the ``x`` and ``y`` values they are laid out by.

    The points start at each minimum and follow in steps of ``step_m``, so that the last one is
    at or before each maximum. A grid of more than :data:`MAX_GRID_POINTS` is refused before a
    single point of it is made.
    """
    min_x, max_x, min_y, max_y = grid.bounds_m
    # The counts are worked out in floating point and checked before anything is made of them: a
    # step too small for the extent, or an extent too large to divide, has no count an integer
    # could hold, and is the client's mistake to be told about (400), not a failure here.
    across = (max_x - min_x) / grid.step_m + 1e-9
    along = (max_y - min_y) / grid.step_m + 1e-9
    if not (math.isfinite(across) and math.isfinite(along)) or across < 0.0 or along < 0.0:
        raise SchemaValidationError(
            "the grid's extent cannot be divided into steps of step_m: the grid would hold more"
            " points than any number",
            details={"reason": "grid_unbounded", "step_m": grid.step_m},
        )
    columns = int(across) + 1
    rows = int(along) + 1
    if columns * rows > MAX_GRID_POINTS:
        raise SchemaValidationError(
            f"the grid holds {columns * rows} points and a coverage field holds at most"
            f" {MAX_GRID_POINTS}: widen step_m",
            details={
                "points": columns * rows,
                "max_points": MAX_GRID_POINTS,
                "reason": "grid_too_large",
            },
        )
    xs = [min_x + index * grid.step_m for index in range(columns)]
    ys = [min_y + index * grid.step_m for index in range(rows)]
    points = np.array([[x, y, grid.height_m] for y in ys for x in xs], dtype=np.float64).reshape(
        rows * columns, 3
    )
    return points, xs, ys


class CoverageService:
    """Computes coverage fields, the deltas between them, and their calibration by a measurement."""

    def __init__(self, cache: OcclusionCache | None = None) -> None:
        """
        ``cache`` remembers what each path cost, as in :class:`wsim.twin.estimator.LiveEstimator`.
        Fields computed here are kept in memory under their id, the most recent
        :data:`MAX_KEPT_FIELDS` of them, so that a delta or a calibration can name one.
        """
        self._cache = cache if cache is not None else OcclusionCache()
        self._fields: dict[str, CoverageFieldResponse] = {}

    def keep(self, field: CoverageFieldResponse) -> CoverageFieldResponse:
        """Keep a computed field under its id, forgetting the oldest beyond the bound."""
        self._fields[field.field_id] = field
        while len(self._fields) > MAX_KEPT_FIELDS:
            del self._fields[next(iter(self._fields))]
        return field

    def field_of(self, field_id: str) -> CoverageFieldResponse | None:
        """A field computed by this service and kept, or ``None`` when it computed none of that
        id."""
        return self._fields.get(field_id)

    def field(
        self,
        venue: TwinVenue,
        grid: CoverageGridSpec,
        scenario: ScenarioSpec | None,
        *,
        field_id: str | None = None,
    ) -> CoverageFieldResponse:
        """The reference-signal power over ``grid`` in ``venue``, as the scene's stations transmit.

        The stations are those of ``scenario`` that are in service; every interface of a base
        station or a relay transmits, and a point hears the strongest of them. Without a scenario
        there is nothing to compute a field from, and that is refused.

        ``grid.method`` names who is asked to trace the paths. ``sionna_rt`` is served by Sionna RT
        where it is installed; where it is not, the built-in ray caster traces them, and the field
        says in its ``source`` which of the two made it. The gateway fills ``method`` in with the
        host's default where a request names none (ADR-0016): Sionna RT where the host has it.
        """
        if scenario is None:
            raise SchemaValidationError(
                "a coverage field is computed from the stations of a scene: name a scene, a session"
                " or a run of this venue",
                details={"venue_id": venue.venue_id, "reason": "no_scene"},
            )
        points, xs, ys = grid_points(grid)
        transmitters = transmitters_of(scenario, roles=_STATION_ROLES)
        if not transmitters:
            raise SchemaValidationError(
                "the scene has no base station to compute a coverage field from",
                details={"venue_id": venue.venue_id, "reason": "no_base_station"},
            )
        if grid.method == "sionna_rt":
            values, source = self._through_sionna(venue, scenario, transmitters, points)
        else:
            heard = link_budget(
                points,
                transmitters,
                propagation=scenario.environment.propagation,
                obstacles=venue.obstacles,
                cache=self._cache,
            )
            values, source = heard.received_dbm.max(axis=1), "builtin_ray_caster"
        table = tuple(
            tuple(float(value) for value in values[row * len(xs) : (row + 1) * len(xs)])
            for row in range(len(ys))
        )
        digest = sha256_canonical({"values": table, "grid": grid.model_dump(mode="json")})
        response = CoverageFieldResponse(
            field_id=field_id or f"{_FIELD_PREFIX}-{venue.venue_id}-{digest[:12]}",
            venue_id=venue.venue_id,
            venue_version=venue.version,
            grid=grid,
            source=source,
            metric="rsrp_dbm",
            unit="dBm",
            values=table,
            confidence_level=ConfidenceLevel.MODEL_ASSUMPTION,
            artifact_sha256=digest,
        )
        return self.keep(response)

    def _through_sionna(
        self,
        venue: TwinVenue,
        scenario: ScenarioSpec,
        transmitters: Sequence[Any],
        points: npt.NDArray[np.float64],
    ) -> tuple[npt.NDArray[np.float64], Any]:
        """Trace the paths through the Sionna RT adapter and read who traced them."""
        propagation = scenario.environment.propagation
        params: dict[str, Any] = {
            "use_sionna_rt": True,
            "frequency_hz": float(transmitters[0].center_freq_hz),
            "obstacles": [obstacle.model_dump(mode="json") for obstacle in venue.obstacles],
            "links": [
                {
                    "src_node_id": transmitter.node_id,
                    "src_position_m": list(transmitter.position_m),
                    # A trace names a sample by its two nodes and its time, so every link of
                    # every transmitter to a point is given a name of its own.
                    "dst_node_id": f"point-{index}-{which}",
                    "dst_position_m": [float(value) for value in point],
                }
                for index, point in enumerate(points)
                for which, transmitter in enumerate(transmitters)
            ],
            "sample_times_s": [0.0],
            "path_loss_model": (
                "log_distance" if propagation.type == "prop.log_distance.v1" else "free_space"
            ),
            "exponent": float(propagation.params.get("exponent", _GEOMETRY_DEFAULTS["exponent"])),
        }
        with tempfile.TemporaryDirectory(prefix="wsim-coverage-") as work:
            _, path, _ = SionnaRtMaterializer().materialize(
                params, {}, SeededRng(0, "coverage"), Path(work)
            )
            table = pq.read_table(path, columns=["src_node_id", "dst_node_id", "path_loss_db"])
            metadata = {
                key.decode("utf-8"): value.decode("utf-8")
                for key, value in (pq.read_schema(path).metadata or {}).items()
            }
        # The trace is stored in its canonical row order, which is not the order the links were
        # given: each loss is put where its two nodes say it belongs.
        losses: dict[tuple[str, str], float] = {}
        for source, target, loss in zip(
            table.column("src_node_id").to_pylist(),
            table.column("dst_node_id").to_pylist(),
            table.column("path_loss_db").to_pylist(),
            strict=True,
        ):
            losses[(str(source), str(target))] = float(loss) if loss is not None else float("inf")
        received = np.full((len(points), len(transmitters)), -np.inf)
        for index in range(len(points)):
            for which, transmitter in enumerate(transmitters):
                loss = losses.get((transmitter.node_id, f"point-{index}-{which}"))
                if loss is not None:
                    received[index, which] = transmitter.tx_power_dbm - loss
        if metadata.get(_METHOD_KEY.decode()) == "sionna_rt":
            return received.max(axis=1), "sionna_rt"
        reason = metadata.get(FALLBACK_REASON_KEY, "unset")
        if reason != _SIONNA_NOT_INSTALLED:
            _logger.warning("Sionna RT did not trace a coverage field: %s", reason)
        return received.max(axis=1), "builtin_ray_caster"

    def delta(
        self, current: CoverageFieldResponse, baseline: CoverageFieldResponse
    ) -> CoverageDeltaResponse:
        """``current`` against ``baseline``: at every point, the field minus the baseline.

        The two must be fields of one grid — the same bounds, step and height, however each was
        computed — since a delta between different grids says nothing. The result can be trusted
        no further than the less trusted of the two.
        """
        if _geometry_of(current.grid) != _geometry_of(baseline.grid):
            raise SchemaValidationError(
                "a coverage delta is taken between two fields of one grid",
                details={"reason": "grid_mismatch"},
            )
        difference = np.asarray(current.values, dtype=np.float64) - np.asarray(
            baseline.values, dtype=np.float64
        )
        flat = difference.ravel()
        return CoverageDeltaResponse(
            baseline_field_id=baseline.field_id,
            field_id=current.field_id,
            grid=current.grid,
            delta_db=tuple(tuple(float(value) for value in row) for row in difference),
            mean_delta_db=float(flat.mean()) if flat.size else 0.0,
            min_delta_db=float(flat.min()) if flat.size else 0.0,
            max_delta_db=float(flat.max()) if flat.size else 0.0,
            confidence_level=_less_trusted(current.confidence_level, baseline.confidence_level),
        )

    def fit_measured_bias(
        self,
        field: CoverageFieldResponse,
        measured: Sequence[MeasuredPoint],
        *,
        make_corrected: bool = True,
    ) -> BiasRegressionResponse:
        """Fit how far ``field`` is from what a measured walk found, and correct it.

        The fit is a straight line from the field to the measurement — the measurement as a
        multiple of the model plus an offset — by ordinary least squares over every measured point
        whose position lies on the field's grid. What the line leaves unexplained is reported as
        the mean absolute and the root mean square error, and as the share of the variance it does
        explain.

        With ``make_corrected`` a second field is made, with the fitted line applied to every
        point, kept under a new id and marked ``measured_calibrated``: its confidence level is
        ``HYBRID_CALIBRATED``, as that of a model corrected by measurement is.
        """
        model_values, measured_values = self._paired(field, measured)
        sample_count = len(measured_values)
        if sample_count < 2 or len(set(model_values)) < 2:
            slope, intercept = 1.0, 0.0
            if sample_count:
                intercept = float(np.mean(np.asarray(measured_values) - np.asarray(model_values)))
            r_squared = None
            residuals = (
                np.asarray(measured_values) - (slope * np.asarray(model_values) + intercept)
                if sample_count
                else np.zeros(0)
            )
        else:
            model = np.asarray(model_values, dtype=np.float64)
            observed = np.asarray(measured_values, dtype=np.float64)
            slope, intercept = _least_squares(model, observed)
            residuals = observed - (slope * model + intercept)
            total = float(((observed - observed.mean()) ** 2).sum())
            r_squared = float(1.0 - (residuals**2).sum() / total) if total > 0.0 else None
        corrected_id: str | None = None
        if make_corrected:
            corrected = self.keep(
                CoverageFieldResponse(
                    field_id=f"{field.field_id}-calibrated",
                    venue_id=field.venue_id,
                    venue_version=field.venue_version,
                    grid=field.grid,
                    source="measured_calibrated",
                    metric=field.metric,
                    unit=field.unit,
                    values=tuple(
                        tuple(slope * float(value) + intercept for value in row)
                        for row in field.values
                    ),
                    confidence_level=ConfidenceLevel.HYBRID_CALIBRATED,
                    artifact_sha256=None,
                )
            )
            corrected_id = corrected.field_id
        return BiasRegressionResponse(
            field_id=field.field_id,
            sample_count=sample_count,
            intercept_db=float(intercept),
            slope=float(slope),
            r_squared=None if r_squared is None else float(r_squared),
            mae_db=float(np.abs(residuals).mean()) if len(residuals) else 0.0,
            rmse_db=float(np.sqrt((residuals**2).mean())) if len(residuals) else 0.0,
            corrected_field_id=corrected_id,
            confidence_level=ConfidenceLevel.HYBRID_CALIBRATED,
        )

    def _paired(
        self, field: CoverageFieldResponse, measured: Sequence[MeasuredPoint]
    ) -> tuple[list[float], list[float]]:
        """What the field says and what was measured, at every measured point on its grid."""
        grid = field.grid
        min_x, _, min_y, _ = grid.bounds_m
        widths = [len(row) for row in field.values]
        model: list[float] = []
        observed: list[float] = []
        for point in measured:
            column = round((point.position_m[0] - min_x) / grid.step_m)
            row = round((point.position_m[1] - min_y) / grid.step_m)
            if not (0 <= row < len(field.values) and 0 <= column < widths[row]):
                continue
            x = min_x + column * grid.step_m
            y = min_y + row * grid.step_m
            if (
                abs(x - point.position_m[0]) > grid.step_m / 2.0
                or abs(y - point.position_m[1]) > grid.step_m / 2.0
            ):
                continue
            model.append(float(field.values[row][column]))
            observed.append(float(point.rsrp_dbm))
        return model, observed

    def measured_walk_of(
        self,
        venue: TwinVenue,
        field_id: str,
        read: Callable[[str, str], bytes],
    ) -> list[MeasuredPoint] | None:
        """The readings of a measured walk the venue ships, or ``None`` when it ships none of
        that id.

        ``read`` returns the bytes of a stored document at an address, once they have been found
        to hash to the digest the venue records for it.
        """
        for reference in venue.precomputed_fields:
            if reference.field_id != field_id or reference.kind != "measured_walk":
                continue
            document = RealtimeEventBatch.model_validate_json(
                read(reference.uri, reference.artifact_sha256)
            )
            return measured_points_of(document)
        return None


def measured_points_of(document: RealtimeEventBatch) -> list[MeasuredPoint]:
    """The readings of a measured walk, from the realtime batch that records it.

    A walk is recorded as a probe's events: where it stood, and what it measured, each at a
    timestamp. A reading is a ``kinematics`` event and an ``rf_measurement`` event of the same
    object at the same timestamp.
    """
    positions: dict[tuple[str, str], tuple[float, float, float]] = {}
    readings: dict[tuple[str, str], float] = {}
    for event in document.events:
        key = (event.object_id, event.timestamp_utc)
        if event.event_type is RealtimeEventType.KINEMATICS:
            where = event.payload.get("position_m")
            if isinstance(where, list | tuple) and len(where) == 3:
                positions[key] = (float(where[0]), float(where[1]), float(where[2]))
        elif event.event_type is RealtimeEventType.RF_MEASUREMENT:
            rsrp = event.payload.get("rsrp_dbm")
            if isinstance(rsrp, int | float) and not isinstance(rsrp, bool):
                readings[key] = float(rsrp)
    return [
        MeasuredPoint(position_m=positions[key], rsrp_dbm=rsrp)
        for key, rsrp in sorted(readings.items())
        if key in positions
    ]


#: How many computed fields a service keeps, for a delta or a calibration to name.
MAX_KEPT_FIELDS = 32


def _geometry_of(grid: CoverageGridSpec) -> tuple[Any, ...]:
    """Where a grid's points lie, without saying how its field was computed."""
    return (grid.bounds_m, grid.step_m, grid.height_m)


def _least_squares(
    model: npt.NDArray[np.float64], observed: npt.NDArray[np.float64]
) -> tuple[float, float]:
    """The slope and the intercept of the line ``observed = slope * model + intercept``."""
    middle = model - model.mean()
    slope = float((middle * (observed - observed.mean())).sum() / (middle**2).sum())
    return slope, float(observed.mean() - slope * model.mean())


def _less_trusted(*levels: ConfidenceLevel) -> ConfidenceLevel:
    """The least trusted of the confidence levels, as a delta is no better than its worse field."""
    order = [
        ConfidenceLevel.MEASURED_REPLAY,
        ConfidenceLevel.HYBRID_CALIBRATED,
        ConfidenceLevel.MODEL_ASSUMPTION,
        ConfidenceLevel.EXTRAPOLATED_OR_FALLBACK,
    ]
    return max(levels, key=order.index)
