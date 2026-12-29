"""The rain on a slant path and the pre-compensation of the ``Carrier Doppler Shift``, as pure
functions (M4-T02).

:func:`rain_attenuation_db` reads the rain between a station on the ground and a satellite from a
frequency, a rain rate and an elevation, and gives the three figures a link budget needs: the
specific attenuation, the effective path through the rain and the attenuation over it. The sources
are named beside the code:

* ITU-R P.838-3, equation (1) — the power law ``γ_R = k·R^α`` — read with the coefficients of
  its Table 5 from 1 to 100 GHz, and equations (4) and (5), which blend the horizontal and the
  vertical coefficients by the elevation and the tilt of the polarisation;
* ITU-R P.618 §2.2.1.1 — the slant path below the rain height and its horizontal projection
  (steps 2 and 3), shortened by the recommendation's reduction factor ``r = 1 / (1 + L_G / L_0)``.

The figure is for the rain rate and the rain height the caller names, as a scenario gives them.
It is the concise reading the brief asks for, inspired by P.618: the reduction factor is the one of
the recommendation's earlier editions, read with the length of 35 km it gives from 30° of latitude
towards the poles. :func:`wsim.engine_ref.ntn_channel.rain_attenuation_db` carries the current
whole method — which also needs the latitude of the place — for 1 to 40 GHz.

:func:`doppler_precompensate` moves a transmitter's carrier against the ``Carrier Doppler Shift``
it expects on its link, so that the receiver finds the nominal frequency, and says what a wrong
estimate of the radial velocity leaves there.

Nothing here reads a clock, draws a number or keeps state between two calls: a reading is a
function of its arguments alone.
"""

from __future__ import annotations

import bisect
import math
import numbers
from dataclasses import dataclass

from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS

__all__ = [
    "DopplerPrecompResult",
    "REDUCTION_LENGTH_KM",
    "RainAttenuationResult",
    "doppler_precompensate",
    "rain_attenuation_db",
]

# ---------------------------------------------------------------------------
# The coefficients of ITU-R P.838-3
# ---------------------------------------------------------------------------

