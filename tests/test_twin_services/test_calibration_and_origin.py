"""The Calibration of a coverage field, its Hold-out Error, and the Data Origin of what the twin
shows (seam S3).

The measurements these are checked against are made here: readings laid on a computed field, off
by a bias and a noise of the test's choosing, as a surveyor's walk through a venue would be. What
the glossary calls them is used throughout: a Calibration is fitted on part of the measured points
and its Hold-out Error is taken on the rest; a Data Origin says what stands behind a number.
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from test_engine_ref_twin.test_geometry_propagation import FakeSionnaRt, install

from presets_examples.venues import build_builtin_catalog
from presets_examples.venues.lab_studio import BUNDLE_ID as LAB_SCENE
from presets_examples.venues.lab_studio import VENUE_VERSION as LAB_VERSION
from test_twin_services.support import envelope, open_small_session
from test_twin_services.test_estimator_and_coverage import (
    GRID,
    ONE_STATION,
    SCENES,
    VENUES,
    empty_venue,
    scene_of,
)
from wsim.contracts import PrecomputedFieldRef, TwinSceneBundle, TwinVenueRef, sha256_canonical
from wsim.contracts.enums import ConfidenceLevel
from wsim.contracts.errors import SchemaValidationError
from wsim.contracts.twin import BiasRegressionResponse, CoverageFieldResponse, CoverageGridSpec
from wsim.gateway import create_gateway_app
from wsim.store import SqliteArtifactStore
from wsim.store.twin_store import TwinStore, seed_builtin_twin_catalog
from wsim.twin.coverage import (
    CoverageService,
    MeasuredPoint,
    MeasuredWalk,
    measurement_kind_of,
)
from wsim.twin.origin import DataOrigin, origin_of_field
from wsim.twin.pipeline import DataDictionaryService

from .conftest import Accounts, bearer, open_service

TWIN = "/api/v1/twin"
#: Where a walk of the test reads: at every column of one row of the grid.
COLUMNS = range(31)


def given(error: float | None) -> float:
    """An error the answer was to give: the test stops here when it gave none."""
    assert error is not None
    return error


def field_of(**grid: Any) -> CoverageFieldResponse:
    """A field of one station over the test grid, traced by ``grid['method']`` when named."""
    spec = GRID.model_copy(update=grid) if grid else GRID
    scene = scene_of(nodes=ONE_STATION, links=(("ue", "bs"),))
    return CoverageService().field(empty_venue(), spec, scene.scenario)


def walk_along(
    field: CoverageFieldResponse, row: int, *, bias_db: float, noise_db: float
) -> MeasuredWalk:
    """A recorded walk along one row of ``field``: what the field says at every reading, off by
    ``bias_db`` and a noise that alternates its sign from one reading to the next."""
    min_x, _, min_y, _ = field.grid.bounds_m
    return MeasuredWalk(
        walk_id=f"walk-row-{row}",
        measurement_kind="recorded",
        points=tuple(
            MeasuredPoint(
                (
                    min_x + column * field.grid.step_m,
                    min_y + row * field.grid.step_m,
                    field.grid.height_m,
                ),
                field.values[row][column] + bias_db + noise_db * (1.0 if column % 2 else -1.0),
            )
            for column in COLUMNS
        ),
    )


# --------------------------------------------------------------------------
# The Hold-out Error
# --------------------------------------------------------------------------


def test_when_the_bias_is_one_and_the_noise_small_THE_HOLD_OUT_ERROR_IS_NEAR_THE_FITTED_ONE() -> (
    None
):
    """Two walks made with one bias: the line fitted on the first is as far from the second, which
    it never saw, as from the first."""
    field = field_of()
    west = walk_along(field, 5, bias_db=-6.0, noise_db=0.2)
    east = walk_along(field, 3, bias_db=-6.0, noise_db=0.2)

    fit = CoverageService().fit_measured_bias(field, [west, east])

    assert fit.held_out_by == "walk" and fit.held_out_count == 31 and fit.sample_count == 62
    assert fit.slope == pytest.approx(1.0, abs=0.01) and fit.intercept_db == pytest.approx(
        -6.0, abs=0.5
    )
    assert fit.mae_db == pytest.approx(0.2, abs=0.1)
    assert fit.held_out_mae_db == pytest.approx(fit.mae_db, abs=0.15)
    assert fit.held_out_rmse_db == pytest.approx(fit.rmse_db, abs=0.2)
    # Before any Calibration the field was off by the bias on the walk held out; after it, by the
    # noise alone.
    assert fit.uncalibrated_mae_db == pytest.approx(6.0, abs=0.3)
    assert fit.uncalibrated_rmse_db == pytest.approx(6.0, abs=0.3)
    assert given(fit.uncalibrated_mae_db) > given(fit.held_out_mae_db)


def test_when_the_held_out_walk_is_biased_differently_THE_HOLD_OUT_ERROR_IS_THE_LARGER() -> None:
    """As the walks of the reference page are: the third walk lies about three decibels above the
    line the first two give, and only the points held out can show it."""
    field = field_of()
    west = walk_along(field, 5, bias_db=-6.0, noise_db=0.2)
    passage = walk_along(field, 3, bias_db=-3.0, noise_db=0.2)

    fit = CoverageService().fit_measured_bias(field, [west, passage])

    assert fit.held_out_by == "walk"
    assert fit.mae_db == pytest.approx(0.2, abs=0.1)
    assert fit.held_out_mae_db == pytest.approx(3.0, abs=0.4)
    assert given(fit.held_out_mae_db) > fit.mae_db + 2.0
    assert given(fit.held_out_rmse_db) > fit.rmse_db + 2.0


def test_a_fit_on_no_reading_of_the_field_MAKES_NO_FIELD_MARKED_CALIBRATED() -> None:
    """A walk none of whose readings lies on the field's grid fits nothing: the answer names no
    corrected field, no field is kept as calibrated, and the answer carries the confidence of the
    field as it stands. Before, a copy of the field was kept under the calibrated name, labelled
    as calibrated by measurement though nothing had been."""
    field = field_of()
    walk = walk_along(field, 5, bias_db=-6.0, noise_db=0.2)
    off_grid = MeasuredWalk(
        walk.walk_id,
        tuple(
            MeasuredPoint((point.position_m[0] + 1000.0, *point.position_m[1:]), point.rsrp_dbm)
            for point in walk.points
        ),
        "recorded",
    )
    service = CoverageService()

    fit = service.fit_measured_bias(field, off_grid)

    assert fit.sample_count == 0 and fit.corrected_field_id is None
    assert fit.held_out_count == 0 and fit.held_out_mae_db is None
    assert service.field_of(f"{field.field_id}-calibrated") is None
    assert fit.confidence_level is ConfidenceLevel.MODEL_ASSUMPTION


def test_a_venue_with_one_walk_HAS_ITS_POINTS_HELD_OUT_BY_GROUP() -> None:
    """One walk is cut along its order: the last third of its readings are held out, and the rest
    are fitted on."""
    field = field_of()
    walk = walk_along(field, 5, bias_db=-6.0, noise_db=0.2)

    fit = CoverageService().fit_measured_bias(field, walk)

    assert fit.held_out_by == "group"
    assert (fit.sample_count, fit.held_out_count) == (31, 10)
    assert fit.mae_db == pytest.approx(0.2, abs=0.1)
    assert fit.held_out_mae_db == pytest.approx(fit.mae_db, abs=0.15)
    assert fit.uncalibrated_mae_db == pytest.approx(6.0, abs=0.3)


def test_a_walk_too_short_to_hold_anyTHING_OUT_OF_REPORTS_NO_HOLD_OUT_ERROR() -> None:
    field = field_of()
    two_readings = walk_along(field, 5, bias_db=-6.0, noise_db=0.2)
    two_readings = MeasuredWalk(two_readings.walk_id, two_readings.points[:2], "recorded")

    fit = CoverageService().fit_measured_bias(field, two_readings)

    assert (fit.sample_count, fit.held_out_count, fit.held_out_by) == (2, 0, None)
    assert fit.held_out_mae_db is None and fit.uncalibrated_mae_db is None
    assert fit.held_out_rmse_db is None and fit.uncalibrated_rmse_db is None


def test_the_fields_the_fit_ALWAYS_HAD_KEEP_THEIR_NAMES_AND_WHAT_THEY_SAY() -> None:
    """The line is the least-squares line over the points it was fitted on, worked out here on its
    own; ``sample_count`` counts every reading on the grid; ``mae_db`` and ``rmse_db`` are that
    line's errors on the fitted points; and a field corrected by the line is still made."""
    field = field_of()
    walk = walk_along(field, 5, bias_db=-6.0, noise_db=0.2)
    service = CoverageService()

    fit = service.fit_measured_bias(field, walk)

    model = np.array([field.values[5][column] for column in range(21)])  # the first 21 of 31
    observed = np.array([point.rsrp_dbm for point in walk.points[:21]])
    slope, intercept = np.polyfit(model, observed, 1)
    assert fit.slope == pytest.approx(slope) and fit.intercept_db == pytest.approx(intercept)
    assert fit.sample_count == 31 and fit.held_out_count == 10
    residuals = observed - (slope * model + intercept)
    assert fit.mae_db == pytest.approx(float(np.abs(residuals).mean()))
    assert fit.rmse_db == pytest.approx(float(np.sqrt((residuals**2).mean())))
    total = float(((observed - observed.mean()) ** 2).sum())
    assert fit.r_squared == pytest.approx(1.0 - float((residuals**2).sum()) / total)
    assert fit.corrected_field_id == f"{field.field_id}-calibrated"
    assert fit.confidence_level is ConfidenceLevel.HYBRID_CALIBRATED
    corrected = service.field_of(fit.corrected_field_id or "")
    assert corrected is not None and corrected.source == "measured_calibrated"
    assert corrected.values[5][10] == pytest.approx(slope * field.values[5][10] + intercept)


