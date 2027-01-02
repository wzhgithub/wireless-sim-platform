"""The channel between a satellite and the ground, and the link budget, as pure functions.

Every function here is a pure function of its arguments. Nothing reads a clock, keeps state or
draws from a generator of its own: the two functions that draw — the shadowing and the placing of
terminals over a beam — take a :class:`~wsim.contracts.protocols.DeterministicRng` of the
platform, so the same seed gives the same distribution twice (ADR-0005). Nothing here judges a
packet; the module is the link tier that the engine's adjudication will read from.

The sources, named beside each function:

* TR 38.811 V15.4.0: clause 6.4.1 (the antenna), clause 6.6.1 (the probability of line of
  sight), clause 6.6.2 (the path loss, the shadowing and the clutter loss), clause 6.6.4 (the
  gases of the atmosphere), clause 6.6.5 (the rain), clauses 6.6.6.1.4 and 6.6.6.2.1 (the
  scintillations);
* TR 38.821 V16.2.0: Tables 6.1.1.1-1 to -6 (the satellite parameters, the terminals and the
  beams of the calibration), Table 6.1.1.1-9 (the thirty calibration cases), Tables 6.1.1.2-1 and
  6.1.1.2-2 (their coupling loss) and clause 6.1.3 (the link budget and Table 6.1.3.3-1);
* ITU-R P.676-10 Annex 2 (the gases, in closed form; the editions of 2016 and 2019 give the same
  equivalent heights with a line-by-line sum), ITU-R P.838-3 Table 5 (the rain) and ITU-R
  P.618 clause 2.2.1.1 (the rain on a slant path) and clause 2.4.1 (the law of frequency of the
  tropospheric scintillation).

Bands. 3GPP tabulates the shadowing and the clutter loss for S band (2 GHz) and Ka band (20 GHz on
the downlink and 30 GHz on the uplink) only. A figure in Ku band (10.7 to 14.5 GHz) is interpolated
between the two in proportion to the logarithm of the frequency and is returned marked
``interpolated``; one in L band (1 to 2 GHz) is extrapolated from S band on the same line and is
returned marked ``extrapolated`` (Q33, ADR-0015). The gases, the rain and the scintillations are
functions of the frequency and need no interpolation.

Frames. The Earth is the sphere of 6,371 km of :mod:`wsim.engine_ref.orbits`. A beam of a
satellite is pointed by its boresight in the satellite's UV plane — ``u`` and ``v`` are the
direction cosines of the boresight about the line towards the centre of the Earth, which is
``(0, 0)`` (TR 38.821 Table 6.1.1.1-4); a direction ``(u, v)`` is the unit vector
``(u, v, −sqrt(1 − u² − v²))``.
"""

from __future__ import annotations

import functools
import math
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

import numpy as np
import numpy.typing as npt

from wsim.contracts.constellation import FrequencyBand
from wsim.contracts.protocols import DeterministicRng
from wsim.engine_ref.orbits import EARTH_RADIUS_M, slant_range_m_at_elevation
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS, NDArrayF

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

#: The three orbits TR 38.821 tabulates satellite parameters for.
CalibrationOrbit = Literal["GEO", "LEO-1200", "LEO-600"]

#: The altitudes of the three orbits, in km (TR 38.821 Table 6.1.1.1-1), by orbit.
CALIBRATION_ORBIT_ALTITUDES_KM: dict[CalibrationOrbit, float] = {
    "GEO": 35786.0,
    "LEO-1200": 1200.0,
    "LEO-600": 600.0,
}


class Environment(StrEnum):
    """The environments of TR 38.811 Table 6.6.1-1. Suburban and rural share one table of
    shadowing (Table 6.6.2-3) but are named apart, as the report names them."""

    DENSE_URBAN = "dense_urban"
    URBAN = "urban"
    SUBURBAN = "suburban"
    RURAL = "rural"


class Provenance(StrEnum):
    """How a figure was had: printed in a table of 3GPP, interpolated between two of its tables, or
    extrapolated from one of them."""

    TABULATED = "tabulated"
    INTERPOLATED = "interpolated"
    EXTRAPOLATED = "extrapolated"


class TerminalKind(StrEnum):
    """The two terminals of TR 38.821 Table 6.1.1.1-3."""

    HANDHELD = "handheld"
    VSAT = "vsat"


class SatelliteParameterSet(StrEnum):
    """The two sets of satellite parameters of TR 38.821, Tables 6.1.1.1-1 and 6.1.1.1-2."""

    SET_1 = "set_1"
    SET_2 = "set_2"


class Polarization(StrEnum):
    HORIZONTAL = "horizontal"
    VERTICAL = "vertical"
    CIRCULAR = "circular"


class Direction(StrEnum):
    DOWNLINK = "downlink"
    UPLINK = "uplink"


# ---------------------------------------------------------------------------
# Bands and the atmosphere of reference
# ---------------------------------------------------------------------------

#: The frequencies the channel tables are printed for: S band at 2 GHz and Ka band at 20 GHz on
#: the downlink and 30 GHz on the uplink (TR 38.821 Table 6.1.3.2-1).
S_BAND_HZ = 2e9
KA_BAND_DOWNLINK_HZ = 20e9
KA_BAND_UPLINK_HZ = 30e9


@dataclass(frozen=True)
class BandFrequencies:
    """The frequencies a link in a band uses, on the downlink and on the uplink, and where they
    come from."""

    band: FrequencyBand
    downlink_hz: float
    uplink_hz: float
    source: str


#: The four bands the presets support (Q33), with the frequencies a link of each uses.
BAND_FREQUENCIES: dict[FrequencyBand, BandFrequencies] = {
    "S": BandFrequencies(
        "S", S_BAND_HZ, S_BAND_HZ, "TR 38.821 Table 6.1.3.2-1: 2 GHz for DL and UL"
    ),
    "Ka": BandFrequencies(
        "Ka",
        KA_BAND_DOWNLINK_HZ,
        KA_BAND_UPLINK_HZ,
        "TR 38.821 Table 6.1.3.2-1: 20 GHz for DL, 30 GHz for UL",
    ),
    # Ku band is 10.7 to 14.5 GHz (Q33); its two representative frequencies are an assumption.
    "Ku": BandFrequencies(
        "Ku", 11e9, 14e9, "assumption: a representative pair within Ku band, 10.7 to 14.5 GHz"
    ),
    # L band is 1 to 2 GHz (Q33); its two representative frequencies are an assumption.
    "L": BandFrequencies(
        "L", 1.5e9, 1.6e9, "assumption: a representative pair within L band, 1 to 2 GHz"
    ),
}

#: The mean annual global reference atmosphere of TR 38.811 clause 6.6.4, at sea level.
REFERENCE_TEMPERATURE_K = 288.15
REFERENCE_PRESSURE_HPA = 1013.25
REFERENCE_WATER_VAPOUR_DENSITY_G_M3 = 7.5

#: Boltzmann's constant in dBW/K/Hz, as TR 38.821 clause 6.1.3.1 gives it: −228.6.
BOLTZMANN_DBW_PER_K_HZ = -228.6
#: The reference temperature of a noise figure: 290 K.
NOISE_REFERENCE_TEMPERATURE_K = 290.0


# ---------------------------------------------------------------------------
# The antenna of a satellite: TR 38.811 clause 6.4.1
# ---------------------------------------------------------------------------

#: The value of ``ka·sin θ`` at which ``4·(J1(x)/x)²`` is one half: the edge of the 3 dB beamwidth.
X_AT_HALF_POWER = 1.616339948310703


def bessel_j1(x: float) -> float:
    """The Bessel function of the first kind and first order, by the rational approximations of
    Numerical Recipes (``bessj1``), which that book gives as accurate to a few parts in 10⁸; the
    tests hold it to one part in 10⁶ against its defining series."""
    ax = abs(x)
    if ax < 8.0:
        y = x * x
        numerator = ax * (
            72362614232.0
            + y
            * (
                -7895059235.0
                + y * (242396853.1 + y * (-2972611.439 + y * (15704.48260 + y * (-30.16036606))))
            )
        )
        denominator = 144725228442.0 + y * (
            2300535178.0 + y * (18583304.74 + y * (99447.43394 + y * (376.9991397 + y)))
        )
        j1 = numerator / denominator
    else:
        z = 8.0 / ax
        y = z * z
        angle = ax - 2.356194491
        amplitude_1 = 1.0 + y * (
            0.00183105 - y * (0.00003516396496 - y * (0.000002457520174 - y * 0.000000240337019))
        )
        amplitude_2 = 0.04687499995 + y * (
            -0.0002002690873
            + y * (0.000008449199096 - y * (0.00000088228987 - y * 0.0000001057874129))
        )
        j1 = math.sqrt(0.636619772 / ax) * (
            math.cos(angle) * amplitude_1 - z * math.sin(angle) * amplitude_2
        )
    return -j1 if x < 0 else j1