#: ITU-R P.838-3 Table 5, from 1 to 100 GHz: the frequency in GHz and ``k_H, α_H, k_V, α_V``.
_P838_TABLE: tuple[tuple[float, float, float, float, float], ...] = (
    (1.0, 0.0000259, 0.9691, 0.0000308, 0.8592),
    (1.5, 0.0000443, 1.0185, 0.0000574, 0.8957),
    (2.0, 0.0000847, 1.0664, 0.0000998, 0.9490),
    (2.5, 0.0001321, 1.1209, 0.0001464, 1.0085),
    (3.0, 0.0001390, 1.2322, 0.0001942, 1.0688),
    (3.5, 0.0001155, 1.4189, 0.0002346, 1.1387),
    (4.0, 0.0001071, 1.6009, 0.0002461, 1.2476),
    (4.5, 0.0001340, 1.6948, 0.0002347, 1.3987),
    (5.0, 0.0002162, 1.6969, 0.0002428, 1.5317),
    (5.5, 0.0003909, 1.6499, 0.0003115, 1.5882),
    (6.0, 0.0007056, 1.5900, 0.0004878, 1.5728),
    (7.0, 0.001915, 1.4810, 0.001425, 1.4745),
    (8.0, 0.004115, 1.3905, 0.003450, 1.3797),
    (9.0, 0.007535, 1.3155, 0.006691, 1.2895),
    (10.0, 0.01217, 1.2571, 0.01129, 1.2156),
    (11.0, 0.01772, 1.2140, 0.01731, 1.1617),
    (12.0, 0.02386, 1.1825, 0.02455, 1.1216),
    (13.0, 0.03041, 1.1586, 0.03266, 1.0901),
    (14.0, 0.03738, 1.1396, 0.04126, 1.0646),
    (15.0, 0.04481, 1.1233, 0.05008, 1.0440),
    (16.0, 0.05282, 1.1086, 0.05899, 1.0273),
    (17.0, 0.06146, 1.0949, 0.06797, 1.0137),
    (18.0, 0.07078, 1.0818, 0.07708, 1.0025),
    (19.0, 0.08084, 1.0691, 0.08642, 0.9930),
    (20.0, 0.09164, 1.0568, 0.09611, 0.9847),
    (21.0, 0.1032, 1.0447, 0.1063, 0.9771),
    (22.0, 0.1155, 1.0329, 0.1170, 0.9700),
    (23.0, 0.1286, 1.0214, 0.1284, 0.9630),
    (24.0, 0.1425, 1.0101, 0.1404, 0.9561),
    (25.0, 0.1571, 0.9991, 0.1533, 0.9491),
    (26.0, 0.1724, 0.9884, 0.1669, 0.9421),
    (27.0, 0.1884, 0.9780, 0.1813, 0.9349),
    (28.0, 0.2051, 0.9679, 0.1964, 0.9277),
    (29.0, 0.2224, 0.9580, 0.2124, 0.9203),
    (30.0, 0.2403, 0.9485, 0.2291, 0.9129),
    (31.0, 0.2588, 0.9392, 0.2465, 0.9055),
    (32.0, 0.2778, 0.9302, 0.2646, 0.8981),
    (33.0, 0.2972, 0.9214, 0.2833, 0.8907),
    (34.0, 0.3171, 0.9129, 0.3026, 0.8834),
    (35.0, 0.3374, 0.9047, 0.3224, 0.8761),
    (36.0, 0.3580, 0.8967, 0.3427, 0.8690),
    (37.0, 0.3789, 0.8890, 0.3633, 0.8621),
    (38.0, 0.4001, 0.8816, 0.3844, 0.8552),
    (39.0, 0.4215, 0.8743, 0.4058, 0.8486),
    (40.0, 0.4431, 0.8673, 0.4274, 0.8421),
    (41.0, 0.4647, 0.8605, 0.4492, 0.8357),
    (42.0, 0.4865, 0.8539, 0.4712, 0.8296),
    (43.0, 0.5084, 0.8476, 0.4932, 0.8236),
    (44.0, 0.5302, 0.8414, 0.5153, 0.8179),
    (45.0, 0.5521, 0.8355, 0.5375, 0.8123),
    (46.0, 0.5738, 0.8297, 0.5596, 0.8069),
    (47.0, 0.5956, 0.8241, 0.5817, 0.8017),
    (48.0, 0.6172, 0.8187, 0.6037, 0.7967),
    (49.0, 0.6386, 0.8134, 0.6255, 0.7918),
    (50.0, 0.6600, 0.8084, 0.6472, 0.7871),
    (51.0, 0.6811, 0.8034, 0.6687, 0.7826),
    (52.0, 0.7020, 0.7987, 0.6901, 0.7783),
    (53.0, 0.7228, 0.7941, 0.7112, 0.7741),
    (54.0, 0.7433, 0.7896, 0.7321, 0.7700),
    (55.0, 0.7635, 0.7853, 0.7527, 0.7661),
    (56.0, 0.7835, 0.7811, 0.7730, 0.7623),
    (57.0, 0.8032, 0.7771, 0.7931, 0.7587),
    (58.0, 0.8226, 0.7731, 0.8129, 0.7552),
    (59.0, 0.8418, 0.7693, 0.8324, 0.7518),
    (60.0, 0.8606, 0.7656, 0.8515, 0.7486),
    (61.0, 0.8791, 0.7621, 0.8704, 0.7454),
    (62.0, 0.8974, 0.7586, 0.8889, 0.7424),
    (63.0, 0.9153, 0.7552, 0.9071, 0.7395),
    (64.0, 0.9328, 0.7520, 0.9250, 0.7366),
    (65.0, 0.9501, 0.7488, 0.9425, 0.7339),
    (66.0, 0.9670, 0.7458, 0.9598, 0.7313),
    (67.0, 0.9836, 0.7428, 0.9767, 0.7287),
    (68.0, 0.9999, 0.7400, 0.9932, 0.7262),
    (69.0, 1.0159, 0.7372, 1.0094, 0.7238),
    (70.0, 1.0315, 0.7345, 1.0253, 0.7215),
    (71.0, 1.0468, 0.7318, 1.0409, 0.7193),
    (72.0, 1.0618, 0.7293, 1.0561, 0.7171),
    (73.0, 1.0764, 0.7268, 1.0711, 0.7150),
    (74.0, 1.0908, 0.7244, 1.0857, 0.7130),
    (75.0, 1.1048, 0.7221, 1.1000, 0.7110),
    (76.0, 1.1185, 0.7199, 1.1139, 0.7091),
    (77.0, 1.1320, 0.7177, 1.1276, 0.7073),
    (78.0, 1.1451, 0.7156, 1.1410, 0.7055),
    (79.0, 1.1579, 0.7135, 1.1541, 0.7038),
    (80.0, 1.1704, 0.7115, 1.1668, 0.7021),
    (81.0, 1.1827, 0.7096, 1.1793, 0.7004),
    (82.0, 1.1946, 0.7077, 1.1915, 0.6988),
    (83.0, 1.2063, 0.7058, 1.2034, 0.6973),
    (84.0, 1.2177, 0.7040, 1.2151, 0.6958),
    (85.0, 1.2289, 0.7023, 1.2265, 0.6943),
    (86.0, 1.2398, 0.7006, 1.2376, 0.6929),
    (87.0, 1.2504, 0.6990, 1.2484, 0.6915),
    (88.0, 1.2607, 0.6974, 1.2590, 0.6902),
    (89.0, 1.2708, 0.6959, 1.2694, 0.6889),
    (90.0, 1.2807, 0.6944, 1.2795, 0.6876),
    (91.0, 1.2903, 0.6929, 1.2893, 0.6864),
    (92.0, 1.2997, 0.6915, 1.2989, 0.6852),
    (93.0, 1.3089, 0.6901, 1.3083, 0.6840),
    (94.0, 1.3179, 0.6888, 1.3175, 0.6828),
    (95.0, 1.3266, 0.6875, 1.3265, 0.6817),
    (96.0, 1.3351, 0.6862, 1.3352, 0.6806),
    (97.0, 1.3434, 0.6850, 1.3437, 0.6796),
    (98.0, 1.3515, 0.6838, 1.3520, 0.6785),
    (99.0, 1.3594, 0.6826, 1.3601, 0.6775),
    (100.0, 1.3671, 0.6815, 1.3680, 0.6765),
)

