"""Rain on a slant path, the pre-compensation of the ``Carrier Doppler Shift`` and routing over
``Inter-Satellite Link`` s, as pure functions (M4-T02).

:mod:`wsim.engine_ref.ntn_rain` reads the attenuation of rain from a frequency, a rain rate and an
elevation by ITU-R P.838-3 and P.618, and moves a transmitter's carrier against the shift its link
adds. :mod:`wsim.engine_ref.isl_routing` finds the best route over a snapshot of directed links —
by the least delay, or by the rule of the constellation: the fewest hops, then the least delay —
with a tie broken by the identifiers along the path.

Every reading is checked first against the figure the recommendation prints, then against the
properties the brief names: what is refused, what grows with what, and that a route is the best of
the simple paths when they are all enumerated. ``tests/test_m4`` is not a package, so this file
imports nothing from another test directory.
"""

from __future__ import annotations

import itertools
import math
import random
from collections.abc import Iterator
from dataclasses import FrozenInstanceError
from fractions import Fraction
from typing import Any, Literal

import pytest

from wsim.engine_ref import ntn_channel
from wsim.engine_ref.isl_routing import IslEdge, IslRoute, isl_routing_table, solve_isl_route
from wsim.engine_ref.ntn_rain import (
    DopplerPrecompResult,
    RainAttenuationResult,
    doppler_precompensate,
    rain_attenuation_db,
)
from wsim.engine_ref.orbits import carrier_doppler_shift_hz
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS

# ---------------------------------------------------------------------------
# The rain on a slant path: ITU-R P.838-3 and P.618
# ---------------------------------------------------------------------------

ZERO = RainAttenuationResult(0.0, 0.0, 0.0)

#: ITU-R P.838-3 Table 5 at 20 GHz: ``k_H, α_H, k_V, α_V``.
K_H_20_GHZ, ALPHA_H_20_GHZ = 0.09164, 1.0568
K_V_20_GHZ, ALPHA_V_20_GHZ = 0.09611, 0.9847

_A_SOUND_READING: dict[str, Any] = {
    "freq_ghz": 20.0,
    "rain_rate_mm_h": 50.0,
    "elevation_deg": 30.0,
}


def _circular(k_h: float, alpha_h: float, k_v: float, alpha_v: float) -> tuple[float, float]:
    """``k`` and ``α`` of ITU-R P.838-3 equations (4) and (5) where the elevation takes no share:
    the mean of the two linear polarisations, which circular polarisation reads at every
    elevation."""
    k = (k_h + k_v) / 2.0
    return k, (k_h * alpha_h + k_v * alpha_v) / (k_h + k_v)


def _reading_of(*positionals: float, **keywords: float) -> object:
    """What :func:`rain_attenuation_db` gives, or the class of what it raised. A station with no
    rain above it is owed the zero reading, and an error of the arithmetic is as wrong as any
    other figure."""
    try:
        return rain_attenuation_db(*positionals, **keywords)
    except ValueError as error:
        return f"raised {type(error).__name__}"


@pytest.mark.parametrize("elevation_deg", [5.0, 30.0, 90.0])
def test_no_rain_is_the_zero_reading(elevation_deg: float) -> None:
    """With no rain nothing is attenuated and there is no path through it to speak of: the reading
    is nought in all three of its figures, whatever the frequency and the elevation."""
    for freq_ghz in (0.1, 10.0, 100.0):
        assert rain_attenuation_db(freq_ghz, 0.0, elevation_deg) == ZERO


@pytest.mark.parametrize("station_height_km", [3.0, 3.5, 12.0])
def test_a_station_at_or_above_the_rain_height_is_dry(station_height_km: float) -> None:
    """The rain hangs below ``rain_height_km``, 3 km unless the caller names another. A station at
    that height or above looks up through no rain at all, however hard it rains below."""
    assert _reading_of(20.0, 50.0, 30.0, station_height_km=station_height_km) == ZERO


def test_no_rain_height_leaves_no_rain_over_any_station() -> None:
    assert _reading_of(20.0, 50.0, 30.0, rain_height_km=0.0) == ZERO


def test_the_specific_attenuation_is_the_power_law_of_p_838_3() -> None:
    """ITU-R P.838-3 Table 5 at 20 GHz: ``k_H = 0.09164``, ``α_H = 1.0568``, ``k_V = 0.09611`` and
    ``α_V = 0.9847``. Circular polarisation reads the mean of the two, and ``γ_R = k·R^α``
    (equation 1)."""
    k, alpha = _circular(K_H_20_GHZ, ALPHA_H_20_GHZ, K_V_20_GHZ, ALPHA_V_20_GHZ)
    for rate in (1.0, 10.0, 50.0, 500.0):
        reading = rain_attenuation_db(20.0, rate, 90.0)
        assert reading.specific_attenuation_db_per_km == pytest.approx(k * rate**alpha, rel=1e-12)


@pytest.mark.parametrize("elevation_deg", [5.0, 30.0, 60.0, 89.0])
@pytest.mark.parametrize("freq_ghz", [1.0, 4.0, 10.0, 20.0, 30.0, 40.0])
def test_the_tilt_blends_the_two_linear_polarisations_as_p_838_3_reads_them(
    freq_ghz: float, elevation_deg: float
) -> None:
    """ITU-R P.838-3, equations (4) and (5): ``k`` and ``k·α`` are the mean of the horizontal and
    the vertical figure apart from a share ``cos²(elevation)·cos(2·tilt)`` of half their
    difference. A tilt of 0° is horizontal, 90° vertical and 45° circular. The horizontal and the
    vertical coefficients are read here from the engine's own table of the same recommendation."""
    k_h, alpha_h = ntn_channel.rain_coefficients(freq_ghz * 1e9, "horizontal")
    k_v, alpha_v = ntn_channel.rain_coefficients(freq_ghz * 1e9, "vertical")
    share = math.cos(math.radians(elevation_deg)) ** 2
    for tilt_deg, sign in ((0.0, 1.0), (90.0, -1.0), (45.0, 0.0)):
        part = sign * share
        k = (k_h + k_v + (k_h - k_v) * part) / 2.0
        alpha = (k_h * alpha_h + k_v * alpha_v + (k_h * alpha_h - k_v * alpha_v) * part) / (2.0 * k)
        reading = rain_attenuation_db(freq_ghz, 50.0, elevation_deg, polarization_tilt_deg=tilt_deg)
        assert reading.specific_attenuation_db_per_km == pytest.approx(k * 50.0**alpha, rel=1e-12)