#: The answer of a fit as the gateway wrote it before the hold-out was reported: nine fields.
WRITTEN_BEFORE: dict[str, Any] = {
    "field_id": "coverage-lab-9d0f4c2b7a11",
    "sample_count": 16,
    "intercept_db": -7.1,
    "slope": 1.49,
    "r_squared": 0.9991,
    "mae_db": 0.07,
    "rmse_db": 0.08,
    "corrected_field_id": "coverage-lab-9d0f4c2b7a11-calibrated",
    "confidence_level": "hybrid_calibrated",
}


def test_a_fit_written_before_the_hold_out_WAS_REPORTED_READS_AS_IT_DID() -> None:
    read = BiasRegressionResponse.model_validate_json(json.dumps(WRITTEN_BEFORE))

    assert read.model_dump(mode="json", exclude_unset=True) == WRITTEN_BEFORE
    assert read.field_id == WRITTEN_BEFORE["field_id"] and read.sample_count == 16
    # What it does not say is said to be absent, not guessed: nothing was held out of it.
    assert read.held_out_count == 0 and read.held_out_by is None
    assert read.uncalibrated_mae_db is None and read.held_out_mae_db is None
    assert read.measurement_kind is None


# --------------------------------------------------------------------------
# The Data Origin of a coverage field
# --------------------------------------------------------------------------


