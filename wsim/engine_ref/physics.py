"""Pure PHY mathematics of the reference engine: link budget, propagation, antennas, EESM.

Every function here is a pure function of its arguments (no clock, no RNG, no global state),
so the same inputs always yield the same bits. Powers are in dBm, gains and losses in dB,
distances in metres, frequencies and bandwidths in Hz, times in seconds. Functions annotated
with an ``Any`` return value broadcast over their NumPy arguments.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

SPEED_OF_LIGHT_MPS = 299_792_458.0

NDArrayF = npt.NDArray[np.float64]


# ---------------------------------------------------------------------------
# Link budget
# ---------------------------------------------------------------------------


def db_to_linear(db: float) -> float:
    return float(10.0 ** (db / 10.0))


def linear_to_db(linear: float) -> float:
    """``10·log10`` of a non-negative power; zero power maps to ``-inf``."""
    return float("-inf") if linear <= 0.0 else float(10.0 * math.log10(linear))


def sum_power_dbm(powers_dbm: Iterable[float]) -> float:
    """Superpose powers given in dBm (linear addition); ``-inf`` entries contribute nothing."""
    return linear_to_db(sum_power_linear(powers_dbm))


def sum_power_linear(powers_dbm: Iterable[float]) -> float:
    """Linear sum of powers given in dBm; ``-inf`` entries contribute nothing."""
    return float(sum(db_to_linear(float(power)) for power in powers_dbm if math.isfinite(power)))


def free_space_path_loss_db(distance_m: npt.ArrayLike, frequency_hz: npt.ArrayLike) -> Any:
    """Friis path loss ``20·log10(4π·d·f/c)``; a zero distance gives ``-inf`` (no loss)."""
    distance = np.asarray(distance_m, dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        return 20.0 * np.log10(
            4.0 * np.pi * distance * np.asarray(frequency_hz) / SPEED_OF_LIGHT_MPS
        )


def log_distance_path_loss_db(
    distance_m: npt.ArrayLike,
    frequency_hz: npt.ArrayLike,
    *,
    exponent: float,
    reference_distance_m: float,
    reference_loss_db: float | None,
) -> Any:
    """Log-distance path loss ``PL(d0) + 10·n·log10(d/d0)``, distances clamped to ``d0``.

    ``PL(d0)`` is ``reference_loss_db``, or the free-space loss at ``d0`` for the transmitter
    frequency when it is ``None``.
    """
    distance = np.maximum(np.asarray(distance_m, dtype=np.float64), reference_distance_m)
    reference = (
        free_space_path_loss_db(reference_distance_m, frequency_hz)
        if reference_loss_db is None
        else reference_loss_db
    )
    return reference + 10.0 * exponent * np.log10(distance / reference_distance_m)


def noise_psd_dbm_hz(ambient_psd_dbm_hz: float, noise_figure_db: float) -> float:
    """Thermal noise density at the receiver: ambient density plus the noise figure."""
    return float(ambient_psd_dbm_hz + noise_figure_db)


def noise_power_dbm(psd_dbm_hz: float, bandwidth_hz: float) -> float:
    """Noise power integrated over ``bandwidth_hz``."""
    return float(psd_dbm_hz + 10.0 * math.log10(bandwidth_hz))


def band_of(center_hz: float, bandwidth_hz: float) -> tuple[float, float]:
    """Occupied spectrum ``[low, high)`` of a Radio Interface."""
    half = bandwidth_hz / 2.0
    return center_hz - half, center_hz + half


def band_overlap_hz(
    low_a: npt.ArrayLike, high_a: npt.ArrayLike, low_b: npt.ArrayLike, high_b: npt.ArrayLike
) -> Any:
    """Positive bandwidth shared by two bands (bands that merely touch share nothing)."""
    return np.maximum(0.0, np.minimum(high_a, high_b) - np.maximum(low_a, low_b))


# ---------------------------------------------------------------------------
# Antenna geometry
# ---------------------------------------------------------------------------

_UP = np.array([0.0, 0.0, 1.0])
_FALLBACK_UP = np.array([0.0, 1.0, 0.0])


def unit_vectors(from_m: npt.ArrayLike, to_m: npt.ArrayLike) -> NDArrayF:
    """Unit vectors pointing from each row of ``from_m`` to each row of ``to_m``.

    Coincident positions yield the zero vector, which :func:`local_angles` reports as boresight.
    """
    delta = np.asarray(to_m, dtype=np.float64) - np.asarray(from_m, dtype=np.float64)
    norm = np.linalg.norm(delta, axis=-1, keepdims=True)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(norm > 0.0, delta / norm, 0.0)


def boresight_vector(az_deg: float, el_deg: float) -> NDArrayF:
    """Unit vector pointed at azimuth ``az`` (from +x towards +y) and elevation ``el``."""
    az, el = math.radians(az_deg), math.radians(el_deg)
    return np.array([math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)])


def local_angles(
    directions: npt.ArrayLike, az_deg: float, el_deg: float
) -> tuple[NDArrayF, NDArrayF]:
    """Angles of ``directions`` (unit vectors, ``(..., 3)``) in the frame of an antenna boresight.

    Returns ``(theta_deg, phi_deg)``: ``theta`` is the angle off boresight in ``[0, 180]`` and
    ``phi`` the azimuth about it in ``[0, 360)``, measured from the projection of world +z onto
    the plane perpendicular to the boresight (world +y when the boresight is vertical).
    """
    vectors = np.asarray(directions, dtype=np.float64)
    normal = boresight_vector(az_deg, el_deg)
    reference = _UP if abs(float(normal @ _UP)) < 0.999 else _FALLBACK_UP
    axis_u = reference - float(reference @ normal) * normal
    axis_u /= np.linalg.norm(axis_u)
    axis_v = np.cross(normal, axis_u)
    theta = np.degrees(np.arccos(np.clip(vectors @ normal, -1.0, 1.0)))
    phi = np.degrees(np.arctan2(vectors @ axis_v, vectors @ axis_u)) % 360.0
    return theta, phi


def parabolic_gain_db(
    theta_deg: npt.ArrayLike,
    *,
    max_gain_db: float,
    beamwidth_3db_deg: float,
    front_to_back_db: float,
) -> NDArrayF:
    """Built-in pattern ``A(θ) = −min(12·(θ/θ_3dB)², front_to_back)`` around the peak gain."""
    off_axis = np.asarray(theta_deg, dtype=np.float64)
    attenuation = np.minimum(12.0 * (off_axis / beamwidth_3db_deg) ** 2, front_to_back_db)
    return max_gain_db - attenuation


# ---------------------------------------------------------------------------
# Interference PSD superposition and chunked SINR / EESM
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InterfererInterval:
    """One interferer affecting a reception over ``[start_s, end_s)``.

    ``psd_dbm_hz`` is the interference density the interferer delivers to the receiver's
    antenna port over ``[low_hz, high_hz)`` — the part of its band that overlaps the receiver's;
    ``rx_gain_db`` is the receiver antenna gain towards the interferer.
    """

    start_s: float
    end_s: float
    psd_dbm_hz: float
    rx_gain_db: float
    low_hz: float
    high_hz: float
    is_jammer: bool


@dataclass(frozen=True)
class TimeChunk:
    """A maximal interval of a reception over which the set of interferers is constant."""

    start_s: float
    end_s: float
    interferers: tuple[InterfererInterval, ...]

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s

    def power_linear(self, *, jammers_only: bool = False) -> float:
        """Interference power (linear) this chunk delivers inside the receiver's band."""
        return sum_power_linear(
            item.psd_dbm_hz + item.rx_gain_db + 10.0 * math.log10(item.high_hz - item.low_hz)
            for item in self.interferers
            if not jammers_only or item.is_jammer
        )

    def density_linear_per_hz(self, freq_hz: npt.ArrayLike) -> NDArrayF:
        """Interference density (linear, per Hz) at each frequency in ``freq_hz``."""
        frequencies = np.asarray(freq_hz, dtype=np.float64)
        total = np.zeros_like(frequencies)
        for item in self.interferers:
            inside = (frequencies >= item.low_hz) & (frequencies < item.high_hz)
            total[inside] += db_to_linear(item.psd_dbm_hz + item.rx_gain_db)
        return total