def test_the_table_agrees_with_the_engine_s_own_rows_from_1_to_40_ghz() -> None:
    """``wsim.engine_ref.ntn_channel`` reads the same rows of ITU-R P.838-3 from 1 to 40 GHz and
    takes circular polarisation as the mean of the two linear ones. At every one of those rows the
    specific attenuation towards the zenith is the same figure in both modules."""
    rows = (1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 5.5, 6.0, *range(7, 41))
    for freq_ghz in rows:
        engine = ntn_channel.rain_specific_attenuation_db_per_km(
            freq_ghz * 1e9, 50.0, polarization="circular"
        )
        mine = rain_attenuation_db(freq_ghz, 50.0, 90.0).specific_attenuation_db_per_km
        assert mine == pytest.approx(engine, rel=1e-12)


def test_the_table_runs_to_100_ghz_and_is_read_between_two_rows_on_the_logarithm() -> None:
    """ITU-R P.838-3 gives the logarithm of ``k``, and ``α`` itself, as functions of the logarithm
    of the frequency, and prints them in Table 5 from 1 to 1 000 GHz. At 100 GHz ``k_H = 1.3671``
    and ``k_V = 1.3680``; at 1 GHz ``k_H = 0.0000259`` and ``k_V = 0.0000308``. Between two rows —
    at ``sqrt(30·31)`` GHz, midway on the logarithm — ``k`` is the geometric mean of the two and
    ``α`` their arithmetic mean. Below 1 GHz the recommendation reads nothing: the first row is
    held there, where the attenuation is negligible."""
    at_100 = rain_attenuation_db(100.0, 1.0, 90.0).specific_attenuation_db_per_km
    assert at_100 == pytest.approx((1.3671 + 1.3680) / 2.0, rel=1e-12)
    at_1 = rain_attenuation_db(1.0, 1.0, 90.0).specific_attenuation_db_per_km
    assert at_1 == pytest.approx((0.0000259 + 0.0000308) / 2.0, rel=1e-12)
    midway, alpha = _circular(
        math.sqrt(0.2403 * 0.2588),
        (0.9485 + 0.9392) / 2.0,
        math.sqrt(0.2291 * 0.2465),
        (0.9129 + 0.9055) / 2.0,
    )
    reading = rain_attenuation_db(math.sqrt(30.0 * 31.0), 50.0, 90.0)
    assert reading.specific_attenuation_db_per_km == pytest.approx(midway * 50.0**alpha, rel=1e-12)
    for freq_ghz in (0.1, 0.25, 0.5, 0.99):
        held = rain_attenuation_db(freq_ghz, 1.0, 90.0).specific_attenuation_db_per_km
        assert held == at_1


def test_above_6_ghz_each_row_of_the_table_attenuates_more_and_less_steeply() -> None:
    """The shape of ITU-R P.838-3 Table 5 from 6 GHz to its end at 100 GHz: ``k`` rises with every
    row and ``α`` falls with every row, so a heavier rate counts for less and less. At 1 mm/h the
    specific attenuation is ``k`` itself, and the ratio of the reading at 500 mm/h to it is
    ``500^α``."""
    frequencies = [6.0, 7.0, 8.0, 9.0, *range(10, 101)]
    at_1 = [rain_attenuation_db(freq_ghz, 1.0, 90.0) for freq_ghz in frequencies]
    at_500 = [rain_attenuation_db(freq_ghz, 500.0, 90.0) for freq_ghz in frequencies]
    steepness = [
        heavy.specific_attenuation_db_per_km / light.specific_attenuation_db_per_km
        for light, heavy in zip(at_1, at_500, strict=True)
    ]
    specific = [reading.specific_attenuation_db_per_km for reading in at_1]
    assert all(earlier < later for earlier, later in itertools.pairwise(specific))
    assert all(earlier > later for earlier, later in itertools.pairwise(steepness))


def test_the_attenuation_grows_with_the_rate_and_with_the_frequency() -> None:
    rates = (0.0, 1.0, 5.0, 10.0, 25.0, 50.0, 100.0, 250.0, 500.0)
    readings = [rain_attenuation_db(20.0, rate, 30.0).attenuation_db for rate in rates]
    assert all(earlier < later for earlier, later in itertools.pairwise(readings))
    frequencies = [step / 2.0 for step in range(2, 81)]
    readings = [
        rain_attenuation_db(freq_ghz, 50.0, 30.0).attenuation_db for freq_ghz in frequencies
    ]
    assert all(earlier < later for earlier, later in itertools.pairwise(readings))


def test_the_attenuation_falls_with_the_elevation_and_at_the_zenith_is_the_rain_depth() -> None:
    """At the zenith the path through the rain is the depth of the rain itself, with nothing to
    reduce: the effective path is ``h_R − h_s`` and the attenuation the specific attenuation over
    it. Lower down the path is longer, and the reduction factor shortens it by less than that, so
    the attenuation grows towards the horizon."""
    zenith = rain_attenuation_db(20.0, 50.0, 90.0, station_height_km=0.5)
    assert zenith.effective_path_km == 2.5
    assert zenith.attenuation_db == pytest.approx(zenith.specific_attenuation_db_per_km * 2.5)
    readings = [
        rain_attenuation_db(20.0, 50.0, elevation_deg).attenuation_db
        for elevation_deg in (90.0, 60.0, 30.0, 10.0, 5.0)
    ]
    assert all(earlier < later for earlier, later in itertools.pairwise(readings))


def test_the_effective_path_is_the_slant_path_shortened_as_p_618_reads_it() -> None:
    """ITU-R P.618 §2.2.1.1: the slant path below the rain height is ``(h_R − h_s) / sin(el)``,
    at 30° through 3 km of rain 6 km, and its horizontal projection ``L_G`` that times the cosine.
    The reduction factor ``r = 1 / (1 + L_G / L_0)``, with the recommendation's ``L_0 = 35 km``,
    shortens the path, and the attenuation is the specific attenuation over the shortened path.
    The factor never exceeds one, and towards the horizon the effective path stays below ``L_0``
    however long the slant path grows."""
    reading = rain_attenuation_db(20.0, 50.0, 30.0)
    slant_km = 3.0 / math.sin(math.radians(30.0))
    horizontal_km = slant_km * math.cos(math.radians(30.0))
    reduction = 1.0 / (1.0 + horizontal_km / 35.0)
    assert reading.effective_path_km == pytest.approx(slant_km * reduction, rel=1e-12)
    assert 0.0 < reduction < 1.0
    assert reading.attenuation_db == pytest.approx(
        reading.specific_attenuation_db_per_km * reading.effective_path_km
    )
    at_the_horizon = rain_attenuation_db(20.0, 50.0, 0.001)
    assert at_the_horizon.effective_path_km < 35.0
    assert at_the_horizon.effective_path_km < 3.0 / math.sin(math.radians(0.001))
    for elevation_deg in (89.0, 75.0, 45.0, 15.0, 1.0):
        slant_km = 3.0 / math.sin(math.radians(elevation_deg))
        assert rain_attenuation_db(20.0, 50.0, elevation_deg).effective_path_km < slant_km