#: The frequencies of :data:`_P838_TABLE`, in order.
_TABLE_FREQUENCIES: tuple[float, ...] = tuple(row[0] for row in _P838_TABLE)


def _coefficients(freq_ghz: float) -> tuple[float, float, float, float]:
    """``k_H, α_H, k_V, α_V`` of ITU-R P.838-3 Table 5 at ``freq_ghz``: the row of the table where
    there is one. Between two rows, ``k`` on its own scale and ``α`` linearly, in proportion to the
    logarithm of the frequency — the recommendation gives the logarithm of ``k``, and ``α`` itself,
    as functions of it. Below the first row and above the last the end rows stand."""
    table_frequency = min(max(freq_ghz, 1.0), 100.0)
    place = bisect.bisect_left(_TABLE_FREQUENCIES, table_frequency)
    upper = _P838_TABLE[min(place, len(_P838_TABLE) - 1)]
    if upper[0] == table_frequency:
        return upper[1], upper[2], upper[3], upper[4]
    lower = _P838_TABLE[place - 1]
    share = math.log(table_frequency / lower[0]) / math.log(upper[0] / lower[0])

    def between(below: float, above: float) -> float:
        # k runs over five decades across the table: it is interpolated geometrically.
        return math.exp(math.log(below) + share * (math.log(above) - math.log(below)))

    return (
        between(lower[1], upper[1]),
        lower[2] + share * (upper[2] - lower[2]),
        between(lower[3], upper[3]),
        lower[4] + share * (upper[4] - lower[4]),
    )


