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
  built-in caster and labelled that way — and :func:`wsim.twin.origin.origin_of_field` says the
  same in the words of the glossary's ``Data Origin``.

Two fields are compared by :meth:`CoverageService.delta`: at every point, the field minus the
baseline it was set from. One field is brought closer to what was measured by a ``Calibration``
(:meth:`CoverageService.fit_measured_bias`): a straight line — a slope and an intercept — is
fitted from what the model says to what was measured, on part of the measured readings, and the
rest are held out of the fit. The answer reports the line's error on the readings it was fitted
on, its ``Hold-out Error`` on the readings held out, and the field's error on those before any
calibration. A field with that line applied is ``measured_calibrated`` and carries the
``HYBRID_CALIBRATED`` confidence level, as a model corrected by measurement should; it keeps
saying which tracer made the model under the line.

The readings are split by walk where more than one walk is given — all but the last are fitted
on and the last is held out — and, for one walk, by group: the last third of its readings, in the
order they were taken, is held out. A walk a venue ships says whether a campaign recorded it or a
program made it as synthetic reference data (:func:`measurement_kind_of`), and a fit says which it
was given. A venue that has not been measured has no ``Calibration``: asked for one,
:meth:`CoverageService.calibrate` answers that the venue is not calibrated.

A field is an estimate in the same sense the live estimate is (``wsim.twin.estimator``): it is a
link budget, not a run of the ``Simulation Engine``.
"""

from __future__ import annotations

import logging
import math
import tempfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, NamedTuple, Self

import numpy as np
import numpy.typing as npt
import pyarrow.parquet as pq
from pydantic import Field, NonNegativeInt, model_validator

from plugins_examples.geometry_propagation import DEFAULTS as _GEOMETRY_DEFAULTS
from plugins_examples.sionna_rt_adapter import (
    FALLBACK_REASON_KEY,
    SionnaRtMaterializer,
)
from plugins_examples.sionna_rt_adapter import NOT_INSTALLED as _SIONNA_NOT_INSTALLED
from wsim.contracts import (
    PrecomputedFieldRef,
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
    TwinFrozenModel,
)
from wsim.store.rng import SeededRng
from wsim.twin._radio import OcclusionCache, link_budget, transmitters_of
from wsim.twin.origin import (
    BUILT_IN_RAY_CASTER,
    MEASUREMENT,
    SIONNA_RT,
    SYNTHETIC_REFERENCE,
    DataOrigin,
    origin_of_field,
)

__all__ = [
    "MAX_GRID_POINTS",
    "CoverageCalibration",
    "CoverageService",
    "MeasuredPoint",
    "MeasuredWalk",
    "MeasurementKind",
    "grid_points",
    "measurement_kind_of",
    "measured_points_of",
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


#: Whether the readings of a walk are a measurement, or stand in for one.
MeasurementKind = Literal["recorded", "synthetic_reference"]


@dataclass(frozen=True)
class MeasuredWalk:
    """One walk a venue ships: its readings in the order they were taken, and what they are.

    ``measurement_kind`` says whether a measurement campaign ``recorded`` the readings or a
    program made them as ``synthetic_reference`` data — from the venue's own geometry, in the
    layout of a measured walk — to stand in for a campaign's export until one is imported.
    """

    walk_id: str
    points: tuple[MeasuredPoint, ...]
    measurement_kind: MeasurementKind


def measurement_kind_of(reference: PrecomputedFieldRef) -> MeasurementKind:
    """Whether the walk a venue names is a measurement or synthetic reference data.

    A ``PrecomputedFieldRef`` says in ``method`` who computed a field, and for a walk nobody did
    when a campaign recorded it: its readings are then a ``Collected Data Asset``. A walk whose
    ``method`` names who made it was not measured: it is synthetic reference data.
    """
    return "recorded" if not reference.method else "synthetic_reference"


#: What a fit is given: the readings of one walk, one walk as a venue ships it, or several.
Measured = Sequence[MeasuredPoint] | MeasuredWalk | Sequence[MeasuredWalk]


#: Why a venue has no ``Calibration``.
CalibrationAbsentReason = Literal["no_measurement", "no_measured_point_on_the_field"]


class CoverageCalibration(TwinFrozenModel):
    """The ``Calibration`` of a ``Coverage Field`` against the measurement of its ``Twin Venue``.

    The answer says whether there is one. A venue that has not been measured has none, and says so
    in ``reason``; so has one whose measurement says nothing at the field's grid, none of its
    readings lying on it. Where there is one, the answer carries the fit with its errors, what
    stands behind the field and what stands behind the readings, and whether the readings are a
    measurement.
    """

    venue_id: str = Field(min_length=1)
    venue_version: str = Field(min_length=1)
    field_id: str = Field(min_length=1)
    calibrated: bool
    """Whether the field was calibrated against what the venue ships."""
    reason: CalibrationAbsentReason | None = None
    """Why there is none, when there is none."""
    walk_count: NonNegativeInt = 0
    """How many walks the venue ships."""
    measurement_kind: MeasurementKind | None = None
    """``recorded`` only when every walk the venue ships was; otherwise
    ``synthetic_reference``. ``None`` when the venue ships no walk."""
    field_origin: DataOrigin
    """What stands behind the field that was calibrated: which tracer made it, and whether it was
    asked of another."""
    measurement_origin: DataOrigin | None = None
    """What stands behind the readings: a ``Collected Data Asset``, or the venue's geometry when a
    program made them."""
    fit: BiasRegressionResponse | None = None
    """The answer of the fit, with the error before it, its error on the readings it was fitted
    on and its ``Hold-out Error``."""

    @model_validator(mode="after")
    def _a_calibration_either_gives_its_fit_or_says_why_it_has_none(self) -> Self:
        has_one = self.fit is not None
        if has_one != self.calibrated or has_one == (self.reason is not None):
            raise ValueError(
                "a calibration that gives a fit is calibrated and gives no reason; one that gives"
                " none says why it has none"
            )
        return self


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
        #: The field each ``Calibration`` made, by the id of the field it calibrates, with the
        #: version of the venue whose walks it was calibrated against. It is what
        #: :meth:`calibrated_field` answers again; a corrected field kept by the fit of one named
        #: walk, under the same name, is not a ``Calibration`` and is not answered in its place.
        self._calibrated: dict[str, tuple[str, CoverageFieldResponse]] = {}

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
                terrain_dem=venue.terrain_dem,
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
        measured: Measured,
        *,
        make_corrected: bool = True,
        method: Literal["bias_regression", "residual_kriging"] = "bias_regression",
    ) -> BiasRegressionResponse:
        """Fit how far ``field`` is from what was measured, and correct it by the fit.

        Supports two modes:

        * ``"bias_regression"`` (default): ordinary least squares straight line on grid-snapped
          readings, bit-identical to prior releases.
        * ``"residual_kriging"``: bilinear grid sampling at exact ``(x, y)`` coordinates, linear
          trend fit, plus regularized 2D exponential-variogram Kriging on the spatial residuals.
        """
        if method == "residual_kriging":
            return self._fit_residual_kriging(field, measured, make_corrected=make_corrected)
        fitted, held_out, held_out_by, measurement_kind = self._divided(field, measured)
        model_values, measured_values = fitted.model, fitted.measured
        sample_count = len(fitted) + len(held_out)
        if len(model_values) < 2 or len(set(model_values)) < 2:
            slope, intercept = 1.0, 0.0
            if model_values:
                intercept = float(np.mean(np.asarray(measured_values) - np.asarray(model_values)))
            r_squared = None
            residuals = (
                np.asarray(measured_values) - (slope * np.asarray(model_values) + intercept)
                if model_values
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
        if make_corrected and sample_count:
            corrected_id = self._corrected(field, slope, intercept).field_id
        return BiasRegressionResponse(
            field_id=field.field_id,
            sample_count=sample_count,
            intercept_db=float(intercept),
            slope=float(slope),
            r_squared=None if r_squared is None else float(r_squared),
            mae_db=float(np.abs(residuals).mean()) if len(residuals) else 0.0,
            rmse_db=float(np.sqrt((residuals**2).mean())) if len(residuals) else 0.0,
            corrected_field_id=corrected_id,
            confidence_level=(
                ConfidenceLevel.HYBRID_CALIBRATED
                if sample_count
                else ConfidenceLevel.MODEL_ASSUMPTION
            ),
            held_out_count=len(held_out),
            held_out_by=held_out_by,
            **_hold_out_errors(held_out, slope, intercept),
            measurement_kind=measurement_kind,
        )

    def _corrected(
        self,
        field: CoverageFieldResponse,
        slope: float,
        intercept: float,
        *,
        residual_grid: npt.NDArray[np.float64] | None = None,
    ) -> CoverageFieldResponse:
        """``field`` with the line (and optional spatial Kriging residuals) applied at every point.

        The calibrated field's grid names who traced the model under the line — the field's own
        ``source``, where that is a tracer — in place of who was asked of the field it corrects.
        """
        tracer = field.source if field.source in (BUILT_IN_RAY_CASTER, SIONNA_RT) else None
        if residual_grid is None:
            values = tuple(
                tuple(slope * float(value) + intercept for value in row) for row in field.values
            )
        else:
            values = tuple(
                tuple(
                    slope * float(value) + intercept + float(residual_grid[r, c])
                    for c, value in enumerate(row)
                )
                for r, row in enumerate(field.values)
            )
        return self.keep(
            CoverageFieldResponse(
                field_id=f"{field.field_id}-calibrated",
                venue_id=field.venue_id,
                venue_version=field.venue_version,
                grid=field.grid
                if tracer is None
                else field.grid.model_copy(update={"method": tracer}),
                source="measured_calibrated",
                metric=field.metric,
                unit=field.unit,
                values=values,
                confidence_level=ConfidenceLevel.HYBRID_CALIBRATED,
                artifact_sha256=None,
            )
        )

    def _paired_bilinear(
        self, field: CoverageFieldResponse, measured: Sequence[MeasuredPoint]
    ) -> tuple[list[float], list[float], list[tuple[float, float]]]:
        """Bilinear grid sampling at exact ``(x, y)`` positions for spatial residual Kriging."""
        grid = field.grid
        min_x, _, min_y, _ = grid.bounds_m
        rows = len(field.values)
        cols = len(field.values[0]) if rows else 0
        if rows == 0 or cols == 0:
            return [], [], []
        arr = np.asarray(field.values, dtype=np.float64)
        model: list[float] = []
        observed: list[float] = []
        coords: list[tuple[float, float]] = []
        max_x_grid = min_x + (cols - 1) * grid.step_m
        max_y_grid = min_y + (rows - 1) * grid.step_m
        tol = grid.step_m * 0.5
        for point in measured:
            px, py = float(point.position_m[0]), float(point.position_m[1])
            if not (
                min_x - tol <= px <= max_x_grid + tol and min_y - tol <= py <= max_y_grid + tol
            ):
                continue
            fx = min(max((px - min_x) / grid.step_m, 0.0), float(cols - 1))
            fy = min(max((py - min_y) / grid.step_m, 0.0), float(rows - 1))
            c0 = min(int(math.floor(fx)), cols - 1)
            r0 = min(int(math.floor(fy)), rows - 1)
            c1 = min(c0 + 1, cols - 1)
            r1 = min(r0 + 1, rows - 1)
            tx = fx - c0
            ty = fy - r0
            val = (
                (1.0 - tx) * (1.0 - ty) * arr[r0, c0]
                + tx * (1.0 - ty) * arr[r0, c1]
                + (1.0 - tx) * ty * arr[r1, c0]
                + tx * ty * arr[r1, c1]
            )
            model.append(float(val))
            observed.append(float(point.rsrp_dbm))
            coords.append((px, py))
        return model, observed, coords

    def _fit_residual_kriging(
        self,
        field: CoverageFieldResponse,
        measured: Measured,
        *,
        make_corrected: bool = True,
    ) -> BiasRegressionResponse:
        """Linear trend + regularized 2D exponential residual Kriging over bilinear samples."""
        if isinstance(measured, MeasuredWalk):
            walks = [measured]
            kind: MeasurementKind | None = measured.measurement_kind
        elif measured and isinstance(measured[0], MeasuredWalk):
            walks = [w for w in measured if isinstance(w, MeasuredWalk)]
            kind = _measurement_kind_of(walks) if walks else None
        else:
            walks = []
            kind = None
        if walks:
            paired_walks = [self._paired_bilinear(field, w.points) for w in walks]
            paired_walks = [p for p in paired_walks if p[0]]
            if not paired_walks:
                return self._empty_bias_response(field, kind)
            if len(paired_walks) == 1:
                m_all, o_all, xy_all = paired_walks[0]
                cut = len(m_all) - (len(m_all) // 3)
                fit_m, fit_o, fit_xy = m_all[:cut], o_all[:cut], xy_all[:cut]
                hold_m, hold_o, hold_xy = m_all[cut:], o_all[cut:], xy_all[cut:]
                held_out_by: Literal["walk", "group"] | None = "group" if hold_m else None
            else:
                fit_m = [v for p in paired_walks[:-1] for v in p[0]]
                fit_o = [v for p in paired_walks[:-1] for v in p[1]]
                fit_xy = [v for p in paired_walks[:-1] for v in p[2]]
                hold_m, hold_o, hold_xy = paired_walks[-1]
                held_out_by = "walk"
        else:
            pts = (
                [p for p in measured if isinstance(p, MeasuredPoint)]
                if not isinstance(measured, MeasuredWalk)
                else []
            )
            m_all, o_all, xy_all = self._paired_bilinear(field, pts)
            if not m_all:
                return self._empty_bias_response(field, None)
            cut = len(m_all) - (len(m_all) // 3)
            fit_m, fit_o, fit_xy = m_all[:cut], o_all[:cut], xy_all[:cut]
            hold_m, hold_o, hold_xy = m_all[cut:], o_all[cut:], xy_all[cut:]
            held_out_by = "group" if hold_m else None

        sample_count = len(fit_m) + len(hold_m)
        model_arr = np.asarray(fit_m, dtype=np.float64)
        obs_arr = np.asarray(fit_o, dtype=np.float64)
        xy_arr = np.asarray(fit_xy, dtype=np.float64)
        if len(fit_m) < 2 or len(set(fit_m)) < 2:
            slope = 1.0
            intercept = float(np.mean(obs_arr - model_arr)) if len(fit_m) else 0.0
        else:
            slope, intercept = _least_squares(model_arr, obs_arr)
        trend_residuals = obs_arr - (slope * model_arr + intercept)

        # Fit 2D exponential variogram Kriging weights on the spatial residuals.
        min_x, max_x, min_y, max_y = field.grid.bounds_m
        extent = max(math.hypot(max_x - min_x, max_y - min_y), field.grid.step_m)
        length_scale = max(2.0 * field.grid.step_m, 0.25 * extent)
        sill = float(np.var(trend_residuals)) if len(trend_residuals) > 1 else 1.0
        sill = max(sill, 1e-4)
        nugget = 0.05 * sill + 1e-6

        def _predict_kriging(query_xy: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
            if len(xy_arr) == 0 or len(query_xy) == 0:
                return np.zeros(len(query_xy), dtype=np.float64)
            dist_tt = np.linalg.norm(xy_arr[:, None, :] - xy_arr[None, :, :], axis=-1)
            k_tt = sill * np.exp(-dist_tt / length_scale) + nugget * np.eye(len(xy_arr))
            alpha = np.linalg.solve(k_tt, trend_residuals)
            dist_qt = np.linalg.norm(query_xy[:, None, :] - xy_arr[None, :, :], axis=-1)
            k_qt = sill * np.exp(-dist_qt / length_scale)
            return np.asarray(k_qt @ alpha, dtype=np.float64)

        fit_krig_pred = slope * model_arr + intercept + _predict_kriging(xy_arr)
        post_residuals = obs_arr - fit_krig_pred
        total_var = float(((obs_arr - obs_arr.mean()) ** 2).sum()) if len(obs_arr) else 0.0
        r_squared = float(1.0 - (post_residuals**2).sum() / total_var) if total_var > 0.0 else None

        if hold_m:
            h_model = np.asarray(hold_m, dtype=np.float64)
            h_obs = np.asarray(hold_o, dtype=np.float64)
            h_xy = np.asarray(hold_xy, dtype=np.float64)
            before = h_obs - h_model
            after = h_obs - (slope * h_model + intercept + _predict_kriging(h_xy))
            hold_errors: dict[str, float | None] = {
                "uncalibrated_mae_db": float(np.abs(before).mean()),
                "uncalibrated_rmse_db": float(np.sqrt((before**2).mean())),
                "held_out_mae_db": float(np.abs(after).mean()),
                "held_out_rmse_db": float(np.sqrt((after**2).mean())),
            }
        else:
            hold_errors = {
                "uncalibrated_mae_db": None,
                "uncalibrated_rmse_db": None,
                "held_out_mae_db": None,
                "held_out_rmse_db": None,
            }

        corrected_id: str | None = None
        if make_corrected and sample_count:
            rows = len(field.values)
            cols = len(field.values[0]) if rows else 0
            xs = [min_x + c * field.grid.step_m for c in range(cols)]
            ys = [min_y + r * field.grid.step_m for r in range(rows)]
            grid_xy = np.array([[x, y] for y in ys for x in xs], dtype=np.float64)
            res_grid = _predict_kriging(grid_xy).reshape(rows, cols)
            corrected_id = self._corrected(field, slope, intercept, residual_grid=res_grid).field_id

        return BiasRegressionResponse(
            field_id=field.field_id,
            sample_count=sample_count,
            intercept_db=float(intercept),
            slope=float(slope),
            r_squared=r_squared,
            mae_db=float(np.abs(post_residuals).mean()) if len(post_residuals) else 0.0,
            rmse_db=float(np.sqrt((post_residuals**2).mean())) if len(post_residuals) else 0.0,
            corrected_field_id=corrected_id,
            confidence_level=(
                ConfidenceLevel.HYBRID_CALIBRATED
                if sample_count
                else ConfidenceLevel.MODEL_ASSUMPTION
            ),
            held_out_count=len(hold_m),
            held_out_by=held_out_by,
            **hold_errors,
            measurement_kind=kind,
        )

    def _empty_bias_response(
        self, field: CoverageFieldResponse, kind: MeasurementKind | None
    ) -> BiasRegressionResponse:
        return BiasRegressionResponse(
            field_id=field.field_id,
            sample_count=0,
            intercept_db=0.0,
            slope=1.0,
            r_squared=None,
            mae_db=0.0,
            rmse_db=0.0,
            corrected_field_id=None,
            confidence_level=ConfidenceLevel.MODEL_ASSUMPTION,
            held_out_count=0,
            held_out_by=None,
            uncalibrated_mae_db=None,
            uncalibrated_rmse_db=None,
            held_out_mae_db=None,
            held_out_rmse_db=None,
            measurement_kind=kind,
        )

    def _divided(
        self, field: CoverageFieldResponse, measured: Measured
    ) -> tuple[_Readings, _Readings, Literal["walk", "group"] | None, MeasurementKind | None]:
        """The readings ``measured`` holds, paired with the field, in the part the line is fitted
        on and the part held out; how the held-out part was chosen; and what the readings are.

        Walks none of whose readings lies on the field's grid are left out altogether, since they
        can neither be fitted on nor held out. What is left is divided by walk where there are two
        or more, and by group where there is one.
        """
        if isinstance(measured, MeasuredWalk):
            walks = [measured]
        elif measured and isinstance(measured[0], MeasuredWalk):
            walks = [walk for walk in measured if isinstance(walk, MeasuredWalk)]
        else:
            readings = [point for point in measured if isinstance(point, MeasuredPoint)]
            return (*_by_group(_Readings(*self._paired(field, readings))), None)
        paired = [(walk, _Readings(*self._paired(field, walk.points))) for walk in walks]
        paired = [(walk, readings) for walk, readings in paired if readings[0]]
        if not paired:
            return (_Readings([], []), _Readings([], []), None, None)
        kind = _measurement_kind_of(walk for walk, _ in paired)
        if len(paired) == 1:
            return (*_by_group(paired[0][1]), kind)
        fitted = _joined(readings for _, readings in paired[:-1])
        return (fitted, paired[-1][1], "walk", kind)

    def calibrate(
        self,
        field: CoverageFieldResponse,
        venue: TwinVenue,
        read: Callable[[str, str], bytes],
    ) -> CoverageCalibration:
        """Calibrate ``field`` against every walk ``venue`` ships, and say what the calibration is.

        The walks are fitted on, all but the last, which is held out (:meth:`fit_measured_bias`),
        and the calibrated field is kept under its id. The answer says whether the venue is
        calibrated at all: a venue that ships no measured walk is not, and neither is one whose
        walks say nothing at the field's grid.

        ``read`` returns the bytes of a stored document at an address, once they have been found
        to hash to the digest the venue records for it.
        """
        walks = self.walks_of(venue, read)
        of_the_field: dict[str, Any] = {
            "venue_id": venue.venue_id,
            "venue_version": venue.version,
            "field_id": field.field_id,
            "walk_count": len(walks),
            "field_origin": origin_of_field(field),
        }
        if not walks:
            return CoverageCalibration(**of_the_field, calibrated=False, reason="no_measurement")
        fit = self.fit_measured_bias(field, walks)
        if fit.sample_count == 0:
            # Nothing was fitted, so nothing corrected the field: no calibration of it is held,
            # and the venue is said not to be calibrated. What the venue's walks are is said all
            # the same.
            self._calibrated.pop(field.field_id, None)
            kind = _measurement_kind_of(walks)
            return CoverageCalibration(
                **of_the_field,
                calibrated=False,
                reason="no_measured_point_on_the_field",
                measurement_kind=kind,
                measurement_origin=_measurement_origin(kind),
            )
        self._remember_calibrated(
            field.field_id, venue.version, self._fields[f"{field.field_id}-calibrated"]
        )
        return CoverageCalibration(
            **of_the_field,
            calibrated=True,
            measurement_kind=fit.measurement_kind,
            measurement_origin=_measurement_origin(fit.measurement_kind),
            fit=fit,
        )

    def _remember_calibrated(
        self, field_id: str, venue_version: str, calibrated: CoverageFieldResponse
    ) -> None:
        """Keep the ``Calibration`` made of the field ``field_id`` against the walks of the venue
        version ``venue_version``, forgetting the oldest beyond the bound of kept fields."""
        self._calibrated[field_id] = (venue_version, calibrated)
        while len(self._calibrated) > MAX_KEPT_FIELDS:
            del self._calibrated[next(iter(self._calibrated))]

    def calibrated_field(
        self,
        field: CoverageFieldResponse,
        venue: TwinVenue,
        read: Callable[[str, str], bytes],
    ) -> CoverageFieldResponse:
        """``field`` with its ``Calibration`` against the walks of ``venue`` applied, calibrating
        it now if none is held yet.

        The calibration answered again is the one :meth:`calibrate` made of this field against
        this version of the venue, and nothing else kept under the calibrated name stands in its
        place: not the fit of one named walk, not a calibration made against another version of
        the venue's walks. Asking again fits nothing a second time. A venue that has no calibration
        — it ships no measured walk, or none of its readings lies on the field's grid — is
        refused: the venue is not calibrated, and the refusal says so.
        """
        made = self._calibrated.get(field.field_id)
        if (
            made is not None
            and made[0] == venue.version
            and self._fields.get(made[1].field_id) is made[1]
        ):
            return made[1]
        calibration = self.calibrate(field, venue, read)
        if not calibration.calibrated:
            why = {
                "no_measurement": "it ships no measured walk",
                "no_measured_point_on_the_field": "none of its measured readings lies on the"
                " field's grid",
            }[calibration.reason if calibration.reason is not None else "no_measurement"]
            raise SchemaValidationError(
                f"the venue {venue.venue_id!r} is not calibrated: {why}, so the field"
                f" {field.field_id!r} cannot be calibrated against it",
                details={
                    "venue_id": venue.venue_id,
                    "field_id": field.field_id,
                    "reason": "venue_not_calibrated",
                    "cause": calibration.reason,
                },
            )
        return self._fields[f"{field.field_id}-calibrated"]

    def shipped_field_of(
        self, venue: TwinVenue, field_id: str, read: Callable[[str, str], bytes]
    ) -> CoverageFieldResponse | None:
        """A ray field ``venue`` ships under ``field_id``, read from the document it names, or
        ``None`` when the venue ships no ray field of that id.

        ``read`` returns the bytes of a stored document at an address, once they have been found
        to hash to the digest the venue records for it.
        """
        for reference in venue.precomputed_fields:
            if reference.field_id == field_id and reference.kind == "ray_field":
                return CoverageFieldResponse.model_validate_json(
                    read(reference.uri, reference.artifact_sha256)
                )
        return None

    def walks_of(
        self, venue: TwinVenue, read: Callable[[str, str], bytes]
    ) -> tuple[MeasuredWalk, ...]:
        """Every measured walk ``venue`` ships, in the order its document lists them."""
        return tuple(
            walk
            for reference in venue.precomputed_fields
            if reference.kind == "measured_walk"
            for walk in (self.measured_walk_of(venue, reference.field_id, read),)
            if walk is not None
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
    ) -> MeasuredWalk | None:
        """A measured walk the venue ships, or ``None`` when it ships none of that id.

        The walk says whether a campaign recorded its readings or a program made them as
        synthetic reference data (:func:`measurement_kind_of`).

        ``read`` returns the bytes of a stored document at an address, once they have been found
        to hash to the digest the venue records for it.
        """
        for reference in venue.precomputed_fields:
            if reference.field_id != field_id or reference.kind != "measured_walk":
                continue
            document = RealtimeEventBatch.model_validate_json(
                read(reference.uri, reference.artifact_sha256)
            )
            return MeasuredWalk(
                walk_id=reference.field_id,
                points=tuple(measured_points_of(document)),
                measurement_kind=measurement_kind_of(reference),
            )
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


class _Readings(NamedTuple):
    """Readings paired with a field: what the field says at them and what was measured there,
    reading by reading, in the order they were paired."""

    model: list[float]
    measured: list[float]

    def __len__(self) -> int:
        return len(self.model)


def _by_group(paired: _Readings) -> tuple[_Readings, _Readings, Literal["group"] | None]:
    """One walk's paired readings, divided by group: the last third held out, the rest fitted on.

    The readings are in the order the walk took them, so the held-out groups are the last part of
    the walk. A walk of fewer than three readings holds nothing out.
    """
    held_out = len(paired) // 3
    cut = len(paired) - held_out
    return (
        _Readings(paired.model[:cut], paired.measured[:cut]),
        _Readings(paired.model[cut:], paired.measured[cut:]),
        "group" if held_out else None,
    )


def _joined(parts: Iterable[_Readings]) -> _Readings:
    """Several walks' paired readings as one, in the order of the walks."""
    walks = list(parts)
    return _Readings(
        [value for part in walks for value in part.model],
        [value for part in walks for value in part.measured],
    )