def test_the_ends_of_the_domain_are_read_and_whole_numbers_read_as_numbers() -> None:
    assert rain_attenuation_db(0.1, 0.0, 0.001) == ZERO
    k, alpha = _circular(1.3671, 0.6815, 1.3680, 0.6765)
    heaviest = rain_attenuation_db(100.0, 500.0, 90.0)
    assert heaviest.specific_attenuation_db_per_km == pytest.approx(k * 500.0**alpha, rel=1e-12)
    assert rain_attenuation_db(20, 50, 30) == rain_attenuation_db(20.0, 50.0, 30.0)
    assert rain_attenuation_db(
        20.0, 50.0, 30.0, polarization_tilt_deg=225.0
    ) == rain_attenuation_db(20.0, 50.0, 30.0)


def test_a_reading_depends_on_its_arguments_alone() -> None:
    """Nothing is kept between two calls: a reading is the same after other readings have been
    taken, whichever order the readings come in."""
    keys = [
        (freq_ghz, rate, elevation_deg)
        for freq_ghz in (1.0, 20.0, 100.0)
        for rate in (10.0, 50.0)
        for elevation_deg in (10.0, 90.0)
    ]
    readings = {key: rain_attenuation_db(*key) for key in keys}
    for key in reversed(keys):
        assert rain_attenuation_db(*key) == readings[key]


_BAD_RAIN_ARGUMENTS: list[dict[str, Any]] = [
    {**_A_SOUND_READING, "freq_ghz": 0.05},
    {**_A_SOUND_READING, "freq_ghz": 100.5},
    {**_A_SOUND_READING, "freq_ghz": -20.0},
    {**_A_SOUND_READING, "freq_ghz": float("nan")},
    {**_A_SOUND_READING, "freq_ghz": float("inf")},
    {**_A_SOUND_READING, "freq_ghz": True},
    {**_A_SOUND_READING, "freq_ghz": "20"},
    {**_A_SOUND_READING, "rain_rate_mm_h": -1.0},
    {**_A_SOUND_READING, "rain_rate_mm_h": 500.1},
    {**_A_SOUND_READING, "rain_rate_mm_h": float("nan")},
    {**_A_SOUND_READING, "rain_rate_mm_h": False},
    {**_A_SOUND_READING, "elevation_deg": 0.0},
    {**_A_SOUND_READING, "elevation_deg": -10.0},
    {**_A_SOUND_READING, "elevation_deg": 90.1},
    {**_A_SOUND_READING, "elevation_deg": float("inf")},
    {**_A_SOUND_READING, "elevation_deg": True},
    {**_A_SOUND_READING, "rain_height_km": -0.5},
    {**_A_SOUND_READING, "rain_height_km": float("nan")},
    {**_A_SOUND_READING, "station_height_km": -0.5},
    {**_A_SOUND_READING, "station_height_km": float("inf")},
    {**_A_SOUND_READING, "station_height_km": True},
    {**_A_SOUND_READING, "polarization_tilt_deg": float("nan")},
    {**_A_SOUND_READING, "polarization_tilt_deg": float("inf")},
    {**_A_SOUND_READING, "polarization_tilt_deg": False},
]


@pytest.mark.parametrize("arguments", _BAD_RAIN_ARGUMENTS)
def test_a_rain_reading_outside_its_domain_is_refused(arguments: dict[str, Any]) -> None:
    """A frequency outside 0.1 to 100 GHz, a rain rate outside 0 to 500 mm/h, an elevation outside
    (0°, 90°], a negative height, a boolean standing for a number and anything that is not a
    finite real number are each refused with a ``ValueError``, before anything is read."""
    with pytest.raises(ValueError):
        rain_attenuation_db(**arguments)


def test_the_rain_reading_is_frozen() -> None:
    reading = rain_attenuation_db(20.0, 50.0, 30.0)
    with pytest.raises(FrozenInstanceError):
        reading.attenuation_db = 0.0  # type: ignore[misc]


# ---------------------------------------------------------------------------
# The pre-compensation of the Carrier Doppler Shift
# ---------------------------------------------------------------------------

#: The carrier of an S band service link, in Hz.
CARRIER_HZ = 2e9
#: The radial velocity of a link whose range closes at 7.5 km/s — the rate at which the range
#: changes, negative while it closes.
CLOSING_MPS = -7500.0


def test_the_shift_is_signed_and_the_transmitter_is_moved_against_it() -> None:
    """The ``Carrier Doppler Shift`` is ``f_d = (−v_rel / c)·f_c``: positive while the range
    closes and negative while it opens, as ``wsim.engine_ref.orbits.carrier_doppler_shift_hz`` reads
    it too. The transmitter is moved against the shift it expects — ``f_tx = f_c − f_d`` — so that
    the receiver, to which the link adds the shift once more, finds the nominal carrier."""
    closing = doppler_precompensate(CARRIER_HZ, CLOSING_MPS)
    shift_hz = 7500.0 / SPEED_OF_LIGHT_MPS * CARRIER_HZ
    assert closing.nominal_freq_hz == CARRIER_HZ
    assert closing.predicted_shift_hz == pytest.approx(shift_hz, rel=1e-12)
    assert closing.compensated_tx_freq_hz == CARRIER_HZ - closing.predicted_shift_hz
    assert closing.compensated_tx_freq_hz < CARRIER_HZ
    seen_hz = closing.compensated_tx_freq_hz + closing.predicted_shift_hz
    assert seen_hz == pytest.approx(CARRIER_HZ, abs=1e-6)
    receding = doppler_precompensate(CARRIER_HZ, -CLOSING_MPS)
    assert receding.predicted_shift_hz == pytest.approx(-shift_hz, rel=1e-12)
    assert receding.compensated_tx_freq_hz > CARRIER_HZ
    engine = float(carrier_doppler_shift_hz(CLOSING_MPS, CARRIER_HZ))
    assert closing.predicted_shift_hz == pytest.approx(engine, rel=1e-12)
    still = doppler_precompensate(CARRIER_HZ, 0.0)
    assert still == DopplerPrecompResult(CARRIER_HZ, 0.0, CARRIER_HZ, 0.0)
    assert still.residual_error_hz == 0.0