def split_time_chunks(
    start_s: float, end_s: float, interferers: Iterable[InterfererInterval]
) -> list[TimeChunk]:
    """Split ``[start_s, end_s)`` wherever an interferer starts or stops affecting the reception."""
    if end_s <= start_s:
        return []
    items = [item for item in interferers if item.start_s < end_s and item.end_s > start_s]
    breaks = {start_s, end_s}
    for item in items:
        if start_s < item.start_s < end_s:
            breaks.add(item.start_s)
        if start_s < item.end_s < end_s:
            breaks.add(item.end_s)
    points = sorted(breaks)
    return [
        TimeChunk(
            lower,
            upper,
            tuple(item for item in items if item.start_s <= lower and item.end_s >= upper),
        )
        for lower, upper in zip(points, points[1:], strict=False)
    ]


def eesm_sinr_db(sinr_db: npt.ArrayLike, weights: npt.ArrayLike, *, beta: float = 1.0) -> float:
    """Exponential effective SINR ``−β·10·log10(Σ w·10^(−SINR/(10·β)) / Σ w)``.

    Chunks are weighted by their share of the packet's time-frequency resources. A chunk with
    positive weight and ``-inf`` SINR (no wanted power) makes the effective SINR ``-inf``; a
    chunk with infinite SINR contributes nothing to the sum.
    """
    sinrs = np.asarray(sinr_db, dtype=np.float64)
    mass = np.asarray(weights, dtype=np.float64)
    total_mass = float(np.sum(mass))
    if sinrs.size == 0 or total_mass <= 0.0:
        return float("-inf")
    considered = mass > 0.0
    if np.any(considered & np.isneginf(sinrs)):
        return float("-inf")
    finite = considered & np.isfinite(sinrs)
    terms = mass[finite] * np.power(10.0, -sinrs[finite] / (10.0 * beta))
    summed = float(np.sum(terms)) / total_mass
    return float(-10.0 * beta * np.log10(summed)) if summed > 0.0 else float("inf")