def _bessel_j1_array(values: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
    """Vectorized Numerical Recipes rational approximation of ``J1(x)`` (exact formula parity)."""
    ax = np.abs(values)
    small_mask = ax < 8.0
    out = np.empty_like(values, dtype=np.float64)
    if np.any(small_mask):
        xs = values[small_mask]
        axs = ax[small_mask]
        y = xs * xs
        numerator = axs * (
            72362614232.0
            + y
            * (
                -7895059235.0
                + y * (242396853.1 + y * (-2972611.439 + y * (15704.48260 + y * (-30.16036606))))
            )
        )
        denominator = 144725228442.0 + y * (
            2300535178.0 + y * (18583304.74 + y * (99447.43394 + y * (376.9991397 + y)))
        )
        j1_small = numerator / denominator
        out[small_mask] = np.where(xs < 0.0, -j1_small, j1_small)
    large_mask = ~small_mask
    if np.any(large_mask):
        xl = values[large_mask]
        axl = ax[large_mask]
        z = 8.0 / axl
        y = z * z
        angle = axl - 2.356194491
        amplitude_1 = 1.0 + y * (
            0.00183105 - y * (0.00003516396496 - y * (0.000002457520174 - y * 0.000000240337019))
        )
        amplitude_2 = 0.04687499995 + y * (
            -0.0002002690873
            + y * (0.000008449199096 - y * (0.00000088228987 - y * 0.0000001057874129))
        )
        j1_large = np.sqrt(0.636619772 / axl) * (
            np.cos(angle) * amplitude_1 - z * np.sin(angle) * amplitude_2
        )
        out[large_mask] = np.where(xl < 0.0, -j1_large, j1_large)
    return out


def circular_aperture_pattern_db(x: npt.ArrayLike) -> Any:
    """The normalised pattern of a reflector with a circular aperture,
    ``10·log10(4·(J1(x)/x)²)``, as TR 38.811 clause 6.4.1 draws it.

    ``x = k·a·sin θ``, with ``a`` the radius of the aperture and ``k = 2πf/c`` the wave number, so
    ``ka`` is the number of wavelengths on the circumference of the aperture. The pattern is 0 dB on
    the axis, one half where ``x`` is :data:`X_AT_HALF_POWER`, and zero at each null of ``J1``; a
    null is held at −300 dB so that a gain stays finite.
    """
    values = np.asarray(x, dtype=np.float64)
    if values.ndim == 0:
        scalar = float(values)
        if abs(scalar) < 1e-6:
            return np.float64(0.0)
        ratio = bessel_j1(scalar) / scalar
        power = 4.0 * ratio * ratio
        return np.float64(10.0 * math.log10(max(power, 1e-30)))
    small = np.abs(values) < 1e-6
    safe = np.where(small, 1.0, values)
    ratio_arr = _bessel_j1_array(safe) / safe
    power_arr = 4.0 * ratio_arr**2
    power_arr = np.where(small, 1.0, power_arr)
    return 10.0 * np.log10(np.maximum(power_arr, 1e-30))


def aperture_max_gain_db(
    diameter_m: float, frequency_hz: float, *, efficiency: float = 0.6
) -> float:
    """The gain on the axis of a circular aperture of ``diameter_m`` at ``frequency_hz``:
    ``10·log10(η·(π·D/λ)²)``, the aperture efficiency ``η`` being that of TR 38.821 Table
    6.1.1.1-3 as its figures imply it (0.6: a 60 cm antenna gives 43.2 dBi at 30 GHz)."""
    if diameter_m <= 0.0 or frequency_hz <= 0.0:
        raise ValueError("an aperture has a positive diameter and a positive frequency")
    wavelength_m = SPEED_OF_LIGHT_MPS / frequency_hz
    return 10.0 * math.log10(efficiency * (math.pi * diameter_m / wavelength_m) ** 2)


def half_power_beamwidth_deg(diameter_m: float, frequency_hz: float) -> float:
    """The width between the half-power points of the beam of a circular aperture: twice the angle
    at which ``k·a·sin θ`` is :data:`X_AT_HALF_POWER` (TR 38.811 clause 6.4.1)."""
    if diameter_m <= 0.0 or frequency_hz <= 0.0:
        raise ValueError("an aperture has a positive diameter and a positive frequency")
    wavelength_m = SPEED_OF_LIGHT_MPS / frequency_hz
    sine = X_AT_HALF_POWER * wavelength_m / (math.pi * diameter_m)
    if sine >= 1.0:
        raise ValueError(
            f"an aperture of {diameter_m} m is too small at {frequency_hz:.3e} Hz to have a beam"
        )
    return math.degrees(2.0 * math.asin(sine))


def circular_aperture_gain_db(
    off_axis_deg: npt.ArrayLike, *, diameter_m: float, frequency_hz: float, efficiency: float = 0.6
) -> Any:
    """The gain of a circular aperture towards a direction ``off_axis_deg`` from its axis: the gain
    on the axis plus the normalised pattern of TR 38.811 clause 6.4.1."""
    wavelength_m = SPEED_OF_LIGHT_MPS / frequency_hz
    ka = math.pi * diameter_m / wavelength_m
    x = ka * np.sin(np.radians(np.asarray(off_axis_deg, dtype=np.float64)))
    return aperture_max_gain_db(diameter_m, frequency_hz, efficiency=efficiency) + (
        circular_aperture_pattern_db(x)
    )


def beam_gain_db(
    off_axis_deg: npt.ArrayLike, *, max_gain_db: float, half_power_beamwidth_deg: float
) -> Any:
    """The gain of a beam of TR 38.821 towards a direction ``off_axis_deg`` from its boresight.

    TR 38.821 gives each of its beams a greatest gain and a 3 dB beamwidth (Tables 6.1.1.1-1
    and 6.1.1.1-2); the shape between and beyond them is the pattern of TR 38.811 clause
    6.4.1, scaled so that its half-power width is the beamwidth given.
    """
    if half_power_beamwidth_deg <= 0.0 or half_power_beamwidth_deg >= 180.0:
        raise ValueError("a beamwidth is positive and below 180 degrees")
    scale = X_AT_HALF_POWER / math.sin(math.radians(half_power_beamwidth_deg / 2.0))
    x = scale * np.sin(np.radians(np.asarray(off_axis_deg, dtype=np.float64)))
    return max_gain_db + circular_aperture_pattern_db(x)


def beam_footprint_diameter_m(altitude_m: float, half_power_beamwidth_deg: float) -> float:
    """The diameter of the footprint of a beam pointed at the nadir from ``altitude_m``: twice the
    altitude times the tangent of half the beamwidth (TR 38.821 Tables 6.1.1.1-1 and
    6.1.1.1-2, Note 2)."""
    return 2.0 * altitude_m * math.tan(math.radians(half_power_beamwidth_deg / 2.0))


def adjacent_beam_spacing(half_power_beamwidth_deg: float) -> float:
    """The spacing of two neighbouring beams on the UV plane of a hexagonal layout,
    ``sqrt(3)·sin(HPBW/2)``, so that the corner of a beam's cell stands at its half-power contour
    (TR 38.821 Table 6.1.1.1-4)."""
    return math.sqrt(3.0) * math.sin(math.radians(half_power_beamwidth_deg / 2.0))


def beam_boresights(
    altitude_km: float,
    *,
    parameter_set: SatelliteParameterSet,
    band: FrequencyBand,
    beam_count: int = 19,
) -> npt.NDArray[np.float64]:
    """The boresights of the ``beam_count`` beams of one satellite on its UV plane, the central beam
    first, as an array of ``(u, v)`` rows.

    The layout is the hexagonal mapping of TR 38.821 Tables 6.1.1.1-4 and 6.1.1.1-6: the
    beams stand on a lattice of the adjacent beam spacing, the central beam at the nadir for a low
    orbit and at the elevation of the target for the geostationary orbit. A whole number of tiers
    about the centre holds ``1 + 3·t·(t + 1)`` beams — 1, 7, 19, 37 — and no other count is a
    hexagonal layout; the count of beams is a parameter of a preset (Q51), 19 by default.
    """
    if beam_count < 1 or beam_count != hexagonal_beam_count(hexagonal_tiers(beam_count)):
        raise ValueError(
            f"{beam_count} beams do not make whole tiers about a centre: a hexagonal layout holds"
            " 1 + 3·t·(t + 1) beams, t being the count of tiers"
        )
    orbit = _orbit_of(altitude_km)
    hpbw_deg = payload_parameters(parameter_set, orbit, band).hpbw_deg
    spacing = adjacent_beam_spacing(hpbw_deg)
    tiers = hexagonal_tiers(beam_count)
    central = _central_boresight(orbit)
    rows = []
    for q in range(-tiers, tiers + 1):
        for r in range(-tiers, tiers + 1):
            if abs(q + r) <= tiers:
                rows.append(
                    (
                        central[0] + spacing * (q + r / 2.0),
                        central[1] + spacing * math.sqrt(3.0) / 2.0 * r,
                    )
                )
    # The central beam first, then tier by tier: by distance from the central boresight.
    return np.asarray(
        sorted(
            rows,
            key=lambda row: (
                (row[0] - central[0]) ** 2 + (row[1] - central[1]) ** 2,
                row[0] - central[0],
            ),
        ),
        dtype=np.float64,
    )


def hexagonal_tiers(beam_count: int) -> int:
    """The count of tiers about the centre that a hexagonal layout of ``beam_count`` beams has,
    when it has a whole one; 0 for any other count."""
    tiers = round((math.sqrt(12.0 * beam_count - 3.0) - 3.0) / 6.0) if beam_count >= 1 else 0
    return tiers if beam_count == hexagonal_beam_count(tiers) else 0


def hexagonal_beam_count(tiers: int) -> int:
    """The count of beams in a hexagonal layout of ``tiers`` tiers about a central beam."""
    return 1 + 3 * tiers * (tiers + 1)


def _central_boresight(orbit: str) -> tuple[float, float]:
    """The boresight of the central beam on the UV plane (TR 38.821 Table 6.1.1.1-6): the
    nadir for a low orbit, and ``(0.107, 0)`` — the target elevation of 45° — for the
    geostationary orbit."""
    if orbit == "GEO":
        return (0.107, 0.0)
    return (0.0, 0.0)


def _orbit_of(altitude_km: float) -> str:
    """The orbit of TR 38.821 whose altitude is nearest to ``altitude_km``."""
    return min(
        CALIBRATION_ORBIT_ALTITUDES_KM,
        key=lambda name: abs(CALIBRATION_ORBIT_ALTITUDES_KM[name] - altitude_km),
    )


def calibration_orbit_of(altitude_km: float) -> str:
    """The orbit of TR 38.821 whose altitude is nearest to ``altitude_km``: the set of satellite
    parameters an altitude is read from when the report tabulates none for it (N3b)."""
    return _orbit_of(altitude_km)


# ---------------------------------------------------------------------------
# The satellite parameters of TR 38.821 and its terminals
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PayloadParameters:
    """The parameters of one satellite of TR 38.821 Tables 6.1.1.1-1 and 6.1.1.1-2, per beam:
    the aperture of its antenna on each link, its EIRP density on the downlink, its G/T on the
    uplink, and the greatest gain and the 3 dB beamwidth of its beam.

    The EIRP density assumes a back-off of 5 dB at the amplifier (Note 5); every value is per
    beam (Note 3). ``beam_diameter_km_printed`` is the diameter the report prints at the orbit's
    altitude, informative; it is not a number for a set derived for another band.
    """

    parameter_set: SatelliteParameterSet
    orbit: str
    altitude_km: float
    band: FrequencyBand
    downlink_aperture_m: float
    eirp_density_dbw_per_mhz: float
    tx_max_gain_db: float
    hpbw_deg: float
    beam_diameter_km_printed: float
    uplink_aperture_m: float
    g_over_t_db_per_k: float
    rx_max_gain_db: float
    source: str

    def beam_diameter_km(self, altitude_km: float) -> float:
        """The diameter of the footprint of a beam pointed at the nadir from ``altitude_km``; the
        report prints the value at its own altitude, which this reproduces within its rounding."""
        return beam_footprint_diameter_m(altitude_km * 1000.0, self.hpbw_deg) / 1000.0


def payload_parameters(
    parameter_set: SatelliteParameterSet, orbit: str, band: FrequencyBand
) -> PayloadParameters:
    """The parameters of TR 38.821 Tables 6.1.1.1-1 and 6.1.1.1-2 for one set, orbit
    and band.

    The report tabulates S band and Ka band. In L band and Ku band the same antenna — the aperture
    the set gives S band — is used at the band's frequencies: the beamwidth and the gains follow
    from the aperture by TR 38.811 clause 6.4.1, with the efficiency that gives the set's S-band
    gain, and the EIRP density and the G/T are those of S band. Such a set says in its source that
    it is derived, which is an assumption. An orbit the report does not tabulate is a ``KeyError``.
    """
    key = (parameter_set, orbit, band)
    if key in _PAYLOAD_TABLE:
        return _PAYLOAD_TABLE[key]
    if (parameter_set, orbit, "S") not in _PAYLOAD_TABLE:
        raise KeyError(
            f"TR 38.821 tabulates no satellite parameters for {parameter_set.value}, {orbit}"
        )
    return _derive_band_parameters(_PAYLOAD_TABLE[(parameter_set, orbit, "S")], band)


def _derive_band_parameters(tabulated: PayloadParameters, band: FrequencyBand) -> PayloadParameters:
    """The set ``tabulated`` for S band, used in another band by its aperture."""
    frequencies = BAND_FREQUENCIES[band]
    s_band_gain_linear = 10.0 ** (tabulated.tx_max_gain_db / 10.0)
    aperture_gain_linear = (
        math.pi * tabulated.downlink_aperture_m * S_BAND_HZ / SPEED_OF_LIGHT_MPS
    ) ** 2
    efficiency = s_band_gain_linear / aperture_gain_linear
    return PayloadParameters(
        parameter_set=tabulated.parameter_set,
        orbit=tabulated.orbit,
        altitude_km=tabulated.altitude_km,
        band=band,
        downlink_aperture_m=tabulated.downlink_aperture_m,
        eirp_density_dbw_per_mhz=tabulated.eirp_density_dbw_per_mhz,
        tx_max_gain_db=aperture_max_gain_db(
            tabulated.downlink_aperture_m, frequencies.downlink_hz, efficiency=efficiency
        ),
        hpbw_deg=half_power_beamwidth_deg(tabulated.downlink_aperture_m, frequencies.downlink_hz),
        beam_diameter_km_printed=float("nan"),
        uplink_aperture_m=tabulated.uplink_aperture_m,
        g_over_t_db_per_k=tabulated.g_over_t_db_per_k,
        rx_max_gain_db=aperture_max_gain_db(
            tabulated.uplink_aperture_m, frequencies.uplink_hz, efficiency=efficiency
        ),
        source=(
            f"derived from {tabulated.source}: the S-band aperture of"
            f" {tabulated.downlink_aperture_m}"
            f" m used at {frequencies.downlink_hz / 1e9:g} GHz on the downlink and"
            f" {frequencies.uplink_hz / 1e9:g} GHz on the uplink, with the EIRP density and the G/T"
            " of S band (an assumption)"
        ),
    )


def _payload(
    parameter_set: SatelliteParameterSet,
    orbit: CalibrationOrbit,
    band: FrequencyBand,
    downlink_aperture_m: float,
    eirp_density_dbw_per_mhz: float,
    tx_max_gain_db: float,
    hpbw_deg: float,
    beam_diameter_km_printed: float,
    uplink_aperture_m: float,
    g_over_t_db_per_k: float,
    rx_max_gain_db: float,
) -> PayloadParameters:
    table = "6.1.1.1-1" if parameter_set is SatelliteParameterSet.SET_1 else "6.1.1.1-2"
    return PayloadParameters(
        parameter_set=parameter_set,
        orbit=orbit,
        altitude_km=CALIBRATION_ORBIT_ALTITUDES_KM[orbit],
        band=band,
        downlink_aperture_m=downlink_aperture_m,
        eirp_density_dbw_per_mhz=eirp_density_dbw_per_mhz,
        tx_max_gain_db=tx_max_gain_db,
        hpbw_deg=hpbw_deg,
        beam_diameter_km_printed=beam_diameter_km_printed,
        uplink_aperture_m=uplink_aperture_m,
        g_over_t_db_per_k=g_over_t_db_per_k,
        rx_max_gain_db=rx_max_gain_db,
        source=f"TR 38.821 Table {table}",
    )


def _payload_table() -> dict[tuple[SatelliteParameterSet, str, FrequencyBand], PayloadParameters]:
    rows: tuple[
        tuple[
            str,
            CalibrationOrbit,
            FrequencyBand,
            float,
            float,
            float,
            float,
            float,
            float,
            float,
            float,
        ],
        ...,
    ] = (
        # set, orbit, band, DL aperture m, EIRP density dBW/MHz, Tx max gain dBi, HPBW deg,
        # beam diameter km (nadir, informative), UL aperture m, G/T dB/K, Rx max gain dBi
        ("set_1", "GEO", "S", 22.0, 59.0, 51.0, 0.4011, 250.0, 22.0, 19.0, 51.0),
        ("set_1", "GEO", "Ka", 5.0, 40.0, 58.5, 0.1765, 110.0, 3.33, 28.0, 58.5),
        ("set_1", "LEO-1200", "S", 2.0, 40.0, 30.0, 4.4127, 90.0, 2.0, 1.1, 30.0),
        ("set_1", "LEO-1200", "Ka", 0.5, 10.0, 38.5, 1.7647, 40.0, 0.33, 13.0, 38.5),
        ("set_1", "LEO-600", "S", 2.0, 34.0, 30.0, 4.4127, 50.0, 2.0, 1.1, 30.0),
        ("set_1", "LEO-600", "Ka", 0.5, 4.0, 38.5, 1.7647, 20.0, 0.33, 13.0, 38.5),
        ("set_2", "GEO", "S", 12.0, 53.5, 45.5, 0.7353, 450.0, 12.0, 14.0, 45.5),
        ("set_2", "GEO", "Ka", 2.0, 32.0, 50.5, 0.4412, 280.0, 1.33, 20.0, 50.5),
        ("set_2", "LEO-1200", "S", 1.0, 34.0, 24.0, 8.8320, 190.0, 1.0, -4.9, 24.0),
        ("set_2", "LEO-1200", "Ka", 0.2, 2.0, 30.5, 4.4127, 90.0, 0.13, 5.0, 30.5),
        ("set_2", "LEO-600", "S", 1.0, 28.0, 24.0, 8.8320, 90.0, 1.0, -4.9, 24.0),
        ("set_2", "LEO-600", "Ka", 0.2, -4.0, 30.5, 4.4127, 50.0, 0.13, 5.0, 30.5),
    )
    table: dict[tuple[SatelliteParameterSet, str, FrequencyBand], PayloadParameters] = {}
    for row in rows:
        parameter_set, orbit, band = SatelliteParameterSet(row[0]), row[1], row[2]
        table[(parameter_set, orbit, band)] = _payload(parameter_set, orbit, band, *row[3:])
    return table


#: TR 38.821 Tables 6.1.1.1-1 and 6.1.1.1-2, by set, orbit and band.
_PAYLOAD_TABLE = _payload_table()


@dataclass(frozen=True)
class TerminalParameters:
    """A terminal of TR 38.821 Table 6.1.1.1-3. The VSAT has an antenna of 60 cm that
    tracks its serving beam ideally; the handheld has one omni-directional element of 0 dBi."""

    kind: TerminalKind
    antenna_temperature_k: float
    noise_figure_db: float
    tx_power_dbm: float
    aperture_m: float | None = None
    element_gain_db: float = 0.0

    def tx_gain_db(self, frequency_hz: float) -> float:
        """The gain of its antenna on transmit towards the satellite, in dBi."""
        if self.aperture_m is None:
            return self.element_gain_db
        return aperture_max_gain_db(self.aperture_m, frequency_hz)

    def rx_gain_db(self, frequency_hz: float) -> float:
        """The gain of its antenna on receive towards the satellite, in dBi."""
        return self.tx_gain_db(frequency_hz)

    def g_over_t_db_per_k(self, frequency_hz: float) -> float:
        """Its antenna-gain-to-noise-temperature in dB/K at ``frequency_hz``, by TR 38.821 clause
        6.1.3.1, equation 6.1.3.1-3."""
        return g_over_t_db_per_k(
            self.rx_gain_db(frequency_hz), self.noise_figure_db, self.antenna_temperature_k
        )

    source: str = "TR 38.821 Table 6.1.1.1-3"


def g_over_t_db_per_k(
    rx_gain_db: float,
    noise_figure_db: float,
    antenna_temperature_k: float,
    ambient_temperature_k: float = 290.0,
) -> float:
    """The antenna-gain-to-noise-temperature, ``G_R − 10·log10(T_ant + (F − 1)·T_0)``; ``F`` is the
    noise factor and ``T_0`` the ambient temperature (TR 38.821 clause 6.1.3.1, equation
    6.1.3.1-3)."""
    if antenna_temperature_k <= 0.0 or ambient_temperature_k <= 0.0:
        return float("-inf")
    noise_factor = 10.0 ** (noise_figure_db / 10.0)
    temperature_k = antenna_temperature_k + (noise_factor - 1.0) * ambient_temperature_k
    return rx_gain_db - 10.0 * math.log10(temperature_k)


def terminal_parameters(kind: TerminalKind) -> TerminalParameters:
    """The parameters of one of the two terminals of TR 38.821 Table 6.1.1.1-3."""
    if kind is TerminalKind.VSAT:
        return TerminalParameters(
            kind=kind,
            antenna_temperature_k=150.0,
            noise_figure_db=1.2,
            tx_power_dbm=33.0,
            aperture_m=0.6,
        )
    return TerminalParameters(
        kind=kind,
        antenna_temperature_k=290.0,
        noise_figure_db=7.0,
        tx_power_dbm=23.0,
        element_gain_db=0.0,
    )


# ---------------------------------------------------------------------------
# The large-scale channel of TR 38.811: line of sight, shadowing, clutter
# ---------------------------------------------------------------------------

#: The elevations at which TR 38.811 prints its channel tables.
TABLE_ELEVATIONS_DEG: tuple[float, ...] = (10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0)

#: TR 38.811 Table 6.6.1-1: the probability of line of sight, in percent, by environment.
_LOS_PROBABILITY_PERCENT: dict[Environment, tuple[float, ...]] = {
    Environment.DENSE_URBAN: (28.2, 33.1, 39.8, 46.8, 53.7, 61.2, 73.8, 82.0, 98.1),
    Environment.URBAN: (24.6, 38.6, 49.3, 61.3, 72.6, 80.5, 91.9, 96.8, 99.2),
    Environment.SUBURBAN: (78.2, 86.9, 91.9, 92.9, 93.5, 94.0, 94.9, 95.2, 99.8),
    Environment.RURAL: (78.2, 86.9, 91.9, 92.9, 93.5, 94.0, 94.9, 95.2, 99.8),
}

_ShadowingRows = tuple[tuple[float, float, float], ...]


def _shadowing_rows(
    s_band: _ShadowingRows, ka_band: _ShadowingRows
) -> dict[FrequencyBand, _ShadowingRows]:
    return {"S": s_band, "Ka": ka_band}


def _urban_rows(nlos_sigma: tuple[float, ...], clutter_db: float) -> _ShadowingRows:
    return tuple((4.0, clutter_db, sigma) for sigma in nlos_sigma)


#: TR 38.811 Tables 6.6.2-1 to 6.6.2-3, by environment and band: at each elevation of
#: :data:`TABLE_ELEVATIONS_DEG` the deviation of the shadowing in line of sight, the clutter loss
#: out of line of sight, and the deviation of the shadowing out of line of sight, in dB.
_NLOS_SIGMA_URBAN = (34.3, 30.9, 29.0, 27.7, 26.8, 26.2, 25.8, 25.5, 25.5)

_SHADOWING_TABLE: dict[Environment, dict[FrequencyBand, _ShadowingRows]] = {
    # Table 6.6.2-1: the clutter loss falls with the elevation; the shadowing out of line of
    # sight follows the same column as the urban scenario.
    Environment.DENSE_URBAN: _shadowing_rows(
        (
            (3.5, 15.5, 34.3),
            (3.4, 13.9, 30.9),
            (2.9, 12.4, 29.0),
            (3.0, 11.7, 27.7),
            (3.1, 10.6, 26.8),
            (2.7, 10.5, 26.2),
            (2.5, 10.1, 25.8),
            (2.3, 9.2, 25.5),
            (1.2, 9.2, 25.5),
        ),
        (
            (2.9, 17.1, 44.3),
            (2.4, 17.1, 39.9),
            (2.7, 15.6, 37.5),
            (2.4, 14.6, 35.8),
            (2.4, 14.2, 34.6),
            (2.7, 12.6, 33.8),
            (2.6, 12.1, 33.3),
            (2.8, 12.3, 33.0),
            (0.6, 12.3, 32.9),
        ),
    ),
    # Table 6.6.2-2: a deviation of 4 dB and a clutter loss of 6 dB at every elevation.
    Environment.URBAN: _shadowing_rows(
        _urban_rows(_NLOS_SIGMA_URBAN, 6.0),
        tuple(
            (4.0, 6.0, sigma) for sigma in (44.3, 39.9, 37.5, 35.8, 34.6, 33.8, 33.3, 33.0, 32.9)
        ),
    ),
    # Table 6.6.2-3: suburban and rural.
    Environment.SUBURBAN: _shadowing_rows(
        (
            (1.79, 8.93, 19.52),
            (1.14, 9.08, 18.17),
            (1.14, 8.78, 18.42),
            (0.92, 10.25, 18.28),
            (1.42, 10.56, 18.63),
            (1.56, 10.74, 17.68),
            (0.85, 10.17, 16.50),
            (0.72, 11.52, 16.30),
            (0.72, 11.52, 16.30),
        ),
        (
            (1.9, 10.7, 29.5),
            (1.6, 10.0, 24.6),
            (1.9, 11.2, 21.9),
            (2.3, 11.6, 20.0),
            (2.7, 11.8, 18.7),
            (3.1, 10.8, 17.8),
            (3.0, 10.8, 17.2),
            (3.6, 10.8, 16.9),
            (0.4, 10.8, 16.8),
        ),
    ),
    Environment.RURAL: {},  # filled below with the table of the suburban scenario
}
_SHADOWING_TABLE[Environment.RURAL] = _SHADOWING_TABLE[Environment.SUBURBAN]


def _nearest_table_index(elevation_deg: float) -> int:
    """The index of the elevation of TR 38.811 nearest to ``elevation_deg``; a tie goes to the
    higher elevation, which is the smaller loss."""
    if not 0.0 <= elevation_deg <= 90.0:
        raise ValueError("an elevation lies between 0 and 90 degrees")
    return min(
        range(len(TABLE_ELEVATIONS_DEG)),
        key=lambda index: (
            abs(TABLE_ELEVATIONS_DEG[index] - elevation_deg),
            -TABLE_ELEVATIONS_DEG[index],
        ),
    )


@dataclass(frozen=True)
class LargeScaleParameters:
    """The large-scale channel of TR 38.811 between a satellite and a terminal, for one link: the
    probability of line of sight, and — for the state the link is in — the deviation of the
    shadowing and the clutter loss. ``provenance`` says whether the figures were printed for the
    band, interpolated or extrapolated."""

    environment: Environment
    band: FrequencyBand
    frequency_hz: float
    elevation_deg: float
    los: bool
    los_probability: float
    shadow_fading_std_db: float
    clutter_loss_db: float
    provenance: Provenance
    source: str


def large_scale_parameters(
    environment: Environment,
    frequency_hz: float,
    *,
    band: FrequencyBand,
    los: bool,
    elevation_deg: float,
) -> LargeScaleParameters:
    """The large-scale parameters of TR 38.811 for a link in ``band`` at ``frequency_hz`` seen at
    ``elevation_deg``, in line of sight or out of it.

    The probability of line of sight is that of Table 6.6.1-1 at the nearest elevation the report
    tabulates; it does not depend on the band. The shadowing and the clutter loss are those of
    Tables 6.6.2-1 to 6.6.2-3 at the nearest elevation, printed for S band and Ka band; in Ku band
    they are interpolated between the two in proportion to the logarithm of the frequency, and in
    L band extrapolated from S band on the same line, and the result says so. A figure is never
    negative: where the line to L band falls below zero the figure is held at 0 dB, and the source
    says so. In line of sight the clutter loss is 0 dB (clause 6.6.2).
    """
    index = _nearest_table_index(elevation_deg)
    table_elevation = TABLE_ELEVATIONS_DEG[index]
    los_probability = _LOS_PROBABILITY_PERCENT[environment][index] / 100.0
    row_s = _SHADOWING_TABLE[environment]["S"][index]
    row_ka = _SHADOWING_TABLE[environment]["Ka"][index]
    sigma_los, sigma_los_held = _scale_band_figure(row_s[0], row_ka[0], frequency_hz, band)
    sigma_nlos, sigma_nlos_held = _scale_band_figure(row_s[2], row_ka[2], frequency_hz, band)
    clutter, clutter_held = _scale_band_figure(row_s[1], row_ka[1], frequency_hz, band)
    provenance = band_provenance(band)
    if los:
        shadowing, clutter_loss = sigma_los, 0.0
        state = "line of sight"
        held_at_zero = sigma_los_held
    else:
        shadowing, clutter_loss = sigma_nlos, clutter
        state = "out of line of sight"
        held_at_zero = sigma_nlos_held or clutter_held
    tables = "Table 6.6.1-1 and Tables 6.6.2-1 to 6.6.2-3"
    source = (
        f"TR 38.811 {tables} at {table_elevation:g}°, {state}, {band} band at"
        f" {frequency_hz / 1e9:g} GHz ({provenance.value})"
    )
    if held_at_zero:
        source += "; held at 0 dB, the line of the extrapolation falling below zero"
    return LargeScaleParameters(
        environment=environment,
        band=band,
        frequency_hz=frequency_hz,
        elevation_deg=elevation_deg,
        los=los,
        los_probability=los_probability,
        shadow_fading_std_db=shadowing,
        clutter_loss_db=clutter_loss,
        provenance=provenance,
        source=source,
    )


def band_provenance(band: FrequencyBand) -> Provenance:
    """How the channel tables of TR 38.811 stand for ``band``: printed for S and Ka, interpolated
    for Ku, extrapolated for L (Q33, ADR-0015)."""
    if band == "S" or band == "Ka":
        return Provenance.TABULATED
    if band == "Ku":
        return Provenance.INTERPOLATED
    return Provenance.EXTRAPOLATED


def _scale_band_figure(
    figure_s: float, figure_ka: float, frequency_hz: float, band: FrequencyBand
) -> tuple[float, bool]:
    """A figure printed for S band (2 GHz) and Ka band (20 GHz) at another frequency, on a straight
    line in the logarithm of the frequency through the two; and whether it had to be held.

    A loss and a deviation are not negative. In L band the line runs on from S band, away from Ka
    band, and where the Ka-band figure is the larger it falls below zero — below about 1.1 GHz for
    the shadowing in line of sight of the suburban and the rural scenario near the zenith. There
    the figure is held at 0 dB and the second element of the result says so.
    """
    if band == "S":
        return figure_s, False
    if band == "Ka":
        return figure_ka, False
    share = math.log(frequency_hz / S_BAND_HZ) / math.log(KA_BAND_DOWNLINK_HZ / S_BAND_HZ)
    figure = figure_s + share * (figure_ka - figure_s)
    if figure < 0.0:
        return 0.0, True
    return figure, False


def draw_shadow_fading_db(rng: DeterministicRng, std_db: float) -> float:
    """One draw of the shadow fading of TR 38.811 clause 6.6.2 — a zero-mean normal deviation of
    ``std_db`` — from a ``DeterministicRng`` of the platform, which the caller owns."""
    return rng.gauss(0.0, std_db)


def free_space_path_loss_db_38_811(slant_range_m: float, frequency_hz: float) -> float:
    """The free space path loss of TR 38.811 clause 6.6.2, equation 6.6-2:
    ``32.45 + 20·log10(f_c in GHz) + 20·log10(d in m)``."""
    return 32.45 + 20.0 * math.log10(frequency_hz / 1e9) + 20.0 * math.log10(slant_range_m)


def basic_path_loss_db(
    slant_range_m: float,
    frequency_hz: float,
    *,
    clutter_loss_db: float = 0.0,
    shadow_fading_db: float = 0.0,
) -> float:
    """The basic path loss of TR 38.811 clause 6.6.2, equation 6.6-4: the free space loss, the
    clutter loss and one value of the shadow fading."""
    return (
        free_space_path_loss_db_38_811(slant_range_m, frequency_hz)
        + clutter_loss_db
        + shadow_fading_db
    )


# ---------------------------------------------------------------------------
# The gases, the rain and the scintillations: TR 38.811 clauses 6.6.4 to 6.6.6
# ---------------------------------------------------------------------------


def _gas_psi(r_p: float, r_t: float, phi0: float, a: float, b: float, c: float, d: float) -> float:
    return float(phi0 * r_p**a * r_t**b * math.exp(c * (1.0 - r_p) + d * (1.0 - r_t)))


def _specific_gas_attenuation_db_per_km(
    frequency_hz: float, pressure_hpa: float, water_vapour_density_g_m3: float, temperature_k: float
) -> tuple[float, float]:
    """The specific attenuation of dry air and of water vapour, in dB/km, by the closed form of
    ITU-R P.676-10 Annex 2, clause 1, for 1 to 54 GHz."""
    f_ghz = frequency_hz / 1e9
    r_p = pressure_hpa / 1013.0
    r_t = 288.0 / (temperature_k - 0.15)
    xi1 = _gas_psi(r_p, r_t, 1.0, 0.0717, -1.8132, 0.0156, -1.6515)
    xi2 = _gas_psi(r_p, r_t, 1.0, 0.5146, -4.6368, -0.1921, -5.7416)
    xi3 = _gas_psi(r_p, r_t, 1.0, 0.3414, -6.5851, 0.2130, -8.5854)
    gamma_o = (
        f_ghz**2
        * r_p**2
        * 1e-3
        * (
            7.2 * r_t**2.8 / (f_ghz**2 + 0.34 * r_p**2 * r_t**1.6)
            + 0.62 * xi3 / ((54.0 - f_ghz) ** (1.16 * xi1) + 0.83 * xi2)
        )
    )
    eta1 = 0.955 * r_p * r_t**0.68 + 0.006 * water_vapour_density_g_m3
    eta2 = 0.735 * r_p * r_t**0.5 + 0.0353 * r_t**4 * water_vapour_density_g_m3
    gamma_w = 0.0
    for amplitude, eta, exponent, centre_ghz, width, with_g in (
        (3.98, eta1, 2.23, 22.235, 9.42, True),
        (11.96, eta1, 0.7, 183.31, 11.14, False),
        (0.081, eta1, 6.44, 321.226, 6.29, False),
        (3.66, eta1, 1.6, 325.153, 9.22, False),
        (25.37, eta1, 1.09, 380.0, 0.0, False),
        (17.4, eta1, 1.46, 448.0, 0.0, False),
        (844.6, eta1, 0.17, 557.0, 0.0, True),
        (290.0, eta1, 0.41, 752.0, 0.0, True),
        (83328.0, eta2, 0.99, 1780.0, 0.0, True),
    ):
        term = (
            amplitude
            * eta
            * math.exp(exponent * (1.0 - r_t))
            / ((f_ghz - centre_ghz) ** 2 + width * eta**2)
        )
        if with_g:
            term *= 1.0 + ((f_ghz - centre_ghz) / (f_ghz + centre_ghz)) ** 2
        gamma_w += term
    gamma_w *= f_ghz**2 * r_t**2.5 * water_vapour_density_g_m3 * 1e-4
    return gamma_o, gamma_w


def _equivalent_heights_km(frequency_hz: float, pressure_hpa: float) -> tuple[float, float]:
    """The equivalent heights of dry air and of water vapour, in km (ITU-R P.676-10 Annex 2, clause
    2.2, equations 25 and 26)."""
    f_ghz = frequency_hz / 1e9
    r_p = pressure_hpa / 1013.0
    t1 = (
        4.64
        / (1.0 + 0.066 * r_p**-2.3)
        * math.exp(-(((f_ghz - 59.7) / (2.87 + 12.4 * math.exp(-7.9 * r_p))) ** 2))
    )
    t2 = 0.14 * math.exp(2.12 * r_p) / ((f_ghz - 118.75) ** 2 + 0.031 * math.exp(2.2 * r_p))
    t3 = (
        0.0114
        * f_ghz
        / (1.0 + 0.14 * r_p**-2.6)
        * (
            (-0.0247 + 0.0001 * f_ghz + 1.61e-6 * f_ghz**2)
            / (1.0 - 0.0169 * f_ghz + 4.1e-5 * f_ghz**2 + 3.2e-7 * f_ghz**3)
        )
    )
    h_o = 6.1 * (1.0 + t1 + t2 + t3) / (1.0 + 0.17 * r_p**-1.1)
    if f_ghz < 70.0:
        h_o = min(h_o, 10.8 * r_p**0.3)
    s_w = 1.013 / (1.0 + math.exp(-8.6 * (r_p - 0.57)))
    h_w = 1.66 * (
        1.0
        + 1.39 * s_w / ((f_ghz - 22.235) ** 2 + 2.56 * s_w)
        + 3.37 * s_w / ((f_ghz - 183.31) ** 2 + 4.69 * s_w)
        + 1.58 * s_w / ((f_ghz - 325.1) ** 2 + 2.89 * s_w)
    )
    return h_o, h_w


@functools.lru_cache(maxsize=512)
def zenith_gas_attenuation_db(
    frequency_hz: float,
    *,
    pressure_hpa: float = REFERENCE_PRESSURE_HPA,
    water_vapour_density_g_m3: float = REFERENCE_WATER_VAPOUR_DENSITY_G_M3,
    temperature_k: float = REFERENCE_TEMPERATURE_K,
) -> float:
    """The attenuation of the atmospheric gases towards the zenith, in dB: the specific
    attenuation of oxygen and of water vapour, each times its equivalent height (ITU-R P.676-10
    Annex 2, equation 27). The reference atmosphere is that of TR 38.811 clause 6.6.4: 288.15 K,
    1013.25 hPa and 7.5 g/m³ at sea level. Valid from 1 to 54 GHz: the bands L to Ka."""
    f_ghz = frequency_hz / 1e9
    if not 1.0 <= f_ghz <= 54.0:
        raise ValueError(
            f"ITU-R P.676 Annex 2 in closed form holds from 1 to 54 GHz: {f_ghz:g} GHz is outside"
        )
    gamma_o, gamma_w = _specific_gas_attenuation_db_per_km(
        frequency_hz, pressure_hpa, water_vapour_density_g_m3, temperature_k
    )
    h_o, h_w = _equivalent_heights_km(frequency_hz, pressure_hpa)
    return gamma_o * h_o + gamma_w * h_w


def atmospheric_gas_attenuation_db(
    frequency_hz: float,
    elevation_deg: float,
    *,
    pressure_hpa: float = REFERENCE_PRESSURE_HPA,
    water_vapour_density_g_m3: float = REFERENCE_WATER_VAPOUR_DENSITY_G_M3,
    temperature_k: float = REFERENCE_TEMPERATURE_K,
) -> float:
    """The attenuation of the atmospheric gases on a path seen at ``elevation_deg``, in dB: the
    zenith attenuation over the sine of the elevation (TR 38.811 clause 6.6.4, equation 6.6-8).
    Below 10 GHz the report says the attenuation may normally be neglected, but recommends the
    calculation below 10° of elevation for any frequency above 1 GHz."""
    if not 0.0 < elevation_deg <= 90.0:
        raise ValueError("an elevation lies above the horizon and at most at the zenith")
    return zenith_gas_attenuation_db(
        frequency_hz,
        pressure_hpa=pressure_hpa,
        water_vapour_density_g_m3=water_vapour_density_g_m3,
        temperature_k=temperature_k,
    ) / math.sin(math.radians(elevation_deg))


#: ITU-R P.838-3 Table 5, for 1 to 40 GHz: the frequency in GHz and ``k_H, α_H, k_V, α_V``.
_RAIN_COEFFICIENTS: tuple[tuple[float, float, float, float, float], ...] = (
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
)


def rain_coefficients(frequency_hz: float, polarization: Polarization | str) -> tuple[float, float]:
    """``k`` and ``α`` of ITU-R P.838-3 for ``frequency_hz`` and a polarisation, between the rows of
    its Table 5: ``k`` on its own scale and ``α`` linearly, in proportion to the logarithm of the
    frequency, the recommendation giving the logarithm of ``k`` and ``α`` itself as functions of
    the logarithm of the frequency. Circular polarisation takes the mean of the two linear ones
    (equations 4 and 5)."""
    polarization = Polarization(polarization)
    f_ghz = frequency_hz / 1e9
    if not _RAIN_COEFFICIENTS[0][0] <= f_ghz <= _RAIN_COEFFICIENTS[-1][0]:
        raise ValueError(f"ITU-R P.838-3 is tabulated from 1 to 40 GHz: {f_ghz:g} GHz is outside")
    lower = max(row for row in _RAIN_COEFFICIENTS if row[0] <= f_ghz)
    upper = min(row for row in _RAIN_COEFFICIENTS if row[0] >= f_ghz)
    share = (
        0.0
        if upper[0] == lower[0]
        else (math.log(f_ghz / lower[0]) / math.log(upper[0] / lower[0]))
    )

    def k_between(below: float, above: float) -> float:
        # k runs over nearly five decades across the table: it is interpolated geometrically.
        return math.exp(math.log(below) + share * (math.log(above) - math.log(below)))

    k_h = k_between(lower[1], upper[1])
    a_h = lower[2] + share * (upper[2] - lower[2])
    k_v = k_between(lower[3], upper[3])
    a_v = lower[4] + share * (upper[4] - lower[4])
    if polarization is Polarization.HORIZONTAL:
        return k_h, a_h
    if polarization is Polarization.VERTICAL:
        return k_v, a_v
    k = (k_h + k_v) / 2.0
    return k, (k_h * a_h + k_v * a_v) / (k_h + k_v)


def rain_specific_attenuation_db_per_km(
    frequency_hz: float,
    rain_rate_mm_h: float,
    *,
    polarization: Polarization | str = Polarization.CIRCULAR,
) -> float:
    """The specific attenuation of rain, ``γ_R = k·R^α``, with ``R`` the rain rate in mm/h and
    ``k`` and ``α`` from ITU-R P.838-3 (equation 1)."""
    if rain_rate_mm_h < 0.0:
        raise ValueError("a rain rate is not negative")
    k, alpha = rain_coefficients(frequency_hz, Polarization(polarization))
    return float(k * rain_rate_mm_h**alpha)


def rain_height_km(latitude_deg: float) -> float:
    """The height of the rain, in km, by the simplified law of ITU-R P.837: 5 km within 23° of the
    equator, falling to 0 at 45°."""
    latitude = abs(latitude_deg)
    if latitude <= 23.0:
        return 5.0
    return max(0.0, 5.0 - 0.075 * (latitude - 23.0))


def rain_attenuation_db(
    frequency_hz: float,
    elevation_deg: float,
    *,
    rain_rate_mm_h: float,
    latitude_deg: float,
    station_height_m: float = 0.0,
    polarization: Polarization = Polarization.CIRCULAR,
) -> float:
    """The attenuation of rain exceeded 0.01 percent of an average year on a slant path seen at
    ``elevation_deg``, by ITU-R P.618 clause 2.2.1.1, for the rain rate ``rain_rate_mm_h`` exceeded
    0.01 percent of the time at the place.

    TR 38.811 clause 6.6.5 takes clear sky as its baseline, treats rain as negligible below 6 GHz,
    and otherwise draws the attenuation of each terminal from the distribution of its place; this
    function gives that figure for one rate. Valid from 5° of elevation.
    """
    if not 5.0 <= elevation_deg <= 90.0:
        raise ValueError("the method of ITU-R P.618 holds from 5 to 90 degrees of elevation")
    if rain_rate_mm_h <= 0.0:
        return 0.0
    f_ghz = frequency_hz / 1e9
    gamma_r = rain_specific_attenuation_db_per_km(
        frequency_hz, rain_rate_mm_h, polarization=polarization
    )
    rain_height_km_ = rain_height_km(latitude_deg)
    drop_height_km = max(rain_height_km_ - station_height_m / 1000.0, 0.0)
    if drop_height_km <= 0.0:
        return 0.0
    sine = math.sin(math.radians(elevation_deg))
    cosine = math.cos(math.radians(elevation_deg))
    slant_km = drop_height_km / sine
    horizontal_km = abs(slant_km * cosine)
    r_001 = 1.0 / (
        1.0
        + 0.78 * math.sqrt(horizontal_km * gamma_r / f_ghz)
        - 0.38 * (1.0 - math.exp(-2.0 * horizontal_km))
    )
    eta_deg = math.degrees(math.atan2(drop_height_km, horizontal_km * r_001))
    length_km = horizontal_km * r_001 / cosine if eta_deg > elevation_deg else drop_height_km / sine
    xi = 36.0 - abs(latitude_deg) if abs(latitude_deg) < 36.0 else 0.0
    vertical = 1.0 / (
        1.0
        + math.sqrt(sine)
        * (
            31.0
            * (1.0 - math.exp(-elevation_deg / (1.0 + xi)))
            * math.sqrt(length_km * gamma_r)
            / f_ghz**2
            - 0.45
        )
    )
    return gamma_r * length_km * vertical


#: TR 38.811 Table 6.6.6.2.1-1: the tropospheric attenuation exceeded 1 percent of the time at 20
#: GHz in Toulouse, in dB, at each elevation of :data:`TABLE_ELEVATIONS_DEG`.
_TROPOSPHERIC_SCINTILLATION_20_GHZ_DB = (1.08, 0.48, 0.30, 0.22, 0.17, 0.13, 0.12, 0.12, 0.12)

#: The frequency of Table 6.6.6.2.1-1, in Hz.
_TROPOSPHERIC_TABLE_HZ = 20e9

#: The frequency below which TR 38.811 clause 6.6.6 considers no tropospheric scintillation.
_TROPOSPHERIC_MINIMUM_HZ = 6e9

#: The peak-to-peak fluctuation at 4 GHz that TR 38.811 clause 6.6.6.1.4 takes for the S band at
#: 99 percent of the time, read off the P3 curve of its Figure 6.6.6.1.4-1: 1.1 dB.
_IONOSPHERIC_FLUCTUATION_4_GHZ_DB = 1.1

#: The magnetic latitudes within which the model of clause 6.6.6.1.4 holds.
_IONOSPHERIC_EQUATORIAL_BAND_DEG = 20.0

#: The frequency above which TR 38.811 clause 6.6.6.1 considers no ionospheric scintillation.
_IONOSPHERIC_MAXIMUM_HZ = 6e9


def ionospheric_scintillation_db(frequency_hz: float, *, latitude_deg: float) -> float:
    """The loss of the ionospheric scintillation that TR 38.811 clause 6.6.6.1.4 takes as the
    baseline of a system-level simulation below 6 GHz: ``A_IS = P_fluc/√2``, with ``P_fluc`` the
    peak-to-peak fluctuation at 99 percent of the time scaled from 4 GHz by ``(f/4)^−1.5``.

    Within 20° of the magnetic equator it is 1.1 dB at 4 GHz, hence 2.2 dB at 2 GHz; between 20°
    and 60° of latitude, and above 60°, the report sets the loss to 0 dB; above 6 GHz there is
    none.
    """
    if frequency_hz >= _IONOSPHERIC_MAXIMUM_HZ:
        return 0.0
    if abs(latitude_deg) > _IONOSPHERIC_EQUATORIAL_BAND_DEG:
        return 0.0
    scaled = _IONOSPHERIC_FLUCTUATION_4_GHZ_DB * (frequency_hz / 4e9) ** -1.5
    return float(scaled / math.sqrt(2.0))


def tropospheric_scintillation_db(frequency_hz: float, elevation_deg: float) -> float:
    """The loss of the tropospheric scintillation exceeded 1 percent of the time, by TR 38.811
    clause 6.6.6.2.1: the attenuation of Table 6.6.6.2.1-1 at 20 GHz, at the elevation nearest the
    one tabulated. Below 20 GHz it is scaled by the law ``f^(7/12)`` of ITU-R P.618 clause 2.4.1;
    from 20 GHz upwards the table's figure stands, as the link budgets of TR 38.821 Table 6.1.3.3-1
    take it at 30 GHz. Below 6 GHz there is none (clause 6.6.6).
    """
    if frequency_hz < _TROPOSPHERIC_MINIMUM_HZ:
        return 0.0
    index = _nearest_table_index(elevation_deg)
    at_20_ghz = _TROPOSPHERIC_SCINTILLATION_20_GHZ_DB[index]
    if frequency_hz >= _TROPOSPHERIC_TABLE_HZ:
        # The link budgets of TR 38.821 take the table's figure unchanged at 30 GHz.
        return at_20_ghz
    return float(at_20_ghz * (frequency_hz / _TROPOSPHERIC_TABLE_HZ) ** (7.0 / 12.0))


def total_path_loss_db(
    basic_path_loss_db_value: float,
    *,
    atmospheric_loss_db: float = 0.0,
    scintillation_loss_db: float = 0.0,
    building_entry_loss_db: float = 0.0,
) -> float:
    """The total path loss of TR 38.811 clause 6.6.2, equation 6.6-1:
    ``PL = PL_b + PL_A + PL_S + PL_BEL``, the building entry loss being optional."""
    return (
        basic_path_loss_db_value
        + atmospheric_loss_db
        + scintillation_loss_db
        + building_entry_loss_db
    )


# ---------------------------------------------------------------------------
# The link budget: TR 38.821 clause 6.1.3
# ---------------------------------------------------------------------------

#: Boltzmann's constant in W/K/Hz, −228.6 dBW/K/Hz: the value TR 38.821 clause 6.1.3.1 quotes.
BOLTZMANN_W_PER_K_HZ = 1.380649e-23


@dataclass(frozen=True)
class LinkBudget:
    """One link budget in the manner of TR 38.821 clause 6.1.3.1, with the columns of its
    Table 6.1.3.3-1: what the transmitter emits, what the path takes, what the receiver makes of it.

    Powers are in dBm, gains, losses and ratios in dB, frequencies and bandwidths in Hz. The
    atmospheric loss is that of the gases; rain, when a scenario switches it on, is apart.
    """

    frequency_hz: float
    tx_power_dbm: float
    tx_gain_db: float
    cable_loss_db: float
    eirp_dbm: float
    free_space_path_loss_db: float
    atmospheric_loss_db: float
    rain_loss_db: float
    shadowing_margin_db: float
    scintillation_loss_db: float
    polarization_loss_db: float
    additional_loss_db: float
    rx_gain_db: float
    rx_g_over_t_db_per_k: float
    rx_system_temperature_k: float
    bandwidth_hz: float
    received_power_dbm: float
    noise_power_dbm: float
    cnr_db: float
    cir_db: float
    cnir_db: float

    @property
    def path_loss_db(self) -> float:
        """Everything the path takes between the two antenna ports: the free space loss and the
        losses a scenario names."""
        return (
            self.free_space_path_loss_db
            + self.atmospheric_loss_db
            + self.rain_loss_db
            + self.shadowing_margin_db
            + self.scintillation_loss_db
            + self.polarization_loss_db
            + self.additional_loss_db
        )


def cnir_db(cnr_db: float, cir_db: float) -> float:
    """The carrier-to-noise-and-interference ratio from the carrier-to-noise ratio and the
    carrier-to-interference ratio (TR 38.821 clause 6.1.3.1, equation 6.1.3.1-1):
    ``1/CNIR = 1/CNR + 1/CIR``. An infinite CIR leaves the CNR as it is."""
    return -10.0 * math.log10(10.0 ** (-cnr_db / 10.0) + 10.0 ** (-cir_db / 10.0))


def link_budget(
    *,
    tx_power_dbm: float,
    tx_gain_db: float,
    frequency_hz: float,
    slant_range_m: float,
    bandwidth_hz: float,
    rx_gain_db: float | None = None,
    noise_figure_db: float = 0.0,
    antenna_temperature_k: float = NOISE_REFERENCE_TEMPERATURE_K,
    ambient_temperature_k: float = NOISE_REFERENCE_TEMPERATURE_K,
    rx_g_over_t_db_per_k: float | None = None,
    atmospheric_loss_db: float = 0.0,
    rain_loss_db: float = 0.0,
    shadowing_margin_db: float = 0.0,
    scintillation_loss_db: float = 0.0,
    polarization_loss_db: float = 0.0,
    additional_loss_db: float = 0.0,
    cable_loss_db: float = 0.0,
    cir_db: float = float("inf"),
) -> LinkBudget:
    """The budget of a link as a scenario states it, by TR 38.821 clause 6.1.3.1.

    The receiver is named either by its gain, its noise figure and its antenna temperature —
    G/T follows by equation 6.1.3.1-3 — or by its G/T directly, as a satellite's receiver is
    in TR 38.821. A receiver named by its G/T alone is taken to have no gain and the noise
    temperature that its G/T implies, so that its CNR is right and its received power is that at
    a lossless antenna. The received power is ``EIRP − FSPL − losses + G_R`` (equation 6.1.3.1-2 in
    power); the noise is ``k·T·B`` over the system temperature; the CNR is their ratio; the CNIR
    adds a carrier-to-interference ratio when the scenario has one. The free space loss is
    equation 6.6-2 of TR 38.811, as the report directs.
    """
    if bandwidth_hz <= 0.0:
        raise ValueError("a bandwidth is positive")
    if rx_gain_db is None and rx_g_over_t_db_per_k is None:
        raise ValueError("name the receiver by its gain or by its G/T")
    eirp_dbm = tx_power_dbm - cable_loss_db + tx_gain_db
    fspl_db = free_space_path_loss_db_38_811(slant_range_m, frequency_hz)
    losses_db = (
        atmospheric_loss_db
        + rain_loss_db
        + shadowing_margin_db
        + scintillation_loss_db
        + polarization_loss_db
        + additional_loss_db
    )
    if rx_gain_db is None:
        assert rx_g_over_t_db_per_k is not None
        g_over_t = rx_g_over_t_db_per_k
        # The receiver's gain is not named: its noise follows from G/T alone through a unit gain.
        system_temperature_k = 10.0 ** (-g_over_t / 10.0)
        rx_gain_db = 0.0
    elif rx_g_over_t_db_per_k is None:
        g_over_t = g_over_t_db_per_k(
            rx_gain_db, noise_figure_db, antenna_temperature_k, ambient_temperature_k
        )
        noise_factor = 10.0 ** (noise_figure_db / 10.0)
        system_temperature_k = antenna_temperature_k + (noise_factor - 1.0) * ambient_temperature_k
    else:
        g_over_t = rx_g_over_t_db_per_k
        system_temperature_k = 10.0 ** ((rx_gain_db - g_over_t) / 10.0)
    received_dbm = eirp_dbm - fspl_db - losses_db + rx_gain_db
    noise_dbm = (
        10.0 * math.log10(BOLTZMANN_W_PER_K_HZ)
        + 10.0 * math.log10(system_temperature_k)
        + 10.0 * math.log10(bandwidth_hz)
        + 30.0
    )
    cnr = (
        eirp_dbm
        - 30.0
        - fspl_db
        - losses_db
        + g_over_t
        - 10.0 * math.log10(BOLTZMANN_W_PER_K_HZ)
        - 10.0 * math.log10(bandwidth_hz)
    )
    return LinkBudget(
        frequency_hz=frequency_hz,
        tx_power_dbm=tx_power_dbm,
        tx_gain_db=tx_gain_db,
        cable_loss_db=cable_loss_db,
        eirp_dbm=eirp_dbm,
        free_space_path_loss_db=fspl_db,
        atmospheric_loss_db=atmospheric_loss_db,
        rain_loss_db=rain_loss_db,
        shadowing_margin_db=shadowing_margin_db,
        scintillation_loss_db=scintillation_loss_db,
        polarization_loss_db=polarization_loss_db,
        additional_loss_db=additional_loss_db,
        rx_gain_db=rx_gain_db,
        rx_g_over_t_db_per_k=g_over_t,
        rx_system_temperature_k=system_temperature_k,
        bandwidth_hz=bandwidth_hz,
        received_power_dbm=received_dbm,
        noise_power_dbm=noise_dbm,
        cnr_db=cnr,
        cir_db=cir_db,
        cnir_db=cnir_db(cnr, cir_db),
    )


# ---------------------------------------------------------------------------
# The calibration of TR 38.821 clause 6.1.1: the coupling loss over the beams of a satellite
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CalibrationCase:
    """One case of TR 38.821 Table 6.1.1.1-9: an orbit, a set of satellite parameters, the
    elevation its central beam is pointed at, a terminal, a band and an option of frequency and
    polarisation reuse. ``priority`` is the order of study the report gives it: 1, 2 or 3."""

    case_id: str
    orbit: CalibrationOrbit
    parameter_set: SatelliteParameterSet
    central_beam_elevation_deg: float
    terminal: TerminalKind
    band: FrequencyBand
    reuse_option: int
    priority: int

    @property
    def altitude_km(self) -> float:
        """The altitude of the orbit, in km."""
        return CALIBRATION_ORBIT_ALTITUDES_KM[self.orbit]


#: Table 6.1.1.1-9, row by row: the orbit, the set, the elevation of the central beam, the
#: terminal, the band, the option of reuse and the priority.
_CASE_ROWS: tuple[tuple[str, str, float, str, str, int, int], ...] = (
    ("GEO", "set_1", 45.0, "vsat", "Ka", 1, 1),
    ("GEO", "set_1", 45.0, "vsat", "Ka", 2, 1),
    ("GEO", "set_1", 45.0, "vsat", "Ka", 3, 2),
    ("GEO", "set_1", 45.0, "handheld", "S", 1, 2),
    ("GEO", "set_1", 45.0, "handheld", "S", 2, 2),
    ("LEO-600", "set_1", 90.0, "vsat", "Ka", 1, 1),
    ("LEO-600", "set_1", 90.0, "vsat", "Ka", 2, 1),
    ("LEO-600", "set_1", 90.0, "vsat", "Ka", 3, 2),
    ("LEO-600", "set_1", 90.0, "handheld", "S", 1, 1),
    ("LEO-600", "set_1", 90.0, "handheld", "S", 2, 1),
    ("LEO-1200", "set_1", 90.0, "vsat", "Ka", 1, 2),
    ("LEO-1200", "set_1", 90.0, "vsat", "Ka", 2, 2),
    ("LEO-1200", "set_1", 90.0, "vsat", "Ka", 3, 2),
    ("LEO-1200", "set_1", 90.0, "handheld", "S", 1, 1),
    ("LEO-1200", "set_1", 90.0, "handheld", "S", 2, 1),
    ("GEO", "set_2", 45.0, "vsat", "Ka", 1, 3),
    ("GEO", "set_2", 45.0, "vsat", "Ka", 2, 3),
    ("GEO", "set_2", 45.0, "vsat", "Ka", 3, 3),
    ("GEO", "set_2", 45.0, "handheld", "S", 1, 3),
    ("GEO", "set_2", 45.0, "handheld", "S", 2, 3),
    ("LEO-600", "set_2", 90.0, "vsat", "Ka", 1, 3),
    ("LEO-600", "set_2", 90.0, "vsat", "Ka", 2, 3),
    ("LEO-600", "set_2", 90.0, "vsat", "Ka", 3, 3),
    ("LEO-600", "set_2", 90.0, "handheld", "S", 1, 3),
    ("LEO-600", "set_2", 90.0, "handheld", "S", 2, 3),
    ("LEO-1200", "set_2", 90.0, "vsat", "Ka", 1, 3),
    ("LEO-1200", "set_2", 90.0, "vsat", "Ka", 2, 3),
    ("LEO-1200", "set_2", 90.0, "vsat", "Ka", 3, 3),
    ("LEO-1200", "set_2", 90.0, "handheld", "S", 1, 3),
    ("LEO-1200", "set_2", 90.0, "handheld", "S", 2, 3),
)


def calibration_cases() -> tuple[CalibrationCase, ...]:
    """The thirty cases of TR 38.821 Table 6.1.1.1-9, SC1 to SC30, in its order."""
    return tuple(
        CalibrationCase(
            case_id=f"SC{index}",
            orbit=orbit,  # type: ignore[arg-type]
            parameter_set=SatelliteParameterSet(parameter_set),
            central_beam_elevation_deg=central_beam_elevation_deg,
            terminal=TerminalKind(terminal),
            band=band,  # type: ignore[arg-type]
            reuse_option=reuse_option,
            priority=priority,
        )
        for index, (
            orbit,
            parameter_set,
            central_beam_elevation_deg,
            terminal,
            band,
            reuse_option,
            priority,
        ) in enumerate(_CASE_ROWS, start=1)
    )


def ray_from_satellite(u: float, v: float, altitude_m: float) -> tuple[float, float]:
    """Where a ray from a satellite ``altitude_m`` above the ground, sent in the direction
    ``(u, v)`` of its UV plane, meets the Earth: the slant range in metres and the elevation the
    place on the ground sees the satellite at.

    The Earth is the sphere of 6,371 km. A direction whose closest approach to the centre of the
    Earth passes outside the sphere misses it and is refused.

    The slant range is the near root of the ray's meeting with the sphere. The elevation comes
    from the triangle of the satellite, the centre of the Earth and the place, by the law of
    sines: the angle at the place, between the direction to the centre and the direction to the
    satellite, is 90° plus the elevation, and the side opposite it is the distance of the
    satellite from the centre, ``(R + h)``; so ``(R + h)·sin θ = R·cos(elevation)``, with ``θ``
    the angle off the nadir, whose sine is ``sqrt(u² + v²)``. The elevation is 90° at the nadir
    and 0° at the horizon, where the ratio ``(R + h)·sin θ / R`` reaches one. The boresight
    ``(0.107, 0)`` that TR 38.821 Table 6.1.1.1-6 gives the central beam of the geostationary
    orbit for its target of 45° gives 44.9° here, the direction being printed to three digits.
    """
    sine_off_nadir = math.hypot(u, v)
    if sine_off_nadir >= 1.0:
        raise ValueError(f"({u}, {v}) is not a direction: u² + v² is not below 1")
    radius_m = EARTH_RADIUS_M + altitude_m
    cosine_off_nadir = math.sqrt(1.0 - sine_off_nadir**2)
    closest_m = radius_m * sine_off_nadir
    if closest_m >= EARTH_RADIUS_M:
        raise ValueError(f"the direction ({u}, {v}) passes the Earth by: it misses it")
    slant_range = radius_m * cosine_off_nadir - math.sqrt(EARTH_RADIUS_M**2 - closest_m**2)
    cosine_elevation = min(1.0, radius_m * sine_off_nadir / EARTH_RADIUS_M)
    return slant_range, math.degrees(math.acos(cosine_elevation))


def _direction(u: float, v: float) -> NDArrayF:
    """The unit vector of a direction of the UV plane, towards the Earth."""
    return np.asarray([u, v, -math.sqrt(1.0 - u * u - v * v)], dtype=np.float64)


def _uniform_in_hexagon(rng: DeterministicRng, circumradius: float) -> tuple[float, float]:
    """A point drawn uniformly over the hexagon of ``circumradius`` about the origin.

    The hexagon is three rhombi, each made of two neighbouring triangles of its six: one of the
    three is drawn, then a point uniformly over it from its far vertex. The hexagon is that of the
    Voronoi cell of a beam: the neighbouring beams stand at 0°, 60°, 120° … from it, so its corners
    stand at 30°, 90°, 150° …, each as far from the beam as from its two nearest neighbours.
    """
    vertex = 1 + 2 * rng.integers(0, 3)
    first, second = rng.random(), rng.random()
    before = _hexagon_vertex(vertex - 1, circumradius)
    at = _hexagon_vertex(vertex, circumradius)
    after = _hexagon_vertex(vertex + 1, circumradius)
    return (
        at[0] + first * (before[0] - at[0]) + second * (after[0] - at[0]),
        at[1] + first * (before[1] - at[1]) + second * (after[1] - at[1]),
    )


def _hexagon_vertex(index: int, circumradius: float) -> tuple[float, float]:
    """The ``index``-th corner of the Voronoi cell of a beam: 30° from the direction of the
    neighbouring beams, and every 60° after."""
    angle = math.radians(30.0 + 60.0 * index)
    return circumradius * math.cos(angle), circumradius * math.sin(angle)


def draw_terminal_in_cell(
    rng: DeterministicRng, u_beam: float, v_beam: float, *, half_power_beamwidth_deg: float
) -> tuple[float, float]:
    """Where one terminal of the beam whose boresight is ``(u_beam, v_beam)`` stands on the UV
    plane: ``(u, v)``, drawn with ``rng`` uniformly over the cell of the beam.

    The cell is the Voronoi cell of the beam in the hexagonal layout of TR 38.821 Table 6.1.1.1-4:
    the hexagon about the boresight whose edges are the perpendicular bisectors between this beam
    and its six neighbours, so that every point of it is nearer to this beam's centre than to any
    other's. The beams stand at the adjacent beam spacing of Table 6.1.1.1-6,
    ``sqrt(3)·sin(HPBW/2)``, so the corners of the cell stand at ``sin(HPBW/2)`` from the
    boresight, on the half-power contour of the beam by the pattern of TR 38.811 clause 6.4.1.
    Table 6.1.1.1-5 places the terminals of the calibration uniformly over it.
    """
    offset_u, offset_v = _uniform_in_hexagon(
        rng, math.sin(math.radians(half_power_beamwidth_deg / 2.0))
    )
    return u_beam + offset_u, v_beam + offset_v


def coupling_loss_samples(
    case: CalibrationCase,
    rng: DeterministicRng,
    *,
    direction: Direction | str = Direction.DOWNLINK,
    ues_per_beam: int = 10,
    environment: Environment = Environment.RURAL,
    shadowing_std_db: float | None = None,
) -> NDArrayF:
    """The coupling loss of ``ues_per_beam`` terminals in each of the 19 beams of one satellite, in
    dB, drawn with ``rng`` — the loss from one antenna port to the other (TR 38.821 Table
    6.1.1.1-5), as the calibration of its clause 6.1.1 places the terminals.

    The terminals stand uniformly over the cell of each beam — its Voronoi cell on the UV plane,
    a hexagon whose corner is at the half-power contour of the beam — in line of sight under a
    clear sky, with the shadowing of a rural link drawn from the ``rng``, which the caller owns.
    The satellite's gain towards a terminal is the pattern of TR 38.811 clause 6.4.1 at the
    terminal's angle off the boresight of its beam; the terminal's gain is that of its antenna
    (Table 6.1.1.1-3) pointed at the satellite; between the two lie the free space loss
    at the slant range and the attenuation of the gases at the elevation. Rain and scintillation
    are not part of the calibration (Table 6.1.1.1-5: clear sky, line of sight).

    By default each terminal draws its shadowing with the deviation of its own elevation, as Table
    6.6.2-3 of TR 38.811 gives it for a rural link in line of sight. The beams of Set 1 in Ka band
    are the narrowest of the report, and every terminal of their cells stands above 85° of
    elevation, between about 85.4° and 90°, nearest the row at 90°, whose deviation is 0.4 dB; the
    wider beams of Set 2 reach lower. ``shadowing_std_db`` sets one deviation for every terminal
    instead; 0 dB draws none.

    The same ``rng`` seed gives the same array twice; ``rng`` must be a fresh stream for each call
    whose result is to be independent.
    """
    if ues_per_beam < 1:
        raise ValueError("at least one terminal stands in each beam")
    direction = Direction(direction)
    payload = payload_parameters(case.parameter_set, case.orbit, case.band)
    terminal = terminal_parameters(case.terminal)
    frequencies = BAND_FREQUENCIES[case.band]
    if direction is Direction.DOWNLINK:
        frequency_hz = frequencies.downlink_hz
        satellite_max_gain_db = payload.tx_max_gain_db
        terminal_gain_db = terminal.rx_gain_db(frequency_hz)
    else:
        frequency_hz = frequencies.uplink_hz
        satellite_max_gain_db = payload.rx_max_gain_db
        terminal_gain_db = terminal.tx_gain_db(frequency_hz)
    boresights = beam_boresights(case.altitude_km, parameter_set=case.parameter_set, band=case.band)
    samples: list[float] = []
    for u_beam, v_beam in boresights:
        boresight = _direction(float(u_beam), float(v_beam))
        for _ in range(ues_per_beam):
            u, v = draw_terminal_in_cell(
                rng, float(u_beam), float(v_beam), half_power_beamwidth_deg=payload.hpbw_deg
            )
            slant_range, elevation_deg = ray_from_satellite(u, v, case.altitude_km * 1000.0)
            off_axis_deg = math.degrees(
                math.acos(max(-1.0, min(1.0, float(_direction(u, v) @ boresight))))
            )
            satellite_gain_db = float(
                beam_gain_db(
                    off_axis_deg,
                    max_gain_db=satellite_max_gain_db,
                    half_power_beamwidth_deg=payload.hpbw_deg,
                )
            )
            if shadowing_std_db is None:
                deviation_db = large_scale_parameters(
                    environment,
                    frequency_hz,
                    band=case.band,
                    los=True,
                    elevation_deg=elevation_deg,
                ).shadow_fading_std_db
            else:
                deviation_db = shadowing_std_db
            samples.append(
                free_space_path_loss_db_38_811(slant_range, frequency_hz)
                + atmospheric_gas_attenuation_db(frequency_hz, elevation_deg)
                - satellite_gain_db
                - terminal_gain_db
                + rng.gauss(0.0, deviation_db)
            )
    return np.asarray(samples, dtype=np.float64)


@dataclass(frozen=True)
class CouplingLossStatistics:
    """The coupling loss of one calibration case over its terminals, read at 5, 50 and 95 percent
    as TR 38.821 Tables 6.1.1.2-1 and 6.1.1.2-2 read it."""

    case: CalibrationCase
    direction: Direction
    ues_per_beam: int
    samples_db: NDArrayF
    percentile_5_db: float
    percentile_50_db: float
    percentile_95_db: float
    source: str


def coupling_loss_statistics(
    case: CalibrationCase,
    rng: DeterministicRng,
    *,
    direction: Direction | str = Direction.DOWNLINK,
    ues_per_beam: int = 10,
    shadowing_std_db: float | None = None,
) -> CouplingLossStatistics:
    """The coupling loss of a calibration case at its 5, 50 and 95 percentiles, from
    :func:`coupling_loss_samples` with the ``rng`` given."""
    samples = coupling_loss_samples(
        case, rng, direction=direction, ues_per_beam=ues_per_beam, shadowing_std_db=shadowing_std_db
    )
    frequency_hz = (
        BAND_FREQUENCIES[case.band].downlink_hz
        if Direction(direction) is Direction.DOWNLINK
        else BAND_FREQUENCIES[case.band].uplink_hz
    )
    shadowing = (
        "shadowing at each terminal's own elevation"
        if shadowing_std_db is None
        else f"shadowing of {shadowing_std_db:g} dB"
    )

    fifth, median, ninety_fifth = (
        float(value) for value in np.percentile(samples, (5.0, 50.0, 95.0))
    )
    table = "6.1.1.2-1" if Direction(direction) is Direction.DOWNLINK else "6.1.1.2-2"
    return CouplingLossStatistics(
        case=case,
        direction=Direction(direction),
        ues_per_beam=ues_per_beam,
        samples_db=samples,
        percentile_5_db=fifth,
        percentile_50_db=median,
        percentile_95_db=ninety_fifth,
        source=(
            f"TR 38.821 clause 6.1.1, set beside Table {table}: terminals in line of sight under a"
            f" clear sky, {case.band} band at {frequency_hz / 1e9:g} GHz, {shadowing}"
        ),
    )


def link_budget_target_elevation_deg(case: CalibrationCase) -> float:
    """The elevation the link budget of TR 38.821 Table 6.1.3.2-1 aims a case at."""
    if case.orbit == "GEO":
        return 12.5 if case.parameter_set is SatelliteParameterSet.SET_1 else 20.0
    return 30.0


def calibration_link_budget(
    case: CalibrationCase,
    *,
    direction: Direction | str,
    channel_bandwidth_hz: float,
    elevation_deg: float | None = None,
) -> LinkBudget:
    """The link budget of one calibration case as TR 38.821 Table 6.1.3.2-1 sets it up, for a
    channel of ``channel_bandwidth_hz`` — the system bandwidth over the reuse factor on the
    downlink, and on the uplink 360 kHz for a handheld and the bandwidth of a beam over 10 for a
    VSAT. ``elevation_deg`` defaults to the target elevation of the orbit (30° for a low orbit,
    12.5° for the geostationary orbit with Set 1 and 20° with Set 2).

    Clear sky: the gases are counted, the rain is not. The shadowing margin is 0 dB for a VSAT and
    3 dB for any other terminal. The scintillation loss is 2.2 dB in S band (the ionosphere, clause
    6.6.6.1.4 of TR 38.811) and the tropospheric figure of Table 6.6.6.2.1-1 in Ka band.
    """
    direction = Direction(direction)
    if elevation_deg is None:
        elevation_deg = link_budget_target_elevation_deg(case)
    payload = payload_parameters(case.parameter_set, case.orbit, case.band)
    terminal = terminal_parameters(case.terminal)
    frequencies = BAND_FREQUENCIES[case.band]
    frequency_hz = (
        frequencies.downlink_hz if direction is Direction.DOWNLINK else frequencies.uplink_hz
    )
    slant_range = slant_range_m_at_elevation(case.altitude_km * 1000.0, elevation_deg)
    if case.band == "S":
        scintillation_db = ionospheric_scintillation_db(frequency_hz, latitude_deg=0.0)
    else:
        scintillation_db = tropospheric_scintillation_db(frequency_hz, elevation_deg)
    shadowing_db = 0.0 if case.terminal is TerminalKind.VSAT else 3.0
    common: dict[str, float] = {
        "frequency_hz": frequency_hz,
        "slant_range_m": slant_range,
        "bandwidth_hz": channel_bandwidth_hz,
        "atmospheric_loss_db": atmospheric_gas_attenuation_db(frequency_hz, elevation_deg),
        "shadowing_margin_db": shadowing_db,
        "scintillation_loss_db": scintillation_db,
    }
    if direction is Direction.DOWNLINK:
        # The satellite emits its EIRP density over the channel (Table 6.1.1.1-1, Note 4).
        eirp_dbm = (
            payload.eirp_density_dbw_per_mhz + 10.0 * math.log10(channel_bandwidth_hz / 1e6) + 30.0
        )
        return link_budget(
            tx_power_dbm=eirp_dbm,
            tx_gain_db=0.0,
            rx_gain_db=terminal.rx_gain_db(frequency_hz),
            noise_figure_db=terminal.noise_figure_db,
            antenna_temperature_k=terminal.antenna_temperature_k,
            **common,
        )
    return link_budget(
        tx_power_dbm=terminal.tx_power_dbm,
        tx_gain_db=terminal.tx_gain_db(frequency_hz),
        rx_gain_db=payload.rx_max_gain_db,
        rx_g_over_t_db_per_k=payload.g_over_t_db_per_k,
        **common,
    )


# ---------------------------------------------------------------------------
# What a link of a preset uses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NtnLinkParameters:
    """The numbers a `Service Link` of a constellation uses in one band, so that a result can say
    what it used; a preset assembles it in ``presets_examples.constellations``, and every figure
    names its source.

    ``channel_provenance`` is that of the tables of TR 38.811 — tabulated for S and Ka, interpolated
    for Ku, extrapolated for L. ``payload`` is the set of TR 38.821 the preset takes its antenna
    from, and ``payload_source`` says whether the report tabulates it for the preset's altitude or
    the preset assumes it.
    """

    constellation_ref: str
    band: FrequencyBand
    downlink_hz: float
    uplink_hz: float
    band_source: str
    altitudes_km: tuple[float, ...]
    payload: PayloadParameters
    payload_source: str
    terminal: TerminalParameters
    beam_count: int
    channel_provenance: Provenance
    sources: tuple[str, ...]