def test_the_residual_is_what_a_wrong_estimate_of_the_velocity_leaves() -> None:
    """With the radial velocity known exactly nothing remains of the shift: the residual is nought.
    When the link's true velocity exceeds the estimate by ``e``, the true shift is smaller by
    ``(e / c)·f_c``: the receiver is still sent the carrier moved against the estimated shift, and
    finds the nominal carrier short by as much. The residual is signed, as the shift is, and it is
    what the receiver reads off the nominal carrier."""
    exact = doppler_precompensate(CARRIER_HZ, CLOSING_MPS)
    assert exact.residual_error_hz == 0.0
    error_mps = 10.0
    misled = doppler_precompensate(CARRIER_HZ, CLOSING_MPS, velocity_estimate_error_mps=error_mps)
    expected_hz = -error_mps / SPEED_OF_LIGHT_MPS * CARRIER_HZ
    assert misled.residual_error_hz == pytest.approx(expected_hz, rel=1e-12)
    true_shift_hz = doppler_precompensate(CARRIER_HZ, CLOSING_MPS + error_mps).predicted_shift_hz
    seen_hz = misled.compensated_tx_freq_hz + true_shift_hz
    assert seen_hz - CARRIER_HZ == pytest.approx(misled.residual_error_hz, abs=1e-5)
    overestimated = doppler_precompensate(
        CARRIER_HZ, CLOSING_MPS, velocity_estimate_error_mps=-error_mps
    )
    assert overestimated.residual_error_hz == pytest.approx(-expected_hz, rel=1e-12)
    assert misled.predicted_shift_hz == exact.predicted_shift_hz
    assert misled.compensated_tx_freq_hz == exact.compensated_tx_freq_hz


@pytest.mark.parametrize(
    ("carrier_freq_hz", "radial_velocity_mps", "velocity_estimate_error_mps"),
    [
        (0.0, CLOSING_MPS, 0.0),
        (-CARRIER_HZ, CLOSING_MPS, 0.0),
        (float("nan"), CLOSING_MPS, 0.0),
        (float("inf"), CLOSING_MPS, 0.0),
        (True, CLOSING_MPS, 0.0),
        ("2e9", CLOSING_MPS, 0.0),
        (CARRIER_HZ, float("nan"), 0.0),
        (CARRIER_HZ, float("inf"), 0.0),
        (CARRIER_HZ, False, 0.0),
        (CARRIER_HZ, CLOSING_MPS, float("nan")),
        (CARRIER_HZ, CLOSING_MPS, -float("inf")),
        (CARRIER_HZ, CLOSING_MPS, True),
    ],
)
def test_a_doppler_reading_outside_its_domain_is_refused(
    carrier_freq_hz: Any, radial_velocity_mps: Any, velocity_estimate_error_mps: Any
) -> None:
    """A carrier at or below nought, a boolean standing for a number, and anything that is not a
    finite real number are refused with a ``ValueError``."""
    with pytest.raises(ValueError):
        doppler_precompensate(
            carrier_freq_hz,
            radial_velocity_mps,
            velocity_estimate_error_mps=velocity_estimate_error_mps,
        )


def test_the_doppler_reading_is_frozen() -> None:
    reading = doppler_precompensate(CARRIER_HZ, CLOSING_MPS)
    with pytest.raises(FrozenInstanceError):
        reading.residual_error_hz = 1.0  # type: ignore[misc]


# ---------------------------------------------------------------------------
# The routes over the Inter-Satellite Links
# ---------------------------------------------------------------------------

Objective = Literal["min_hops", "min_delay"]
OBJECTIVES: tuple[Objective, ...] = ("min_delay", "min_hops")


def _snapshot() -> list[IslEdge]:
    """A snapshot of five satellites and the ``Feeder Station`` ``GW`` they reach. ``S1`` sees
    ``S3`` over one long link and over two short ones through ``S2``. The link of ``S4`` to ``S3``
    is down, so ``S4`` reaches the station only through ``S5``, over a narrow link."""
    return [
        IslEdge("S1", "S2", 0.004, 1000.0),
        IslEdge("S2", "S1", 0.004, 1000.0),
        IslEdge("S2", "S3", 0.005, 800.0),
        IslEdge("S3", "S2", 0.005, 800.0),
        IslEdge("S1", "S3", 0.020, 1200.0),
        IslEdge("S3", "S1", 0.020, 1200.0),
        IslEdge("S3", "GW", 0.012, 2000.0),
        IslEdge("S4", "S3", 0.006, 300.0, link_up=False),
        IslEdge("S4", "S5", 0.004, 1500.0),
        IslEdge("S5", "GW", 0.010, 100.0),
    ]


def test_the_least_delay_route_and_the_fewest_hops_route_differ_on_one_snapshot() -> None:
    """By the least delay ``S1`` reaches the station through ``S2``: three short legs of 21 ms
    against two of 32 ms. By the fewest hops it goes over its one direct link to ``S3``. The
    route's capacity is that of its narrowest link."""
    by_delay = solve_isl_route(_snapshot(), "S1", "GW")
    assert by_delay is not None
    assert by_delay.hops == ("S1", "S2", "S3", "GW")
    assert by_delay.src_id == "S1"
    assert by_delay.dst_id == "GW"
    assert by_delay.total_delay_s == pytest.approx(0.021)
    assert by_delay.min_capacity_mbps == 800.0
    fewest = solve_isl_route(_snapshot(), "S1", "GW", objective="min_hops")
    assert fewest is not None
    assert fewest.hops == ("S1", "S3", "GW")
    assert fewest.total_delay_s == pytest.approx(0.032)
    assert fewest.min_capacity_mbps == 1200.0


def test_a_link_that_is_down_or_too_narrow_is_not_taken() -> None:
    """A link that is down is declared but carries nothing. A link is set aside only when its
    capacity is below the floor: at exactly the floor it still carries. The links are directed, and
    a destination nothing reaches has no route."""
    edges = _snapshot()
    around = solve_isl_route(edges, "S4", "GW")
    assert around is not None
    assert around.hops == ("S4", "S5", "GW")
    assert around.min_capacity_mbps == 100.0
    assert solve_isl_route(edges, "S4", "GW", min_capacity_mbps=100.0) == around
    assert solve_isl_route(edges, "S4", "GW", min_capacity_mbps=100.1) is None
    assert solve_isl_route(edges, "S4", "S3") is None
    assert solve_isl_route(edges, "S5", "S1") is None
    assert solve_isl_route(edges, "S1", "nowhere") is None
    assert solve_isl_route(edges, "nowhere", "GW") is None


