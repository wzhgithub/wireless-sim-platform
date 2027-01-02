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

from wsim.contracts import canonical_json_bytes
from wsim.store.rng import derive_stream_seed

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
# Doppler shift and fast fading
# ---------------------------------------------------------------------------

#: Paths summed by the scattering component of the fast fading.
FADING_PATHS = 16
#: Arrival angles of the sixteen paths of the scattering component, spread evenly around the node
#: and symmetric about the direction of motion: the Doppler frequency of path ``m`` is
#: ``f_d · cos(angles[m])`, over the classical Jakes spectrum. No path arrives exactly broadside,
#: so every path turns and none stands still.
FADING_ARRIVAL_ANGLES = 2.0 * math.pi * (np.arange(FADING_PATHS) + 0.5) / FADING_PATHS
#: Below this Rician K-factor, in dB, the line-of-sight component counts for nothing.
RAYLEIGH_K_FACTOR_DB = -30.0
#: Smallest power gain the fading reports: 120 dB below unity keeps every loss finite.
MIN_FADING_GAIN = 1e-12


def doppler_shift_hz(relative_speed_mps: npt.ArrayLike, frequency_hz: npt.ArrayLike) -> Any:
    """Maximum Doppler shift ``f_d = v · f_c / c`` of a link whose ends close at ``v``."""
    return (
        np.asarray(relative_speed_mps, dtype=np.float64)
        * np.asarray(frequency_hz, dtype=np.float64)
        / SPEED_OF_LIGHT_MPS
    )


def fading_phasors(
    seed: int, src_id: str, dst_id: str, *, paths: int = 16
) -> npt.NDArray[np.complex128]:
    """The unit phasors of the ``paths`` scattering paths of one directed link.

    They are a pure function of ``(seed, src_id, dst_id)``: each phase is twice pi times a
    uniform draw the platform's stream rule derives, so the same run gives the same fading on
    every host and two links never share a table. Nothing is drawn from a generator.
    """
    link = canonical_json_bytes([src_id, dst_id]).decode("utf-8")
    stream = f"fading/{link}"
    return np.asarray(
        [
            np.exp(1j * 2.0 * math.pi * (derive_stream_seed(seed, f"{stream}/{index}") / 2.0**64))
            for index in range(paths)
        ],
        dtype=np.complex128,
    )


def rician_fading_db(
    phasors: npt.ArrayLike,
    doppler_hz: npt.ArrayLike,
    k_factor_db: float,
    sim_time_s: npt.ArrayLike,
) -> Any:
    """Loss in dB of Rician fast fading at one instant; negative when the paths add constructively.

    ``phasors`` is ``(..., paths)`` for each link and ``doppler_hz`` and ``sim_time_s`` broadcast
    against its leading shape. Every path turns at its own Doppler frequency; the scattering
    component is their sum scaled to unit mean power, and the line-of-sight component carries the
    share the K-factor gives it. At or below :data:`RAYLEIGH_K_FACTOR_DB` there is none. The
    result has unit mean power, so the large-scale path loss stands on its own.
    """
    phases = np.asarray(phasors, dtype=np.complex128)
    turning = np.exp(
        2j
        * math.pi
        * np.asarray(doppler_hz, dtype=np.float64)[..., None]
        * np.cos(FADING_ARRIVAL_ANGLES)
        * np.asarray(sim_time_s, dtype=np.float64)[..., None]
    )
    # The paths, of unit power each, share the unit power of the component between them.
    scattered = np.sum(phases * turning, axis=-1) / math.sqrt(phases.shape[-1])
    k_factor = 0.0 if k_factor_db <= RAYLEIGH_K_FACTOR_DB else 10.0 ** (k_factor_db / 10.0)
    line_of_sight = math.sqrt(k_factor / (k_factor + 1.0))
    gain = np.abs(line_of_sight + scattered / math.sqrt(k_factor + 1.0)) ** 2
    return -10.0 * np.log10(np.maximum(gain, MIN_FADING_GAIN))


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