# ---------------------------------------------------------------------------
# The slant path through the rain: ITU-R P.618
# ---------------------------------------------------------------------------

#: The length ``L_0`` of the reduction factor of ITU-R P.618, in km: the recommendation's figure
#: for a station at 30° of latitude or further towards either pole.
REDUCTION_LENGTH_KM = 35.0


def _real(name: str, value: float) -> float:
    """``value`` as a plain float. A boolean, a number that is not finite and anything that is not
    a real number are refused."""
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueError(f"{name} is a real number, not {value!r}")
    if not math.isfinite(value):
        raise ValueError(f"{name} is finite, not {value!r}")
    return float(value)


@dataclass(frozen=True)
class RainAttenuationResult:
    """The rain on one slant path: how hard the rain attenuates over a kilometre, what length of
    path through it the attenuation counts, and what the two come to. ``attenuation_db`` is the
    specific attenuation over the effective path."""

    specific_attenuation_db_per_km: float
    effective_path_km: float
    attenuation_db: float


def rain_attenuation_db(
    freq_ghz: float,
    rain_rate_mm_h: float,
    elevation_deg: float,
    *,
    rain_height_km: float = 3.0,
    station_height_km: float = 0.0,
    polarization_tilt_deg: float = 45.0,
) -> RainAttenuationResult:
    """The attenuation of rain on the slant path a station sees a satellite at, for one rain rate.

    The specific attenuation is ``γ_R = k·R^α`` with ``k`` and ``α`` of ITU-R P.838-3 for the
    frequency, the elevation and the tilt of the polarisation (equations 1, 4 and 5). A tilt of 0°
    is horizontal, 90° vertical and 45° — the default — circular. Below 1 GHz, where the
    recommendation reads nothing, the first row of its table is held; the attenuation is negligible
    there (TR 38.811 clause 6.6.5).

    The path through the rain is ``(rain_height_km − station_height_km) / sin(elevation)`` and its
    horizontal projection that times the cosine (ITU-R P.618 §2.2.1.1, steps 2 and 3). The
    effective path is the slant path shortened by the reduction factor of the recommendation,
    ``r = 1 / (1 + L_G / L_0)``, with ``L_G`` that horizontal projection and ``L_0 = 35 km``; the
    attenuation is the specific attenuation over it. The factor never exceeds one, at the zenith
    the whole depth of rain is crossed, and towards the horizon the effective path stays below
    ``L_0``.

    With no rain, or with the station at or above the rain height, the reading is nought in all
    three figures.

    A value that is not a finite real number — a boolean included — is refused with a
    ``ValueError``, as is a frequency outside 0.1 to 100 GHz, a rain rate outside 0 to 500 mm/h, an
    elevation outside the range above 0° and up to 90°, and a negative height.
    """
    freq_ghz = _real("freq_ghz", freq_ghz)
    rain_rate_mm_h = _real("rain_rate_mm_h", rain_rate_mm_h)
    elevation_deg = _real("elevation_deg", elevation_deg)
    rain_height_km = _real("rain_height_km", rain_height_km)
    station_height_km = _real("station_height_km", station_height_km)
    polarization_tilt_deg = _real("polarization_tilt_deg", polarization_tilt_deg)
    if not 0.1 <= freq_ghz <= 100.0:
        raise ValueError(f"freq_ghz lies from 0.1 to 100 GHz, not at {freq_ghz!r}")
    if not 0.0 <= rain_rate_mm_h <= 500.0:
        raise ValueError(f"rain_rate_mm_h lies from 0 to 500 mm/h, not at {rain_rate_mm_h!r}")
    if not 0.0 < elevation_deg <= 90.0:
        raise ValueError(f"elevation_deg lies above 0 and up to 90 degrees, not {elevation_deg!r}")
    if rain_height_km < 0.0 or station_height_km < 0.0:
        raise ValueError("the heights of the rain and of the station are not negative")
    if rain_rate_mm_h == 0.0 or station_height_km >= rain_height_km:
        return RainAttenuationResult(0.0, 0.0, 0.0)
    k_h, alpha_h, k_v, alpha_v = _coefficients(freq_ghz)
    sine = math.sin(math.radians(elevation_deg))
    # The square of the cosine, taken from the sine so that at the zenith it is exactly nought.
    across = max(0.0, 1.0 - sine * sine)
    share = across * math.cos(math.radians(2.0 * polarization_tilt_deg))
    k = (k_h + k_v + (k_h - k_v) * share) / 2.0
    alpha = (k_h * alpha_h + k_v * alpha_v + (k_h * alpha_h - k_v * alpha_v) * share) / (2.0 * k)
    specific = k * rain_rate_mm_h**alpha
    slant_km = (rain_height_km - station_height_km) / sine
    horizontal_km = slant_km * math.sqrt(across)
    reduction = 1.0 / (1.0 + horizontal_km / REDUCTION_LENGTH_KM)
    effective_km = slant_km * reduction
    return RainAttenuationResult(specific, effective_km, specific * effective_km)