def test_the_route_from_a_node_to_itself_needs_no_link() -> None:
    """From a node to itself the route is that node alone: no delay and no limit on the capacity,
    whether or not the snapshot declares the node or any link that carries the floor."""
    alone = IslRoute("S1", "S1", ("S1",), 0.0, math.inf)
    for edges in ([], _snapshot()):
        for objective in OBJECTIVES:
            route = solve_isl_route(edges, "S1", "S1", objective=objective, min_capacity_mbps=1e9)
            assert route == alone


_A_TIE = [
    IslEdge("A", "B", 0.25, 100.0),
    IslEdge("B", "D", 0.5, 100.0),
    IslEdge("A", "C", 0.25, 400.0),
    IslEdge("C", "D", 0.5, 100.0),
    IslEdge("A", "D", 0.75, 50.0),
]


def test_a_tie_in_the_objective_goes_to_the_identifiers_along_the_path() -> None:
    """From ``A`` to ``D`` three paths take the same 0.75 s. A tie is broken by the identifiers
    along the path, read from the source: ``("A", "B", "D")`` comes before ``("A", "C", "D")`` and
    before ``("A", "D")``, by the least delay as by the fewest hops once the hops are equal."""
    tied = IslRoute("A", "D", ("A", "B", "D"), 0.75, 100.0)
    assert solve_isl_route(_A_TIE, "A", "D") == tied
    # Without the direct link both remaining paths have two hops and the same delay.
    assert solve_isl_route(_A_TIE[:4], "A", "D", objective="min_hops") == tied


_A_ZERO_DELAY_TRIANGLE = [
    IslEdge("A", "C", 0.0, 100.0),
    IslEdge("A", "B", 0.0, 100.0),
    IslEdge("B", "C", 0.0, 100.0),
]


def test_links_without_delay_tie_and_the_identifiers_along_the_path_decide() -> None:
    """Three links without delay join ``A`` to ``C`` directly and through ``B``. Both paths take
    the same delay — nothing — so the identifiers decide: ``("A", "B", "C")`` comes before
    ``("A", "C")``. The table names ``B`` as the next hop from ``A``, whichever order the three
    links are declared in."""
    route = IslRoute("A", "C", ("A", "B", "C"), 0.0, 100.0)
    for order in itertools.permutations(_A_ZERO_DELAY_TRIANGLE):
        edges = list(order)
        assert solve_isl_route(edges, "A", "C", objective="min_delay") == route
        table = isl_routing_table(edges, ["C"], objective="min_delay")
        assert table == {("A", "C"): "B", ("B", "C"): "C"}


def test_a_cycle_of_links_without_delay_does_not_close_a_node_to_the_path_of_another() -> None:
    """``A`` and ``B`` are joined in both directions without delay, and each sees ``C`` directly.
    The smallest path from ``B`` reads ``("B", "A", "C")`` and the smallest from ``A`` reads
    ``("A", "B", "C")``: each sets out through the other. Neither may be lost because the other
    has already kept a path that runs through it, and no route enters a node twice."""
    edges = [
        IslEdge("A", "B", 0.0, 100.0),
        IslEdge("B", "A", 0.0, 100.0),
        IslEdge("A", "C", 0.0, 100.0),
        IslEdge("B", "C", 0.0, 100.0),
    ]
    for order in itertools.permutations(edges):
        declared = list(order)
        from_a = solve_isl_route(declared, "A", "C", objective="min_delay")
        assert from_a == IslRoute("A", "C", ("A", "B", "C"), 0.0, 100.0)
        from_b = solve_isl_route(declared, "B", "C", objective="min_delay")
        assert from_b == IslRoute("B", "C", ("B", "A", "C"), 0.0, 100.0)
        assert solve_isl_route(declared, "A", "B", objective="min_delay") == IslRoute(
            "A", "B", ("A", "B"), 0.0, 100.0
        )
        table = isl_routing_table(declared, ["C"], objective="min_delay")
        assert table == {("A", "C"): "B", ("B", "C"): "A"}


def test_over_a_snapshot_whose_links_all_have_no_delay_the_smallest_path_is_taken() -> None:
    """Every link between four nodes is without delay, so every simple path ties and the smallest
    is taken. Towards ``D`` that is ``("A", "B", "C", "D")`` from ``A``, ``("B", "A", "C", "D")``
    from ``B`` and ``("C", "A", "B", "D")`` from ``C``: each runs through nodes that the paths of
    the others need. A route asked for alone, the table towards ``D`` and the table towards every
    node all agree with enumerating the simple paths."""
    edges = [
        IslEdge(src_id, dst_id, 0.0, 100.0)
        for src_id in "ABCD"
        for dst_id in "ABCD"
        if src_id != dst_id
    ]
    towards_d = {
        ("A", "D"): ("A", "B", "C", "D"),
        ("B", "D"): ("B", "A", "C", "D"),
        ("C", "D"): ("C", "A", "B", "D"),
    }
    for (source, destination), hops in towards_d.items():
        route = solve_isl_route(edges, source, destination, objective="min_delay")
        assert route == IslRoute(source, destination, hops, 0.0, 100.0)
    table = isl_routing_table(edges, ["D"], objective="min_delay")
    assert table == {pair: hops[1] for pair, hops in towards_d.items()}
    every = isl_routing_table(edges, list("ABCD"), objective="min_delay")
    assert len(every) == 12
    for source, destination in itertools.permutations("ABCD", 2):
        enumerated = _enumerated(edges, source, destination, "min_delay", 0.0)
        assert enumerated is not None
        assert every[(source, destination)] == enumerated.hops[1]


def test_the_fewest_hops_come_first_and_then_the_least_delay() -> None:
    """The rule of the constellation, as ``InterSatelliteRouting`` reads it: the path with the
    fewest hops and, among those of equal count, the one of least delay. The identifiers order a
    tie only after the delay: ``("A", "B", "D")`` reads before ``("A", "C", "D")``, but it is the
    slower of the two."""
    slower_first = [
        IslEdge("A", "B", 0.5, 100.0),
        IslEdge("B", "D", 0.5, 100.0),
        IslEdge("A", "C", 0.25, 100.0),
        IslEdge("C", "D", 0.25, 100.0),
    ]
    for objective in OBJECTIVES:
        route = solve_isl_route(slower_first, "A", "D", objective=objective)
        assert route == IslRoute("A", "D", ("A", "C", "D"), 0.5, 100.0)
    equally_slow = [
        IslEdge(edge.src_id, edge.dst_id, 0.25, edge.capacity_mbps) for edge in slower_first
    ]
    route = solve_isl_route(equally_slow, "A", "D", objective="min_hops")
    assert route == IslRoute("A", "D", ("A", "B", "D"), 0.5, 100.0)