def _hold_out_errors(
    held_out: _Readings, slope: float, intercept: float
) -> dict[str, float | None]:
    """The errors on the readings held out, as the fields of the fit's answer that carry them:
    the field's before any calibration, and the fitted line's."""
    model, observed = held_out.model, held_out.measured
    if not model:
        return {
            "uncalibrated_mae_db": None,
            "uncalibrated_rmse_db": None,
            "held_out_mae_db": None,
            "held_out_rmse_db": None,
        }
    before = np.asarray(observed) - np.asarray(model)
    after = np.asarray(observed) - (slope * np.asarray(model) + intercept)
    return {
        "uncalibrated_mae_db": float(np.abs(before).mean()),
        "uncalibrated_rmse_db": float(np.sqrt((before**2).mean())),
        "held_out_mae_db": float(np.abs(after).mean()),
        "held_out_rmse_db": float(np.sqrt((after**2).mean())),
    }


def _measurement_kind_of(walks: Iterable[MeasuredWalk]) -> MeasurementKind:
    """What readings made of these walks are: ``recorded`` only when every walk was, otherwise
    synthetic reference data."""
    return (
        "recorded"
        if all(walk.measurement_kind == "recorded" for walk in walks)
        else "synthetic_reference"
    )


def _measurement_origin(kind: MeasurementKind | None) -> DataOrigin | None:
    """What stands behind readings of ``kind``, in the terms of the glossary's ``Data Origin``."""
    if kind is None:
        return None
    if kind == "recorded":
        return DataOrigin(kind="collected_data", computed_by=MEASUREMENT)
    return DataOrigin(
        kind="geometry",
        computed_by=SYNTHETIC_REFERENCE,
        note="made by a program from the venue's own geometry: not a measurement",
    )


def _less_trusted(*levels: ConfidenceLevel) -> ConfidenceLevel:
    """The least trusted of the confidence levels, as a delta is no better than its worse field."""
    order = [
        ConfidenceLevel.MEASURED_REPLAY,
        ConfidenceLevel.HYBRID_CALIBRATED,
        ConfidenceLevel.MODEL_ASSUMPTION,
        ConfidenceLevel.EXTRAPOLATED_OR_FALLBACK,
    ]
    return max(levels, key=order.index)