def split_time_chunks(
    start_s: float, end_s: float, interferers: Iterable[InterfererInterval]
) -> list[TimeChunk]:
    """Split ``[start_s, end_s)`` wherever an interferer starts or stops affecting the reception.

    Uses an ``O(K log K)`` sweep line over clamped interval endpoints while preserving the input
    order of interferers inside each chunk.
    """
    if end_s <= start_s:
        return []
    items = [item for item in interferers if item.start_s < end_s and item.end_s > start_s]
    if not items:
        return [TimeChunk(start_s, end_s, ())]
    if len(items) == 1:
        item = items[0]
        s = max(item.start_s, start_s)
        e = min(item.end_s, end_s)
        chunks: list[TimeChunk] = []
        if s > start_s:
            chunks.append(TimeChunk(start_s, s, ()))
        chunks.append(TimeChunk(s, e, (item,)))
        if e < end_s:
            chunks.append(TimeChunk(e, end_s, ()))
        return chunks
    events: list[tuple[float, int, int]] = []
    for idx, item in enumerate(items):
        s = max(item.start_s, start_s)
        e = min(item.end_s, end_s)
        events.append((s, 1, idx))
        events.append((e, 0, idx))
    events.sort(key=lambda entry: (entry[0], entry[1]))
    active: dict[int, InterfererInterval] = {}
    out: list[TimeChunk] = []
    cursor = start_s
    pos = 0
    total_events = len(events)
    while pos < total_events:
        t = events[pos][0]
        if t > cursor:
            active_tuple = tuple(active[i] for i in sorted(active)) if active else ()
            out.append(TimeChunk(cursor, t, active_tuple))
            cursor = t
        while pos < total_events and events[pos][0] == t:
            _, kind, idx = events[pos]
            if kind == 1:
                active[idx] = items[idx]
            else:
                active.pop(idx, None)
            pos += 1
    if cursor < end_s:
        active_tuple = tuple(active[i] for i in sorted(active)) if active else ()
        out.append(TimeChunk(cursor, end_s, active_tuple))
    return out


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


# ---------------------------------------------------------------------------
# 3GPP TS 38.214 Table 5.1.3.1-1 NR MCS table & MCS-dependent EESM beta
# ---------------------------------------------------------------------------

#: 29-entry 3GPP NR MCS table (64QAM): ``(modulation_order, target_code_rate_x1024,
#: spectral_efficiency_bps_hz, eesm_beta, sinr_threshold_db)``.
NR_MCS_TABLE: tuple[tuple[int, float, float, float, float], ...] = (
    (2, 120.0, 0.2344, 1.49, -6.5),
    (2, 157.0, 0.3066, 1.53, -5.0),
    (2, 193.0, 0.3770, 1.57, -3.8),
    (2, 251.0, 0.4902, 1.61, -2.5),
    (2, 308.0, 0.6016, 1.69, -1.4),
    (2, 379.0, 0.7402, 1.75, -0.3),
    (2, 449.0, 0.8770, 1.85, 0.8),
    (2, 526.0, 1.0273, 1.98, 1.9),
    (2, 602.0, 1.1758, 2.16, 3.0),
    (2, 679.0, 1.3262, 2.38, 4.1),
    (4, 340.0, 1.3281, 3.70, 4.5),
    (4, 378.0, 1.4766, 4.15, 5.5),
    (4, 434.0, 1.6953, 4.85, 6.6),
    (4, 490.0, 1.9141, 5.55, 7.6),
    (4, 553.0, 2.1602, 6.35, 8.7),
    (4, 616.0, 2.4063, 7.35, 9.8),
    (4, 658.0, 2.5703, 8.20, 10.6),
    (6, 438.0, 2.5664, 11.2, 11.2),
    (6, 466.0, 2.7305, 12.1, 12.0),
    (6, 517.0, 3.0293, 13.6, 13.0),
    (6, 567.0, 3.3223, 15.2, 14.0),
    (6, 616.0, 3.6094, 16.9, 15.0),
    (6, 666.0, 3.9023, 18.8, 16.1),
    (6, 719.0, 4.2129, 20.8, 17.3),
    (6, 772.0, 4.5234, 22.8, 18.6),
    (6, 822.0, 4.8164, 24.8, 20.0),
    (6, 873.0, 5.1152, 26.8, 21.5),
    (6, 910.0, 5.3320, 28.5, 22.9),
    (6, 948.0, 5.5547, 30.2, 24.4),
)


def nr_mcs_entry(mcs: int) -> tuple[int, float, float, float, float]:
    """Clamp ``mcs`` to ``[0, 28]`` and return its 3GPP TS 38.214 Table 5.1.3.1-1 row."""
    idx = min(max(int(mcs), 0), len(NR_MCS_TABLE) - 1)
    return NR_MCS_TABLE[idx]


def nr_eesm_beta(mcs: int) -> float:
    """MCS-dependent EESM scaling parameter ``beta`` for 3GPP NR QPSK/16QAM/64QAM."""
    return nr_mcs_entry(mcs)[3]


def nr_mcs_rate_bps(mcs: int, bandwidth_hz: float, *, overhead: float = 0.14) -> float:
    """Effective payload bitrate in bits/s from NR spectral efficiency over ``bandwidth_hz``."""
    spectral_eff = nr_mcs_entry(mcs)[2]
    return max(float(bandwidth_hz) * (1.0 - overhead) * spectral_eff, 1e3)


def nr_default_per(mcs: int, sinr_db: float, *, transition_db: float = 2.5) -> float:
    """Steeper 3GPP NR LDPC waterfall PER curve centered on the MCS SINR threshold."""
    required = nr_mcs_entry(mcs)[4]
    lower = required - transition_db * 0.5
    if sinr_db <= lower:
        return 1.0
    position = (sinr_db - lower) / transition_db
    if position >= 1.0:
        return 0.0
    return float(0.5 * (1.0 + math.cos(math.pi * position)))