def test_paths_whose_links_sum_to_the_same_exactly_tie_and_the_identifiers_decide() -> None:
    """Two paths of three links join ``A`` to ``D``. The links of the first are 0.1, 0.2 and
    0.3 s and those of the second 0.3, 0.2 and 0.1 s: the same three delays, so the same exact
    sum, whatever a running total of floats makes of their order. The two paths tie and the
    identifiers decide — by the fewest hops, three links being as many as three, as by the least
    delay. Each reports the same delay, 0.6, which is the exact sum rounded to a float."""
    assert 0.1 + 0.2 + 0.3 != 0.3 + 0.2 + 0.1
    assert Fraction(0.1) + Fraction(0.2) + Fraction(0.3) == Fraction(0.3) + Fraction(
        0.2
    ) + Fraction(0.1)
    assert math.fsum((0.1, 0.2, 0.3)) == math.fsum((0.3, 0.2, 0.1)) == 0.6
    edges = [
        IslEdge("A", "B", 0.1, 100.0),
        IslEdge("B", "C", 0.2, 100.0),
        IslEdge("C", "D", 0.3, 100.0),
        IslEdge("A", "E", 0.3, 100.0),
        IslEdge("E", "F", 0.2, 100.0),
        IslEdge("F", "D", 0.1, 100.0),
    ]
    for objective in OBJECTIVES:
        route = solve_isl_route(edges, "A", "D", objective=objective)
        assert route == IslRoute("A", "D", ("A", "B", "C", "D"), 0.6, 100.0)
    assert isl_routing_table(edges, ["D"])[("A", "D")] == "B"
    assert isl_routing_table(edges, ["D"], objective="min_hops")[("A", "D")] == "B"


_A_FLOAT_SUM_TRAP = [
    IslEdge("A", "B", 0.2, 100.0),
    IslEdge("B", "C", 0.1, 100.0),
    IslEdge("C", "D", 0.2, 100.0),
    IslEdge("A", "C", 0.3, 100.0),
]


def test_routes_are_ordered_by_the_exact_sum_of_their_links_and_not_by_a_sum_of_floats() -> None:
    """Two paths join ``A`` to ``D``: through ``B`` and ``C``, over links of 0.2, 0.1 and 0.2 s, and
    through ``C`` alone, over links of 0.3 and 0.2 s. Added as floats, the first two links of the
    longer path come to 0.30000000000000004 — more than the 0.3 of ``A -> C`` — while each whole
    path comes to 0.5. A search that settles a node once and compares floats sets the longer path
    aside at ``C``, and could not then honour a tie between the whole paths. Taken exactly, as the
    fractions the floats hold, the shorter path is less, by 2^-55: it wins outright and no tie
    arises. The same holds with every delay a thousand times smaller. The winner reports 0.5, its
    exact sum rounded to a float."""
    assert sum((0.2, 0.1)) == 0.30000000000000004 > 0.3
    assert sum((0.2, 0.1, 0.2)) == sum((0.3, 0.2)) == 0.5
    shorter = Fraction(0.3) + Fraction(0.2)
    longer = Fraction(0.2) + Fraction(0.1) + Fraction(0.2)
    assert shorter - longer == -Fraction(1, 2**55)
    for scale in (1.0, 0.001):
        edges = [
            IslEdge(edge.src_id, edge.dst_id, edge.delay_s * scale, edge.capacity_mbps)
            for edge in _A_FLOAT_SUM_TRAP
        ]
        total = math.fsum((0.3 * scale, 0.2 * scale))
        for objective in OBJECTIVES:
            route = solve_isl_route(edges, "A", "D", objective=objective)
            assert route == IslRoute("A", "D", ("A", "C", "D"), total, 100.0)
        table = isl_routing_table(edges, list("ABCD"), objective="min_delay")
        assert table[("A", "D")] == "C"
        for src_id, dst_id in itertools.permutations("ABCD", 2):
            enumerated = _enumerated(edges, src_id, dst_id, "min_delay", 0.0)
            assert table.get((src_id, dst_id)) == (
                None if enumerated is None else enumerated.hops[1]
            )


def test_a_route_whose_delay_is_beyond_every_float_reports_an_infinite_delay() -> None:
    """Two links of 1e308 s join ``A`` to ``C`` through ``B``. Their exact sum, 2e308 s, is beyond
    what a float holds: the route is still found, and ordered by that sum, and reports ``inf``. A
    direct link of 1.7e308 s is less than the two together, so it is taken when there is one."""
    beyond = [IslEdge("A", "B", 1e308, 100.0), IslEdge("B", "C", 1e308, 100.0)]
    route = solve_isl_route(beyond, "A", "C", objective="min_delay")
    assert route == IslRoute("A", "C", ("A", "B", "C"), math.inf, 100.0)
    direct = [IslEdge("A", "C", 1.7e308, 100.0), *beyond]
    route = solve_isl_route(direct, "A", "C", objective="min_delay")
    assert route == IslRoute("A", "C", ("A", "C"), 1.7e308, 100.0)


def test_the_table_names_the_next_hop_of_every_reachable_pair_and_no_self_loop() -> None:
    """The table holds an entry for each pair of a node of the snapshot and a destination it
    reaches — the next hop of the route the solver gives for that pair — and no entry for a
    destination towards itself, for an unreachable destination, or for a destination the snapshot
    does not know."""
    edges = _snapshot()
    nodes = ("S1", "S2", "S3", "S4", "S5", "GW")
    for objective in OBJECTIVES:
        table = isl_routing_table(edges, ["GW", "S1", "nowhere"], objective=objective)
        expected: dict[tuple[str, str], str] = {}
        for source in nodes:
            for destination in ("GW", "S1"):
                route = solve_isl_route(edges, source, destination, objective=objective)
                if route is not None and source != destination:
                    expected[(source, destination)] = route.hops[1]
        assert table == expected
        assert not any(source == destination for source, destination in table)
    assert isl_routing_table(edges, ["GW"]) == {
        ("S1", "GW"): "S2",
        ("S2", "GW"): "S3",
        ("S3", "GW"): "GW",
        ("S4", "GW"): "S5",
        ("S5", "GW"): "GW",
    }
    assert isl_routing_table(edges, ["GW"], objective="min_hops")[("S1", "GW")] == "S3"
    assert isl_routing_table(edges, []) == {}