# ---------------------------------------------------------------------------
# The pre-compensation of the Carrier Doppler Shift
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DopplerPrecompResult:
    """The pre-compensation of the ``Carrier Doppler Shift`` on one link. The transmitter is sent
    on ``compensated_tx_freq_hz``, the nominal carrier moved against the shift expected on the
    link, so that the receiver finds ``nominal_freq_hz`` when the radial velocity is known
    exactly; ``residual_error_hz`` is what a wrong estimate leaves the receiver off the nominal
    carrier, signed as the shift is."""

    nominal_freq_hz: float
    predicted_shift_hz: float
    compensated_tx_freq_hz: float
    residual_error_hz: float


def doppler_precompensate(
    carrier_freq_hz: float,
    radial_velocity_mps: float,
    *,
    velocity_estimate_error_mps: float = 0.0,
) -> DopplerPrecompResult:
    """Move a transmitter's carrier against the ``Carrier Doppler Shift`` of its link.

    The shift is ``f_d = (−v_rel / c)·f_c``, with ``radial_velocity_mps`` the rate at which the
    range changes. The shift is positive while the range closes, as
    :func:`wsim.engine_ref.orbits.carrier_doppler_shift_hz` reads it too. The transmitter is moved
    against the shift it expects, ``f_tx = f_c − f_d``, so the receiver — to which the link adds
    the shift once more — finds ``f_c``.

    ``velocity_estimate_error_mps`` is the amount by which the link's true radial velocity exceeds
    the estimate: the true shift differs from the predicted one by ``(e / c)·f_c``, and the
    receiver finds ``f_c`` short by as much, which is the residual. It is nought when the estimate
    is exact.

    A carrier at or below nought, a boolean, and anything that is not a finite real number are
    refused with a ``ValueError``.
    """
    carrier_freq_hz = _real("carrier_freq_hz", carrier_freq_hz)
    radial_velocity_mps = _real("radial_velocity_mps", radial_velocity_mps)
    velocity_estimate_error_mps = _real("velocity_estimate_error_mps", velocity_estimate_error_mps)
    if carrier_freq_hz <= 0.0:
        raise ValueError(f"a carrier frequency is positive, not {carrier_freq_hz!r}")
    shift_hz = (-radial_velocity_mps / SPEED_OF_LIGHT_MPS) * carrier_freq_hz
    residual_hz = (-velocity_estimate_error_mps / SPEED_OF_LIGHT_MPS) * carrier_freq_hz
    return DopplerPrecompResult(
        nominal_freq_hz=carrier_freq_hz,
        predicted_shift_hz=shift_hz,
        compensated_tx_freq_hz=carrier_freq_hz - shift_hz,
        residual_error_hz=residual_hz,
    )