def without_sionna(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "sionna", None)
    monkeypatch.setitem(sys.modules, "sionna.rt", None)


def test_a_field_the_built_in_caster_computed_SAYS_SO_IN_THE_GLOSSARYS_TERMS() -> None:
    field = field_of()

    origin = origin_of_field(field)

    assert field.source == "builtin_ray_caster"
    assert origin == DataOrigin(kind="geometry", computed_by="builtin_ray_caster", is_estimate=True)
    assert origin.asked_of is None and origin.fell_back is False


def test_a_field_sionna_rt_traced_through_THE_ADAPTERS_STAND_IN_SAYS_SIONNA_RT_COMPUTED_IT(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install(monkeypatch, FakeSionnaRt())

    field = field_of(method="sionna_rt")
    origin = origin_of_field(field)

    assert field.source == "sionna_rt" and field.grid.method == "sionna_rt"
    assert origin == DataOrigin(kind="geometry", computed_by="sionna_rt", is_estimate=True)
    assert origin.fell_back is False


def test_a_field_asked_of_sionna_rt_ON_A_HOST_WITHOUT_IT_SAYS_THE_BUILT_IN_CASTER_TRACED_IT(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fallback is in the answer of the field itself, and not only in a trace file's metadata:
    who was asked and who computed it are both said."""
    without_sionna(monkeypatch)

    field = field_of(method="sionna_rt")
    origin = origin_of_field(field)

    assert field.grid.method == "sionna_rt" and field.source == "builtin_ray_caster"
    assert origin.computed_by == "builtin_ray_caster" and origin.asked_of == "sionna_rt"
    assert origin.fell_back is True and origin.kind == "geometry"


def test_a_calibrated_field_STILL_SAYS_WHO_TRACED_THE_MODEL_UNDER_THE_CALIBRATION(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A field asked of Sionna RT on a host without it, then calibrated: the calibrated field is
    not passed off as Sionna RT's."""
    without_sionna(monkeypatch)
    field = field_of(method="sionna_rt")
    service = CoverageService()

    fit = service.fit_measured_bias(field, walk_along(field, 5, bias_db=-6.0, noise_db=0.2))
    corrected = service.field_of(fit.corrected_field_id or "")

    assert corrected is not None
    assert corrected.source == "measured_calibrated"
    assert corrected.grid.method == "builtin_ray_caster"
    assert origin_of_field(corrected).computed_by == "builtin_ray_caster"
    assert origin_of_field(corrected).is_estimate is True


# --------------------------------------------------------------------------
# What the laboratory's walks are, and the Calibration of a field against them
# --------------------------------------------------------------------------


def lab_walks() -> list[PrecomputedFieldRef]:
    lab = VENUES["lab-studio"]
    return [ref for ref in lab.precomputed_fields if ref.kind == "measured_walk"]


def test_the_walks_of_the_laboratory_ARE_MARKED_AS_SYNTHETIC_REFERENCE_DATA() -> None:
    walks = lab_walks()

    assert [ref.field_id for ref in walks] == ["walk-test-1", "walk-test-2", "walk-test-3"]
    for ref in walks:
        assert measurement_kind_of(ref) == "synthetic_reference"
        assert ref.method == "synthetic_reference"
        assert "合成参考数据" in ref.name and "实测" not in ref.name
        assert "not a recording" in ref.source_note
    assert VENUES["lab-studio"].version == LAB_VERSION == "1.1.0"


def test_a_field_of_the_laboratory_IS_CALIBRATED_ON_ITS_WALKS_AND_SAYS_THEY_ARE_NOT_A_MEASUREMENT(
    store: SqliteArtifactStore,
) -> None:
    """The laboratory's three walks are fitted two against one: the last is held out. The answer
    says the venue is calibrated, and that what it was calibrated against is synthetic reference
    data, which is not a measurement."""
    with TwinStore(store) as twin_store:
        seed_builtin_twin_catalog(twin_store)
    lab = VENUES["lab-studio"]
    read = lambda uri, digest: store.verify_file_sha256(uri, digest).read_bytes()  # noqa: E731
    service = CoverageService()
    field = service.field(
        lab,
        CoverageGridSpec(bounds_m=lab.bounds_m[:4], step_m=1.0),
        SCENES[LAB_SCENE].scenario,
    )

    calibration = service.calibrate(field, lab, read)

    assert calibration.calibrated is True and calibration.reason is None
    assert calibration.measurement_kind == "synthetic_reference"
    assert calibration.walk_count == 3
    assert calibration.fit is not None
    walks = service.walks_of(lab, read)
    fit = calibration.fit
    assert fit.held_out_by == "walk"
    # The last walk is held out whole, and every reading of the three lies on the field's grid.
    assert fit.held_out_count == len(walks[-1].points)
    assert fit.sample_count == sum(len(walk.points) for walk in walks)
    assert fit.measurement_kind == "synthetic_reference"
    # The calibration brings the field closer on the walk it never saw, and that walk — through
    # the partition's passage — is still farther from the line than the two it was fitted on.
    assert given(fit.uncalibrated_mae_db) > given(fit.held_out_mae_db) > fit.mae_db
    # What stands behind the field and behind what corrected it.
    assert calibration.field_origin.computed_by == "builtin_ray_caster"
    assert calibration.measurement_origin == DataOrigin(
        kind="geometry",
        computed_by="synthetic_reference",
        is_estimate=False,
        note="made by a program from the venue's own geometry: not a measurement",
    )
    assert calibration.fit.confidence_level is ConfidenceLevel.HYBRID_CALIBRATED


def test_a_field_calibrated_against_synthetic_walks_IS_NOT_SAID_TO_BE_CALIBRATED_BY_A_MEASUREMENT(
    store: SqliteArtifactStore,
) -> None:
    """The laboratory's walks are synthetic reference data. A field calibrated against them is
    calibrated all the same, but its origin must not say a measurement stands behind the
    calibration (Q36: no measurement has been connected)."""
    with TwinStore(store) as twin_store:
        seed_builtin_twin_catalog(twin_store)
    lab = VENUES["lab-studio"]
    read = lambda uri, digest: store.verify_file_sha256(uri, digest).read_bytes()  # noqa: E731
    service = CoverageService()
    field = service.field(
        lab,
        CoverageGridSpec(bounds_m=lab.bounds_m[:4], step_m=1.0),
        SCENES[LAB_SCENE].scenario,
    )

    calibrated = service.calibrated_field(field, lab, read)

    origin = origin_of_field(calibrated)
    assert origin.computed_by == "builtin_ray_caster" and origin.is_estimate is True
    assert "measurement" not in origin.note


def test_a_field_asked_for_calibrated_IS_ANSWERED_WITH_THE_CALIBRATION_AND_NOT_FITTED_AGAIN(
    store: SqliteArtifactStore,
) -> None:
    with TwinStore(store) as twin_store:
        seed_builtin_twin_catalog(twin_store)
    lab = VENUES["lab-studio"]
    read = lambda uri, digest: store.verify_file_sha256(uri, digest).read_bytes()  # noqa: E731
    service = CoverageService()
    field = service.field(
        lab,
        CoverageGridSpec(bounds_m=lab.bounds_m[:4], step_m=1.0),
        SCENES[LAB_SCENE].scenario,
    )

    calibrated = service.calibrated_field(field, lab, read)
    again = service.calibrated_field(field, lab, read)

    assert calibrated.source == "measured_calibrated"
    assert again is calibrated  # the calibration the service already held: nothing was fitted again
    assert calibrated.values != field.values


def test_a_field_fitted_to_one_walk_IS_ANSWERED_CALIBRATED_AGAINST_EVERY_WALK(
    store: SqliteArtifactStore,
) -> None:
    """The fit of one named walk keeps a corrected field under the same name as the Calibration
    against every walk. Asked for the calibrated field, the answer is the Calibration against
    every walk — the one whose errors /coverage/calibration reports — and not the fit of the one
    walk that happened to be made last."""
    with TwinStore(store) as twin_store:
        seed_builtin_twin_catalog(twin_store)
    lab = VENUES["lab-studio"]
    read = lambda uri, digest: store.verify_file_sha256(uri, digest).read_bytes()  # noqa: E731
    service = CoverageService()
    field = service.field(
        lab,
        CoverageGridSpec(bounds_m=lab.bounds_m[:4], step_m=1.0),
        SCENES[LAB_SCENE].scenario,
    )
    second = service.measured_walk_of(lab, "walk-test-2", read)
    assert second is not None
    one = service.fit_measured_bias(field, second)

    calibrated = service.calibrated_field(field, lab, read)
    every = CoverageService().calibrate(field, lab, read).fit

    assert one.sample_count > 0 and every is not None
    # The two are different lines, or this test would show nothing.
    assert one.intercept_db != pytest.approx(every.intercept_db)
    for row, column in ((0, 0), (3, 5), (6, 12), (6, 0)):
        value = field.values[row][column]
        assert calibrated.values[row][column] == pytest.approx(
            every.slope * value + every.intercept_db
        )
        assert calibrated.values[row][column] != pytest.approx(one.slope * value + one.intercept_db)


def test_a_field_asked_for_calibrated_again_ON_A_NEW_VERSION_OF_ITS_VENUE_IS_CALIBRATED_AGAIN(
    store: SqliteArtifactStore,
) -> None:
    """A field is named by its values and its grid, so the same field over a venue stored again
    under a new version — its walks imported anew — has the same id. The calibration held for the
    earlier version's walks is not answered for the new one: the field is calibrated against the
    walks of the version asked of."""
    with TwinStore(store) as twin_store:
        seed_builtin_twin_catalog(twin_store)
    lab = VENUES["lab-studio"]
    read = lambda uri, digest: store.verify_file_sha256(uri, digest).read_bytes()  # noqa: E731
    service = CoverageService()
    grid = CoverageGridSpec(bounds_m=lab.bounds_m[:4], step_m=1.0)
    scene = SCENES[LAB_SCENE].scenario
    earlier = service.field(lab, grid, scene)
    service.calibrated_field(earlier, lab, read)

    # The new version ships other walks: two, where the earlier version ships three. Its line is
    # fitted on the first and the second is held out, and it is not the earlier version's line.
    anew = lab.model_copy(
        update={
            "version": "2.0.0",
            "precomputed_fields": tuple(
                ref for ref in lab.precomputed_fields if ref.field_id != "walk-test-3"
            ),
        }
    )
    field = service.field(anew, grid, scene)
    assert field.field_id == earlier.field_id and field.venue_version == "2.0.0"

    calibrated = service.calibrated_field(field, anew, read)

    assert calibrated.venue_version == "2.0.0"
    against_new = CoverageService().calibrate(field, anew, read)
    against_earlier = CoverageService().calibrate(earlier, lab, read)
    every, before = against_new.fit, against_earlier.fit
    assert (against_new.walk_count, against_earlier.walk_count) == (2, 3)
    assert every is not None and before is not None
    # The two are different lines, or this test would show nothing.
    assert (every.slope, every.intercept_db) != pytest.approx((before.slope, before.intercept_db))
    points = ((0, 0), (3, 5), (6, 12), (6, 0))
    for row, column in points:
        value = field.values[row][column]
        assert calibrated.values[row][column] == pytest.approx(
            every.slope * value + every.intercept_db
        )
    # The field follows the walks of the version asked of, and not the earlier version's.
    on_the_earlier_line = [
        calibrated.values[row][column]
        == pytest.approx(before.slope * field.values[row][column] + before.intercept_db)
        for row, column in points
    ]
    assert not all(on_the_earlier_line)


def test_where_no_measurement_EXISTS_THE_ANSWER_SAYS_THE_VENUE_IS_NOT_CALIBRATED() -> None:
    field = field_of()
    service = CoverageService()
    read = lambda uri, digest: b""  # noqa: E731

    calibration = service.calibrate(field, empty_venue(), read)

    assert calibration.calibrated is False and calibration.reason == "no_measurement"
    assert calibration.fit is None and calibration.measurement_kind is None
    assert calibration.measurement_origin is None
    with pytest.raises(SchemaValidationError) as refused:
        service.calibrated_field(field, empty_venue(), read)
    assert refused.value.details["reason"] == "venue_not_calibrated"
    assert "not calibrated" in str(refused.value)


def test_a_venue_whose_READINGS_LIE_OFF_THE_FIELD_S_GRID_IS_NOT_CALIBRATED(
    store: SqliteArtifactStore,
) -> None:
    """The laboratory's walks all lie within the laboratory. A field asked over ground beside it
    has none of their readings on its grid, so nothing can be fitted: the venue is not calibrated
    for that field, no field marked calibrated is kept, and asking for one is refused."""
    with TwinStore(store) as twin_store:
        seed_builtin_twin_catalog(twin_store)
    lab = VENUES["lab-studio"]
    read = lambda uri, digest: store.verify_file_sha256(uri, digest).read_bytes()  # noqa: E731
    service = CoverageService()
    beside = CoverageGridSpec(bounds_m=(100.0, 120.0, 100.0, 120.0), step_m=10.0)
    field = service.field(lab, beside, SCENES[LAB_SCENE].scenario)

    calibration = service.calibrate(field, lab, read)

    assert calibration.walk_count == 3 and calibration.calibrated is False
    assert calibration.reason == "no_measured_point_on_the_field"
    # The venue ships walks, and the answer says what they are, though none lies on the field.
    assert calibration.measurement_kind == "synthetic_reference"
    assert calibration.measurement_origin is not None
    assert calibration.fit is None
    assert service.field_of(f"{field.field_id}-calibrated") is None
    with pytest.raises(SchemaValidationError) as refused:
        service.calibrated_field(field, lab, read)
    assert refused.value.details == {
        "venue_id": "lab-studio",
        "field_id": field.field_id,
        "reason": "venue_not_calibrated",
        "cause": "no_measured_point_on_the_field",
    }


def test_a_field_asked_for_without_calibration_CARRIES_NONE() -> None:
    """A field as it is computed is nobody's calibration: it says who traced it, and no
    measurement stands behind it."""
    field = field_of()

    assert field.source == "builtin_ray_caster"
    assert field.confidence_level is ConfidenceLevel.MODEL_ASSUMPTION
    assert origin_of_field(field).computed_by == "builtin_ray_caster"
    assert "calibrat" not in origin_of_field(field).note


#: The name the build before the walks were marked shipped the laboratory's scene under. That
#: scene named the laboratory's earlier version, and a store seeded then keeps it under that name.
EARLIER_LAB_SCENE = "lab-studio-patrol"


def stored_as_the_earlier_build_did(store: SqliteArtifactStore) -> TwinSceneBundle:
    """Put into ``store`` what a build before the walks were marked put there, and return the
    scene as stored: the laboratory under version ``1.0.0``, its three walks saying nothing of
    what made them — an empty ``method``, as a recorded walk's is — and its scene under the name
    that build shipped it under, naming that version."""
    catalog = build_builtin_catalog()
    shipped_venue = next(venue for venue in catalog.venues if venue.venue_id == "lab-studio")
    shipped_scene = next(b for b in catalog.bundles if b.bundle_id == LAB_SCENE)
    earlier_venue = shipped_venue.model_copy(
        update={
            "version": "1.0.0",
            "precomputed_fields": tuple(
                ref.model_copy(update={"method": ""}) if ref.kind == "measured_walk" else ref
                for ref in shipped_venue.precomputed_fields
            ),
        }
    )
    earlier_scene = shipped_scene.model_copy(
        update={
            "bundle_id": EARLIER_LAB_SCENE,
            "venue": TwinVenueRef(
                venue_id="lab-studio", version="1.0.0", sha256=sha256_canonical(earlier_venue)
            ),
        }
    )
    with TwinStore(store) as twin:
        twin.save_venue(earlier_venue)
        twin.save_scene_bundle(earlier_scene)
    return earlier_scene


def test_the_gateway_starts_on_a_store_seeded_BEFORE_THE_WALKS_WERE_MARKED(
    store: SqliteArtifactStore, caplog: pytest.LogCaptureFixture
) -> None:
    """A store seeded before this work holds the laboratory under its earlier version and the
    scene that names it, under the name that build shipped. The gateway starts on it all the
    same: the laboratory whose walks are marked is seeded beside the earlier version, and the
    scene this build ships — under a name of its own, since it names that version — beside the
    earlier scene, which is kept as it is. Nothing is refused, so nothing is warned of."""
    earlier_scene = stored_as_the_earlier_build_did(store)

    with caplog.at_level(logging.WARNING, logger="wsim.gateway.service"):
        service = open_service(store)
    try:
        listed = service.twin_store.list_venues()
        assert sorted(item.version for item in listed if item.venue_id == "lab-studio") == [
            "1.0.0",
            LAB_VERSION,
        ]
        assert len(listed) == len(build_builtin_catalog().venues) + 1
        # The earlier scene is kept under its name, and the shipped one stands beside it.
        assert service.twin_store.get_scene_bundle(EARLIER_LAB_SCENE) == earlier_scene
        shipped = service.twin_store.get_scene_bundle(LAB_SCENE)
        assert shipped == next(
            b for b in build_builtin_catalog().bundles if b.bundle_id == LAB_SCENE
        )
        marked = service.twin_store.get_venue("lab-studio", LAB_VERSION)
        assert {
            measurement_kind_of(ref)
            for ref in marked.precomputed_fields
            if ref.kind == "measured_walk"
        } == {"synthetic_reference"}
    finally:
        service.close()

    assert not [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING and record.name == "wsim.gateway.service"
    ]


def test_on_a_store_seeded_before_A_FIELD_OF_NO_SCENE_OPENS_THE_LATEST_VERSION(
    store: SqliteArtifactStore, accounts: Accounts
) -> None:
    """A coverage field asked of no scene in particular is computed for the scene of the venue
    that names its newest version.

    The scene kept under the name the earlier build shipped names the laboratory's version
    ``1.0.0``, whose walks say nothing of what made them. The scene this build ships has a name of
    its own and names ``1.1.0``, so a store seeded before holds both; of the two, the one that
    names the newest version is the one a field is computed from, and its calibration is answered
    as made on synthetic reference data, as the marking of the walks was for (Q36). The earlier
    scene, named in a request, still opens the earlier version: a scene of the library is never
    replaced."""
    stored_as_the_earlier_build_did(store)
    service = open_service(store)
    try:
        alice = TestClient(
            create_gateway_app(service=service), headers=bearer(store, accounts.alice)
        )
        plain = alice.post(f"{TWIN}/coverage", json={"venue_id": "lab-studio", "grid": lab_grid()})
        assert plain.status_code == 200, plain.text
        field = plain.json()
        assert field["venue_version"] == LAB_VERSION

        def calibration_of(version: str) -> Any:
            answer = alice.post(
                f"{TWIN}/coverage/calibration",
                json={
                    "venue_id": "lab-studio",
                    "venue_version": version,
                    "field_id": field["field_id"],
                },
            )
            assert answer.status_code == 200, answer.text
            return answer.json()

        of_the_newest_version = calibration_of(LAB_VERSION)
        of_the_earlier_version = calibration_of("1.0.0")

        kept = alice.post(
            f"{TWIN}/coverage",
            params={"bundle_id": EARLIER_LAB_SCENE},
            json={"venue_id": "lab-studio", "grid": lab_grid()},
        )
        assert kept.status_code == 200, kept.text
        assert kept.json()["venue_version"] == "1.0.0"
    finally:
        service.close()

    assert of_the_newest_version["calibrated"] is True
    assert of_the_newest_version["measurement_kind"] == "synthetic_reference"
    assert of_the_newest_version["measurement_origin"]["computed_by"] != "measurement"
    # The earlier version's walks are as unmarked as they were, and a calibration asked of that
    # version is answered as recorded — which is why a field is no longer computed for it.
    assert of_the_earlier_version["measurement_kind"] == "recorded"


# --------------------------------------------------------------------------
# The Data Origin of every quantity the gateway gives
# --------------------------------------------------------------------------


def test_every_field_of_the_dictionary_SAYS_WHAT_STANDS_BEHIND_IT_IN_THE_GLOSSARYS_TERMS() -> None:
    dictionary = DataDictionaryService().dictionary()
    origins = {(field.source_id, field.path): field.origin for field in dictionary.fields}

    assert ("playback_frame", "terminals[].rsrp_dbm") in origins
    for (source_id, path), origin in origins.items():
        leaf = path.rsplit(".", 1)[-1].removesuffix("[]")
        # Only what is not a quantity at all is without an origin: an identifier, a digest, a
        # unit, a version, the name of a quantity or of an engine, a statement of confidence, or
        # a coverage field's own source, which is itself the origin of its values.
        assert (
            origin is not None
            or leaf.endswith(("_id", "_sha256", "_digest"))
            or leaf
            in {
                "schema_version",
                "unit",
                "metric",
                "engine_backend",
                "confidence_level",
                "source",
            }
        ), (source_id, path, origin)
        if origin is not None:
            assert origin.kind in {
                "configuration",
                "geometry",
                "engine_statistic",
                "collected_data",
                "network_event",
            }, (source_id, path)

    def origin_in(source_id: str, path: str) -> DataOrigin:
        """The origin of one field that has one: the test stops here if it has none."""
        origin = origins[source_id, path]
        assert origin is not None, (source_id, path)
        return origin

    # A quantity of a run is the engine's own statistic and never an estimate...
    assert origin_in("playback_frame", "terminals[].rsrp_dbm") == DataOrigin(
        kind="engine_statistic", computed_by="simulation_engine"
    )
    assert origin_in("packet_trace", "effective_sinr_db").is_estimate is False
    assert (
        origin_in("run_resources", "stations[].carrying_efficiency_bytes_per_prb").kind
        == "engine_statistic"
    )
    # ...a coverage field is a derivation from geometry and an estimate, whoever traced it...
    assert origin_in("coverage_field", "values") == DataOrigin(
        kind="geometry", is_estimate=True, note="who traced it is the field's own source"
    )
    # ...a fit is a derivation from a Collected Data Asset, and its origin says that the readings
    # may as well be synthetic reference data, which is not one...
    fit_origin = origin_in("bias_regression", "held_out_mae_db")
    assert fit_origin.kind == "collected_data"
    assert "synthetic reference data" in fit_origin.note
    # ...and a realtime event is the site's own report.
    assert origin_in("realtime_event", "events[].payload").kind == "network_event"
    # An identifier is not a quantity: nothing stands behind it.
    assert origins["coverage_field", "field_id"] is None
    assert origins["run_resources", "run_id"] is None


# --------------------------------------------------------------------------
# Over the gateway
# --------------------------------------------------------------------------


def lab_grid() -> dict[str, Any]:
    return {"bounds_m": list(VENUES["lab-studio"].bounds_m[:4]), "step_m": 1.0}


def test_over_http_a_field_is_asked_FOR_CALIBRATED_OR_NOT(as_alice: TestClient) -> None:
    plain = as_alice.post(
        f"{TWIN}/coverage",
        params={"bundle_id": LAB_SCENE},
        json={"venue_id": "lab-studio", "grid": lab_grid()},
    )
    calibrated = as_alice.post(
        f"{TWIN}/coverage",
        params={"bundle_id": LAB_SCENE, "calibrated": "true"},
        json={"venue_id": "lab-studio", "grid": lab_grid()},
    )

    assert plain.status_code == 200, plain.text
    assert calibrated.status_code == 200, calibrated.text
    assert plain.json()["source"] == "builtin_ray_caster"
    assert calibrated.json()["source"] == "measured_calibrated"
    assert calibrated.json()["confidence_level"] == "hybrid_calibrated"
    assert calibrated.json()["grid"]["method"] == "builtin_ray_caster"
    assert calibrated.json()["field_id"] == f"{plain.json()['field_id']}-calibrated"
    assert calibrated.json()["values"] != plain.json()["values"]
    # Asked for without calibration a second time, the field is the same field.
    again = as_alice.post(
        f"{TWIN}/coverage",
        params={"bundle_id": LAB_SCENE},
        json={"venue_id": "lab-studio", "grid": lab_grid()},
    )
    assert again.json() == plain.json()


def test_over_http_the_calibration_of_a_field_SAYS_WHAT_IT_WAS_MADE_AGAINST(
    as_alice: TestClient,
) -> None:
    field = as_alice.post(
        f"{TWIN}/coverage",
        params={"bundle_id": LAB_SCENE},
        json={"venue_id": "lab-studio", "grid": lab_grid()},
    ).json()

    answer = as_alice.post(
        f"{TWIN}/coverage/calibration",
        json={
            "venue_id": "lab-studio",
            "venue_version": LAB_VERSION,
            "field_id": field["field_id"],
        },
    )

    assert answer.status_code == 200, answer.text
    calibration = answer.json()
    assert calibration["calibrated"] is True
    assert calibration["measurement_kind"] == "synthetic_reference"
    assert calibration["field_origin"]["computed_by"] == "builtin_ray_caster"
    fit = calibration["fit"]
    assert fit["held_out_by"] == "walk" and fit["held_out_count"] == 36
    assert fit["uncalibrated_mae_db"] > fit["held_out_mae_db"] > fit["mae_db"]
    assert set(fit) >= set(WRITTEN_BEFORE)  # the answer of the fit keeps the fields it always had


def test_over_http_a_venue_without_a_measurement_IS_SAID_TO_BE_NOT_CALIBRATED(
    as_alice: TestClient,
) -> None:
    open_small_session(as_alice, live_site=False)  # stores the small venue and its scene
    grid = {"bounds_m": [0.0, 200.0, 0.0, 100.0], "step_m": 20.0}
    computed = as_alice.post(
        f"{TWIN}/coverage",
        params={"bundle_id": "small-scene"},
        json={"venue_id": "small-venue", "grid": grid},
    )
    assert computed.status_code == 200, computed.text
    field = computed.json()

    calibration = as_alice.post(
        f"{TWIN}/coverage/calibration",
        json={
            "venue_id": "small-venue",
            "venue_version": "1.0.0",
            "field_id": field["field_id"],
        },
    )
    asked_calibrated = as_alice.post(
        f"{TWIN}/coverage",
        params={"bundle_id": "small-scene", "calibrated": "true"},
        json={"venue_id": "small-venue", "grid": grid},
    )

    assert calibration.status_code == 200, calibration.text
    assert calibration.json()["calibrated"] is False
    assert calibration.json()["reason"] == "no_measurement"
    assert calibration.json()["fit"] is None
    refused = envelope(asked_calibrated, 400, "SCHEMA_VALIDATION_ERROR")
    assert refused["details"]["reason"] == "venue_not_calibrated"


def test_over_http_a_walk_the_venue_does_not_ship_IS_NOT_FOUND(as_alice: TestClient) -> None:
    """The fit of one named walk keeps its refusal of a walk the venue does not ship."""
    field = as_alice.post(
        f"{TWIN}/coverage",
        params={"bundle_id": LAB_SCENE},
        json={"venue_id": "lab-studio", "grid": lab_grid()},
    ).json()

    answer = as_alice.post(
        f"{TWIN}/coverage/bias-regression",
        json={
            "venue_id": "lab-studio",
            "field_id": field["field_id"],
            "asset_id": "walk-test-9",
            "asset_version": LAB_VERSION,
            "binding_map": {},
        },
    )

    envelope(answer, 404, "RESOURCE_NOT_FOUND")


def test_over_http_a_fit_on_no_reading_of_the_field_NAMES_NO_CORRECTED_FIELD(
    as_alice: TestClient,
) -> None:
    """A field asked over ground beside the laboratory's walks: the fit of a walk against it has
    no reading to stand on, and the answer names no corrected field."""
    beside = {"bounds_m": [100.0, 120.0, 100.0, 120.0], "step_m": 10.0}
    field = as_alice.post(
        f"{TWIN}/coverage",
        params={"bundle_id": LAB_SCENE},
        json={"venue_id": "lab-studio", "grid": beside},
    ).json()

    answer = as_alice.post(
        f"{TWIN}/coverage/bias-regression",
        json={
            "venue_id": "lab-studio",
            "field_id": field["field_id"],
            "asset_id": "walk-test-1",
            "asset_version": LAB_VERSION,
            "binding_map": {},
        },
    )

    assert answer.status_code == 200, answer.text
    assert answer.json()["sample_count"] == 0
    assert answer.json()["corrected_field_id"] is None


def test_over_http_a_field_of_another_venue_IS_NOT_CALIBRATED_AGAINST_THIS_ONE(
    as_alice: TestClient,
) -> None:
    """The calibration of a field is against the walks of its own venue: the laboratory's walks
    are not fitted to a field of the small venue, whatever the request names."""
    open_small_session(as_alice, live_site=False)
    field = as_alice.post(
        f"{TWIN}/coverage",
        params={"bundle_id": "small-scene"},
        json={
            "venue_id": "small-venue",
            "grid": {"bounds_m": [0.0, 200.0, 0.0, 100.0], "step_m": 20.0},
        },
    ).json()

    answer = as_alice.post(
        f"{TWIN}/coverage/calibration",
        json={
            "venue_id": "lab-studio",
            "venue_version": LAB_VERSION,
            "field_id": field["field_id"],
        },
    )

    refused = envelope(answer, 404, "RESOURCE_NOT_FOUND")
    assert refused["details"] == {"field_id": field["field_id"], "venue_id": "lab-studio"}


def test_over_http_the_fit_of_one_walk_IS_NOT_MADE_TO_A_FIELD_OF_ANOTHER_VENUE(
    as_alice: TestClient,
) -> None:
    """The fit of one named walk is made to a field of the walk's own venue, as the calibration
    against every walk is: the laboratory's walk is not fitted to a field of the small venue,
    whatever the request names, and no field of the small venue is kept as calibrated by it."""
    open_small_session(as_alice, live_site=False)
    field = as_alice.post(
        f"{TWIN}/coverage",
        params={"bundle_id": "small-scene"},
        json={
            "venue_id": "small-venue",
            "grid": {"bounds_m": [0.0, 200.0, 0.0, 100.0], "step_m": 20.0},
        },
    ).json()

    answer = as_alice.post(
        f"{TWIN}/coverage/bias-regression",
        json={
            "venue_id": "lab-studio",
            "field_id": field["field_id"],
            "asset_id": "walk-test-1",
            "asset_version": LAB_VERSION,
            "binding_map": {},
        },
    )

    refused = envelope(answer, 404, "RESOURCE_NOT_FOUND")
    assert refused["details"] == {"field_id": field["field_id"], "venue_id": "lab-studio"}
    # Nothing stands under the name a calibrated copy of the small venue's field would be kept
    # under: the gateway keeps no such field.
    kept = as_alice.post(
        f"{TWIN}/coverage/delta",
        json={
            "current_field_id": f"{field['field_id']}-calibrated",
            "baseline_field_id": field["field_id"],
        },
    )
    envelope(kept, 404, "RESOURCE_NOT_FOUND")


def test_over_http_another_users_venue_HAS_NO_CALIBRATION_TO_READ(
    as_alice: TestClient, as_bob: TestClient
) -> None:
    """A venue of another user is not found for a calibration, as it is not found anywhere else."""
    open_small_session(as_alice, live_site=False)
    version = next(
        item["version"]
        for item in as_alice.get(f"{TWIN}/venues").json()["venues"]
        if item["venue_id"] == "small-venue"
    )

    answer = as_bob.post(
        f"{TWIN}/coverage/calibration",
        json={"venue_id": "small-venue", "venue_version": version, "field_id": "any"},
    )

    envelope(answer, 404, "RESOURCE_NOT_FOUND")


def test_over_http_the_dictionary_GIVES_EVERY_FIELD_ITS_ORIGIN(as_alice: TestClient) -> None:
    """What the engine declares is a configuration; and a fit's hold-out error, which this work
    added to the contract, is in the dictionary with the origin of a fit."""
    dictionary = as_alice.get(f"{TWIN}/data-dictionary").json()

    origins = {
        (field["source_id"], field["path"]): field["origin"] for field in dictionary["fields"]
    }
    assert origins["engine_manifest", "engine_capability_api"]["kind"] == "configuration"
    assert origins["bias_regression", "held_out_mae_db"]["kind"] == "collected_data"
    assert origins["run_resources", "stations[].node_id"] is None
    sources = {source["source_id"] for source in dictionary["sources"]}
    assert {"coverage_field", "bias_regression", "run_resources", "correlation"} <= sources