_A_PERMUTED_SNAPSHOT = [
    IslEdge("A", "B", 0.25, 100.0),
    IslEdge("B", "D", 0.5, 100.0),
    IslEdge("A", "C", 0.25, 400.0),
    IslEdge("C", "D", 0.5, 100.0),
    IslEdge("A", "D", 0.75, 50.0),
    IslEdge("B", "D", 0.75, 900.0),
]


def test_neither_a_route_nor_the_table_depends_on_the_order_the_links_were_declared_in() -> None:
    """The same snapshot declared in any order gives the same routes and the same table, entry for
    entry. Two links join ``B`` to ``D``: the slower one is never taken, whichever was declared
    first."""
    pairs = list(itertools.permutations("ABCD", 2))
    routes = {pair: solve_isl_route(_A_PERMUTED_SNAPSHOT, *pair) for pair in pairs}
    tables = {
        objective: isl_routing_table(_A_PERMUTED_SNAPSHOT, ["D", "A", "B"], objective=objective)
        for objective in OBJECTIVES
    }
    assert tables["min_delay"] == {
        ("A", "D"): "B",
        ("B", "D"): "D",
        ("C", "D"): "D",
        ("A", "B"): "B",
    }
    assert tables["min_hops"][("A", "D")] == "D"
    assert ("B", "D") in routes and routes[("B", "D")] == IslRoute("B", "D", ("B", "D"), 0.5, 100.0)
    orders = 0
    for order in itertools.permutations(_A_PERMUTED_SNAPSHOT):
        edges = list(order)
        for (source, destination), route in routes.items():
            assert solve_isl_route(edges, source, destination) == route
        for objective in OBJECTIVES:
            table = isl_routing_table(edges, ["D", "A", "B"], objective=objective)
            assert table == tables[objective]
            assert list(table) == list(tables[objective])
        orders += 1
    assert orders == math.factorial(len(_A_PERMUTED_SNAPSHOT))


def _usable_links(edges: list[IslEdge], floor_mbps: float) -> dict[str, list[IslEdge]]:
    """The edges that stand and carry ``floor_mbps``, by the node they leave, as declared."""
    links: dict[str, list[IslEdge]] = {}
    for edge in edges:
        if edge.link_up and edge.capacity_mbps >= floor_mbps:
            links.setdefault(edge.src_id, []).append(edge)
    return links


def _simple_paths(
    links: dict[str, list[IslEdge]], src_id: str, dst_id: str
) -> Iterator[tuple[str, ...]]:
    """Every path from ``src_id`` to ``dst_id`` over ``links`` that enters no node twice."""
    pending: list[tuple[str, tuple[str, ...]]] = [(src_id, (src_id,))]
    while pending:
        node, path = pending.pop()
        if node == dst_id:
            yield path
            continue
        for edge in links.get(node, ()):
            if edge.dst_id not in path:
                pending.append((edge.dst_id, (*path, edge.dst_id)))


def _enumerated(
    edges: list[IslEdge], src_id: str, dst_id: str, objective: Objective, floor_mbps: float
) -> IslRoute | None:
    """The best route from ``src_id`` to ``dst_id`` by trying every simple path and, on each, every
    parallel link: a second way to the answer that shares nothing with the solver. A path is ranked
    by the exact sum of the delays of its links — each the exact fraction its float holds — and then
    by its identifiers; by the fewest hops the count of links comes first. Among the links of a hop
    that tie, the widest is taken. The route reports the sum rounded to a float."""
    links = _usable_links(edges, floor_mbps)
    best: tuple[tuple[object, ...], IslRoute] | None = None
    for path in _simple_paths(links, src_id, dst_id):
        per_leg = [
            [edge for edge in links[between] if edge.dst_id == after]
            for between, after in itertools.pairwise(path)
        ]
        for legs in itertools.product(*per_leg):
            exact = sum((Fraction(edge.delay_s) for edge in legs), Fraction(0))
            widest = min(edge.capacity_mbps for edge in legs)
            key: tuple[object, ...] = (
                (len(path) - 1, exact, path, -widest)
                if objective == "min_hops"
                else (exact, path, -widest)
            )
            route = IslRoute(src_id, dst_id, path, math.fsum(edge.delay_s for edge in legs), widest)
            if best is None or key < best[0]:
                best = (key, route)
    return None if best is None else best[1]


def test_among_links_of_equal_delay_between_two_nodes_the_widest_is_taken() -> None:
    """Several links may join the same two nodes in the same direction. The one of least delay is
    taken; among those of equal delay, the widest — whichever was declared first. A slower link is
    not taken for being wider, unless the floor of capacity sets the faster ones aside."""
    narrow = IslEdge("A", "B", 0.25, 100.0)
    wide = IslEdge("A", "B", 0.25, 900.0)
    slower = IslEdge("A", "B", 0.5, 5000.0)
    for edges in ([narrow, wide], [wide, narrow]):
        assert solve_isl_route(edges, "A", "B") == IslRoute("A", "B", ("A", "B"), 0.25, 900.0)
    edges = [slower, narrow, wide]
    assert solve_isl_route(edges, "A", "B") == IslRoute("A", "B", ("A", "B"), 0.25, 900.0)
    above = solve_isl_route(edges, "A", "B", min_capacity_mbps=1000.0)
    assert above == IslRoute("A", "B", ("A", "B"), 0.5, 5000.0)


def _random_snapshot(rng: random.Random) -> list[IslEdge]:
    """A snapshot of seven nodes with sparse links, some down, some parallel, some a loop back to
    their own node, with delays chosen in quarters of a second so that every sum is exact."""
    delays = [0.0, 0.25, 0.5, 0.75, 1.0, 1.5, 2.0]
    capacities = [0.0, 50.0, 100.0, 200.0, 400.0, 800.0]
    edges: list[IslEdge] = []
    for src_id in "ABCDEFG":
        for dst_id in "ABCDEFG":
            if rng.random() >= 0.3:
                continue
            for _ in range(1 + int(rng.random() < 0.2)):
                edges.append(
                    IslEdge(
                        src_id,
                        dst_id,
                        rng.choice(delays),
                        rng.choice(capacities),
                        link_up=rng.random() >= 0.15,
                    )
                )
    rng.shuffle(edges)
    return edges


def test_a_route_is_the_best_of_the_simple_paths_when_they_are_all_tried() -> None:
    """On forty snapshots drawn with a seed, for every pair of nodes, both objectives and two
    capacity floors, the solver gives the route that enumerating every simple path gives: the same
    hops, the same delay and the same least capacity. The table names, for each pair, the next hop
    of that route and nothing for a pair without one. No route enters a node twice."""
    rng = random.Random(20261229)
    found = 0
    for _ in range(40):
        edges = _random_snapshot(rng)
        for objective in OBJECTIVES:
            for floor_mbps in (0.0, 100.0):
                table = isl_routing_table(
                    edges, list("ABCDEFG"), objective=objective, min_capacity_mbps=floor_mbps
                )
                for src_id, dst_id in itertools.permutations("ABCDEFG", 2):
                    route = solve_isl_route(
                        edges,
                        src_id,
                        dst_id,
                        objective=objective,
                        min_capacity_mbps=floor_mbps,
                    )
                    assert route == _enumerated(edges, src_id, dst_id, objective, floor_mbps)
                    assert table.get((src_id, dst_id)) == (None if route is None else route.hops[1])
                    if route is not None:
                        assert len(set(route.hops)) == len(route.hops)
                        found += 1
    assert found > 500


_DELAY_ALPHABETS: dict[str, list[float]] = {
    "quarters of a second, mostly no delay": [0.0, 0.0, 0.0, 0.25, 0.5, 1.0],
    "tenths of a second, mostly no delay": [0.0, 0.0, 0.0, 0.1, 0.2, 0.3],
    "tenths of a second": [0.1, 0.2, 0.3],
    "tenths of a millisecond": [0.0001, 0.0002, 0.0003],
}


def _random_small_snapshot(rng: random.Random, delays: list[float]) -> list[IslEdge]:
    """A snapshot of four nodes whose links take their delays from ``delays``. Where most of them
    are nought, many paths tie and cycles of links without delay arise; where they are tenths of a
    second or of a millisecond, no float holds them exactly and a sum of them depends on the order
    in which they are added."""
    edges: list[IslEdge] = []
    for src_id in "ABCD":
        for dst_id in "ABCD":
            if rng.random() < 0.45:
                edges.append(
                    IslEdge(src_id, dst_id, rng.choice(delays), rng.choice([100.0, 200.0, 400.0]))
                )
    rng.shuffle(edges)
    return edges


def test_over_small_snapshots_of_every_alphabet_of_delays_both_match_the_enumeration() -> None:
    """Four hundred snapshots of four nodes for each of four alphabets of delay, drawn with a
    seed. For every ordered pair, by both objectives, a route asked for alone and the next hop the
    whole table names are what enumerating every simple path gives, a path being ranked by the
    exact sum of its links. In hundreds of the snapshots a cycle of links without delay closes."""
    rng = random.Random(20261230)
    pairs = list(itertools.permutations("ABCD", 2))
    with_a_cycle = 0
    for delays in _DELAY_ALPHABETS.values():
        for _ in range(400):
            edges = _random_small_snapshot(rng, delays)
            without_delay = {(edge.src_id, edge.dst_id) for edge in edges if edge.delay_s == 0.0}
            if any((second, first) in without_delay for first, second in without_delay):
                with_a_cycle += 1
            for objective in OBJECTIVES:
                table = isl_routing_table(edges, list("ABCD"), objective=objective)
                assert not any(source == destination for source, destination in table)
                for src_id, dst_id in pairs:
                    route = solve_isl_route(edges, src_id, dst_id, objective=objective)
                    assert route == _enumerated(edges, src_id, dst_id, objective, 0.0)
                    assert table.get((src_id, dst_id)) == (None if route is None else route.hops[1])
    assert with_a_cycle > 150


_BAD_EDGE_LISTS: list[list[Any]] = [
    [IslEdge("A", "B", -0.1, 5.0)],
    [IslEdge("A", "B", float("nan"), 5.0)],
    [IslEdge("A", "B", float("inf"), 5.0)],
    [IslEdge("A", "B", True, 5.0)],
    [IslEdge("A", "B", 0.1, -5.0)],
    [IslEdge("A", "B", 0.1, float("nan"))],
    [IslEdge("A", "B", 0.1, float("inf"))],
    [IslEdge("A", "B", 0.1, False)],
    [IslEdge("A", "B", 0.1, 5.0, link_up=1)],  # type: ignore[arg-type]
    [IslEdge("", "B", 0.1, 5.0)],
    [IslEdge("A", "", 0.1, 5.0)],
    [IslEdge(None, "B", 0.1, 5.0)],  # type: ignore[arg-type]
    [IslEdge("A", "B", 0.1, 5.0), object()],
    [("A", "B", 0.1, 5.0)],
]


@pytest.mark.parametrize("edges", _BAD_EDGE_LISTS)
def test_a_malformed_edge_is_refused_by_the_route_and_by_the_table(edges: list[Any]) -> None:
    """A negative, a non-finite or a boolean delay or capacity, an identifier that is empty or not
    a string, a ``link_up`` that is not a boolean and an element that is not an ``IslEdge`` are
    each refused with a ``ValueError`` — also when the malformed link lies off every route asked
    for."""
    with pytest.raises(ValueError):
        solve_isl_route(edges, "A", "B")
    with pytest.raises(ValueError):
        isl_routing_table(edges, ["B"])
    with pytest.raises(ValueError):
        solve_isl_route([*_snapshot(), *edges], "S1", "GW")


def test_a_malformed_query_is_refused() -> None:
    """An objective other than ``min_hops`` and ``min_delay``, an empty or a non-string identifier
    and a floor of capacity that is negative or not finite are refused with a ``ValueError``."""
    edges = _snapshot()
    for objective in ("min_cost", "", "MIN_DELAY", None):
        with pytest.raises(ValueError):
            solve_isl_route(edges, "S1", "GW", objective=objective)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            isl_routing_table(edges, ["GW"], objective=objective)  # type: ignore[arg-type]
    for src_id, dst_id in (("", "GW"), ("S1", ""), ("S1", None)):
        with pytest.raises(ValueError):
            solve_isl_route(edges, src_id, dst_id)  # type: ignore[arg-type]
    for floor_mbps in (-1.0, float("nan"), float("inf"), True):
        with pytest.raises(ValueError):
            solve_isl_route(edges, "S1", "GW", min_capacity_mbps=floor_mbps)
    with pytest.raises(ValueError):
        isl_routing_table(edges, ["GW", ""])
    with pytest.raises(ValueError):
        isl_routing_table(edges, ["GW", 3])  # type: ignore[list-item]


def test_the_edges_and_the_routes_are_frozen() -> None:
    with pytest.raises(FrozenInstanceError):
        _snapshot()[0].link_up = False  # type: ignore[misc]
    route = solve_isl_route(_snapshot(), "S1", "GW")
    assert route is not None
    with pytest.raises(FrozenInstanceError):
        route.hops = ()  # type: ignore[misc]
