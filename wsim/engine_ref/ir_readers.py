"""Readers for the four canonical ``Materialized IR`` formats.

Each reader turns one validated IR table (read through :func:`wsim.materializer.read_ir_parquet`)
into the in-memory form the engine consumes:

* :class:`AntennaGainGrid` — bilinear ``(theta, phi) -> gain`` lookup of ``ANTENNA_GAIN_GRID``;
* :class:`ChannelTraceStore` — time-indexed samples of ``CHANNEL_TRACE_TENSOR`` per directed link;
* :class:`PerLookupTable` — ``(MCS, SINR) -> PER`` grid of ``PER_LOOKUP_TABLE``;
* :class:`DiscreteEventSchedule` — the time-ordered events of ``DISCRETE_EVENT_STREAM``.

The readers are pure data structures: they never read the clock, draw random numbers or decide
policy. Lookup failures are reported through :class:`TraceGap` and :class:`TraceOutOfRange` so the
Unified Per-Packet Adjudication Chain can apply the scenario's ``GapPolicy`` and
``OutOfRangePolicy``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa
import pyarrow.parquet as pq

from wsim.contracts import MaterializedIrKind, ResampleRule
from wsim.engine_ref.orbits import SatelliteState
from wsim.materializer.ir_formats import read_ir_parquet

NDArrayF = npt.NDArray[np.float64]

#: Channel-trace sample sources that carry a measurement of their own.
AVAILABLE_SAMPLE_SOURCES = frozenset({"measured", "model", "hold_last"})

LinkKey = tuple[str, str, str, str]


class TraceGap(Exception):
    """A channel-trace lookup found no measurement for the requested time."""

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.details: dict[str, Any] = details


class TraceOutOfRange(Exception):
    """The requested time lies outside the time range a channel trace covers."""

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.details: dict[str, Any] = details


def _floats(table: pa.Table, name: str) -> NDArrayF:
    """A float64 column as NumPy, with nulls as ``nan``."""
    return np.asarray(table.column(name).to_numpy(zero_copy_only=False), dtype=np.float64)


# ---------------------------------------------------------------------------
# ANTENNA_GAIN_GRID
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AntennaGainGrid:
    """Absolute antenna gain over a complete ``(theta_deg, phi_deg)`` grid."""

    theta_deg: NDArrayF
    phi_deg: NDArrayF
    gain_db: NDArrayF  # shape (len(theta_deg), len(phi_deg))

    @classmethod
    def from_table(cls, table: pa.Table) -> AntennaGainGrid:
        theta = np.unique(_floats(table, "theta_deg"))
        phi = np.unique(_floats(table, "phi_deg"))
        theta_index = {value: index for index, value in enumerate(theta)}
        phi_index = {value: index for index, value in enumerate(phi)}
        gains = np.full((theta.size, phi.size), np.nan)
        for theta_value, phi_value, gain in zip(
            _floats(table, "theta_deg"),
            _floats(table, "phi_deg"),
            _floats(table, "gain_db"),
            strict=True,
        ):
            gains[theta_index[theta_value], phi_index[phi_value]] = gain
        if np.isnan(gains).any():
            raise ValueError("antenna gain grid is not a complete (theta, phi) grid")
        return cls(theta, phi, gains)

    def gain(self, theta_deg: npt.ArrayLike, phi_deg: npt.ArrayLike) -> NDArrayF:
        """Bilinear gain; ``theta`` clamps to the grid, ``phi`` wraps around the boresight."""
        theta = np.clip(
            np.asarray(theta_deg, dtype=np.float64), self.theta_deg[0], self.theta_deg[-1]
        )
        phi = np.asarray(phi_deg, dtype=np.float64) % 360.0
        last_theta = self.theta_deg.size - 1
        lower_t = np.clip(
            np.searchsorted(self.theta_deg, theta, side="right") - 1, 0, max(last_theta - 1, 0)
        )
        upper_t = np.minimum(lower_t + 1, last_theta)
        span_t = self.theta_deg[upper_t] - self.theta_deg[lower_t]
        frac_t = np.divide(
            theta - self.theta_deg[lower_t], span_t, out=np.zeros_like(theta), where=span_t > 0.0
        )
        # A phi below the first column lies above the last one, one turn later.
        wrapped = np.where(phi < self.phi_deg[0], phi + 360.0, phi)
        last_phi = self.phi_deg.size - 1
        lower_p = np.searchsorted(self.phi_deg, wrapped, side="right") - 1
        lower_p = np.clip(lower_p, 0, max(last_phi - 1, 0))
        upper_p = (lower_p + 1) % self.phi_deg.size
        upper_phi = self.phi_deg[upper_p] + np.where(upper_p == 0, 360.0, 0.0)
        span_p = upper_phi - self.phi_deg[lower_p]
        frac_p = np.divide(
            wrapped - self.phi_deg[lower_p], span_p, out=np.zeros_like(phi), where=span_p > 0.0
        )
        lower_gain = (1.0 - frac_t) * self.gain_db[lower_t, lower_p]
        lower_gain += frac_t * self.gain_db[upper_t, lower_p]
        upper_gain = (1.0 - frac_t) * self.gain_db[lower_t, upper_p]
        upper_gain += frac_t * self.gain_db[upper_t, upper_p]
        blended = (1.0 - frac_p) * lower_gain + frac_p * upper_gain
        return np.asarray(blended, dtype=np.float64)


# ---------------------------------------------------------------------------
# PER_LOOKUP_TABLE
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PerLookupTable:
    """Packet error rate over a complete ``(MCS, SNR)`` grid."""

    mcs: NDArrayF
    snr_db: NDArrayF
    per: NDArrayF  # shape (len(mcs), len(snr_db))
    _mcs_rows: dict[int, NDArrayF] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        rows: dict[int, NDArrayF] = {}
        for index, value in enumerate(self.mcs.tolist()):
            rounded = int(round(value))
            if abs(value - rounded) <= 1e-8:
                rows[rounded] = np.asarray(self.per[index], dtype=np.float64)
        object.__setattr__(self, "_mcs_rows", rows)

    @classmethod
    def from_table(cls, table: pa.Table) -> PerLookupTable:
        mcs = np.unique(_floats(table, "mcs"))
        snr = np.unique(_floats(table, "snr_db"))
        per = np.full((mcs.size, snr.size), np.nan)
        mcs_index = {value: index for index, value in enumerate(mcs)}
        snr_index = {value: index for index, value in enumerate(snr)}
        for mcs_value, snr_value, rate in zip(
            _floats(table, "mcs"), _floats(table, "snr_db"), _floats(table, "per"), strict=True
        ):
            per[mcs_index[mcs_value], snr_index[snr_value]] = rate
        if np.isnan(per).any():
            raise ValueError("PER lookup table is not a complete (MCS, SNR) grid")
        return cls(mcs, snr, per)

    def covers_mcs(self, mcs: int) -> bool:
        """True when the table has a curve for ``mcs``."""
        if mcs in self._mcs_rows:
            return True
        return bool(np.any(np.isclose(self.mcs, mcs)))

    def covers(self, mcs: int, sinr_db: float) -> bool:
        """True when ``mcs`` is tabulated and ``sinr_db`` lies within its SNR range."""
        if not self.covers_mcs(mcs):
            return False
        low, high = self.sinr_range_db(mcs)
        return low <= sinr_db <= high

    def sinr_range_db(self, mcs: int) -> tuple[float, float]:
        """The tabulated SNR range of ``mcs`` (all MCS share the grid's SNR axis)."""
        return float(self.snr_db[0]), float(self.snr_db[-1])

    def clamp(self, mcs: int, sinr_db: float) -> float:
        """``sinr_db`` limited to the tabulated range of ``mcs``."""
        low, high = self.sinr_range_db(mcs)
        return float(min(max(sinr_db, low), high))

    def lookup(self, mcs: int, sinr_db: float) -> float:
        """PER interpolated linearly in SNR; ``sinr_db`` must lie inside the tabulated range."""
        row = self._row(mcs)
        if self.snr_db.size == 1:
            return float(row[0])
        upper = int(
            np.clip(np.searchsorted(self.snr_db, sinr_db, side="left"), 1, self.snr_db.size - 1)
        )
        lower = upper - 1
        span = self.snr_db[upper] - self.snr_db[lower]
        fraction = (sinr_db - self.snr_db[lower]) / span
        return float(row[lower] + fraction * (row[upper] - row[lower]))

    def _row(self, mcs: int) -> NDArrayF:
        cached = self._mcs_rows.get(mcs)
        if cached is not None:
            return cached
        index = int(np.flatnonzero(np.isclose(self.mcs, mcs))[0])
        return np.asarray(self.per[index], dtype=np.float64)


# ---------------------------------------------------------------------------
# DISCRETE_EVENT_STREAM
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StreamEvent:
    """One row of a ``DISCRETE_EVENT_STREAM``."""

    event_id: str
    event_kind: str
    sim_time_s: float
    target_id: str
    payload: dict[str, Any]


class DiscreteEventSchedule:
    """The events of a ``DISCRETE_EVENT_STREAM`` in virtual-time order."""

    def __init__(self, events: tuple[StreamEvent, ...]) -> None:
        self.events = tuple(sorted(events, key=lambda event: (event.sim_time_s, event.event_id)))

    @classmethod
    def from_table(cls, table: pa.Table) -> DiscreteEventSchedule:
        return cls(
            tuple(
                StreamEvent(event_id, event_kind, float(sim_time_s), target_id, json.loads(payload))
                for event_id, event_kind, sim_time_s, target_id, payload in zip(
                    table.column("event_id").to_pylist(),
                    table.column("event_kind").to_pylist(),
                    table.column("sim_time_s").to_pylist(),
                    table.column("target_id").to_pylist(),
                    table.column("payload_json").to_pylist(),
                    strict=True,
                )
            )
        )

    def __iter__(self) -> Iterator[StreamEvent]:
        return iter(self.events)

    def __len__(self) -> int:
        return len(self.events)


# ---------------------------------------------------------------------------
# CHANNEL_TRACE_TENSOR
# ---------------------------------------------------------------------------

_SCALARS = (
    "path_loss_db",
    "sinr_db",
    "ref_signal_power_dbm",
    "noise_plus_interference_dbm",
)
_PSD_VECTORS = (
    "ref_signal_psd_dbm_per_hz",
    "noise_plus_interference_psd_dbm_per_hz",
    "psd_freq_centers_hz",
    "psd_bin_bandwidth_hz",
)


@dataclass(frozen=True)
class TraceSample:
    """The measurement columns of one channel-trace row (``None`` where the row has none)."""

    sim_time_s: float
    sample_source: str
    path_loss_db: float | None
    sinr_db: float | None
    ref_signal_power_dbm: float | None
    noise_plus_interference_dbm: float | None
    ref_signal_psd_dbm_per_hz: NDArrayF | None
    noise_plus_interference_psd_dbm_per_hz: NDArrayF | None
    psd_freq_centers_hz: NDArrayF | None
    psd_bin_bandwidth_hz: NDArrayF | None

    @property
    def has_psd(self) -> bool:
        return self.psd_freq_centers_hz is not None

    @property
    def is_available(self) -> bool:
        """Whether the sample carries a measurement of its own (ADR-0006 trace semantics)."""
        return self.sample_source in AVAILABLE_SAMPLE_SOURCES


def _number(array: NDArrayF, index: int) -> float | None:
    value = float(array[index])
    return None if math.isnan(value) else value


def _interpolate(first: float | None, second: float | None, fraction: float) -> float | None:
    if first is None or second is None:
        return None
    return first + fraction * (second - first)


def _interpolate_vectors(
    first: NDArrayF | None, second: NDArrayF | None, fraction: float
) -> NDArrayF | None:
    """Interpolate two PSD vectors; bins that do not line up keep the earlier vector."""
    if first is None or second is None or first.shape != second.shape:
        return first
    return np.asarray(first + fraction * (second - first), dtype=np.float64)


@dataclass(frozen=True)
class _TraceLink:
    times: NDArrayF
    sources: tuple[str, ...]
    scalars: dict[str, NDArrayF]
    vectors: dict[str, list[NDArrayF | None]]

    def sample_at(self, index: int) -> TraceSample:
        return TraceSample(
            sim_time_s=float(self.times[index]),
            sample_source=self.sources[index],
            path_loss_db=_number(self.scalars["path_loss_db"], index),
            sinr_db=_number(self.scalars["sinr_db"], index),
            ref_signal_power_dbm=_number(self.scalars["ref_signal_power_dbm"], index),
            noise_plus_interference_dbm=_number(self.scalars["noise_plus_interference_dbm"], index),
            ref_signal_psd_dbm_per_hz=self.vectors["ref_signal_psd_dbm_per_hz"][index],
            noise_plus_interference_psd_dbm_per_hz=self.vectors[
                "noise_plus_interference_psd_dbm_per_hz"
            ][index],
            psd_freq_centers_hz=self.vectors["psd_freq_centers_hz"][index],
            psd_bin_bandwidth_hz=self.vectors["psd_bin_bandwidth_hz"][index],
        )

    def interpolated(self, lower: int, sim_time_s: float) -> TraceSample:
        """Linear interpolation between sample ``lower`` and its successor at ``sim_time_s``."""
        upper = lower + 1
        first, second = self.sample_at(lower), self.sample_at(upper)
        span = float(self.times[upper]) - float(self.times[lower])
        fraction = (sim_time_s - float(self.times[lower])) / span

        def scalar(name: str) -> float | None:
            return _interpolate(
                _number(self.scalars[name], lower), _number(self.scalars[name], upper), fraction
            )

        def vector(name: str) -> NDArrayF | None:
            return _interpolate_vectors(
                self.vectors[name][lower], self.vectors[name][upper], fraction
            )

        return TraceSample(
            sim_time_s=sim_time_s,
            sample_source="model" if first.is_available and second.is_available else "unavailable",
            path_loss_db=scalar("path_loss_db"),
            sinr_db=scalar("sinr_db"),
            ref_signal_power_dbm=scalar("ref_signal_power_dbm"),
            noise_plus_interference_dbm=scalar("noise_plus_interference_dbm"),
            ref_signal_psd_dbm_per_hz=vector("ref_signal_psd_dbm_per_hz"),
            noise_plus_interference_psd_dbm_per_hz=vector("noise_plus_interference_psd_dbm_per_hz"),
            psd_freq_centers_hz=first.psd_freq_centers_hz,
            psd_bin_bandwidth_hz=first.psd_bin_bandwidth_hz,
        )


class ChannelTraceStore:
    """``CHANNEL_TRACE_TENSOR`` rows indexed by directed link and ordered by time.

    A row addresses a link by ``(src_node_id, src_interface_id, dst_node_id, dst_interface_id)``.
    An empty interface id is a wildcard for that endpoint's interfaces: a lookup tries the fully
    specified key first and then the wildcard keys.
    """

    def __init__(self, links: dict[LinkKey, _TraceLink]) -> None:
        self._links = links

    @classmethod
    def from_table(cls, table: pa.Table) -> ChannelTraceStore:
        key_columns = ("src_node_id", "src_interface_id", "dst_node_id", "dst_interface_id")
        keys = list(zip(*(table.column(name).to_pylist() for name in key_columns), strict=True))
        times_col = np.asarray(
            table.column("sim_time_s").to_numpy(zero_copy_only=False), dtype=np.float64
        )
        sources_col = table.column("sample_source").to_pylist()
        scalar_cols = {
            name: np.asarray(
                [math.nan if v is None else float(v) for v in table.column(name).to_pylist()],
                dtype=np.float64,
            )
            for name in _SCALARS
        }
        vector_cols = {name: table.column(name).to_pylist() for name in _PSD_VECTORS}
        indices_by_key: dict[LinkKey, list[int]] = {}
        for index, key in enumerate(keys):
            indices_by_key.setdefault(key, []).append(index)
        links: dict[LinkKey, _TraceLink] = {}
        for key, indices in sorted(indices_by_key.items()):
            ordered = sorted(indices, key=lambda index: (float(times_col[index]), index))
            order_arr = np.asarray(ordered, dtype=np.intp)
            links[key] = _TraceLink(
                times=times_col[order_arr],
                sources=tuple(sources_col[index] for index in ordered),
                scalars={name: scalar_cols[name][order_arr] for name in _SCALARS},
                vectors={
                    name: [vector_cols[name][index] for index in ordered] for name in _PSD_VECTORS
                },
            )
        return cls(links)

    @property
    def link_keys(self) -> tuple[LinkKey, ...]:
        return tuple(sorted(self._links))

    def link_for(
        self, src_node: str, src_interface: str, dst_node: str, dst_interface: str
    ) -> LinkKey | None:
        """The trace key covering a directed link, fully specified before wildcarded."""
        for key in (
            (src_node, src_interface, dst_node, dst_interface),
            (src_node, "", dst_node, dst_interface),
            (src_node, src_interface, dst_node, ""),
            (src_node, "", dst_node, ""),
        ):
            if key in self._links:
                return key
        return None

    def sample(
        self,
        key: LinkKey,
        sim_time_s: float,
        *,
        resample: ResampleRule,
    ) -> TraceSample:
        """The sample governing ``sim_time_s`` on the link addressed by ``key``.

        Raises :class:`TraceOutOfRange` when ``sim_time_s`` lies outside ``[first, last]`` sample
        time. The returned sample may carry no measurement (``unavailable`` rows, or a ``LINEAR``
        bracket with an unavailable end): callers decide what that means.
        """
        link = self._links[key]
        first, last = float(link.times[0]), float(link.times[-1])
        if not first <= sim_time_s <= last:
            raise TraceOutOfRange(
                f"sim_time_s={sim_time_s} lies outside the channel trace [{first}, {last}]"
                f" of link {key}",
                key=list(key),
                first_sample_s=first,
                last_sample_s=last,
                sim_time_s=sim_time_s,
            )
        index = _governing_index(link.times, sim_time_s, resample)
        if resample is ResampleRule.LINEAR and index + 1 < link.times.size:
            return link.interpolated(index, sim_time_s)
        return link.sample_at(index)

    def edge_sample(self, key: LinkKey, sim_time_s: float) -> TraceSample:
        """The first sample before the trace starts, or the last one after it ends."""
        link = self._links[key]
        index = 0 if sim_time_s < float(link.times[0]) else link.times.size - 1
        return link.sample_at(index)

    def last_usable(
        self, key: LinkKey, sim_time_s: float, usable: Callable[[TraceSample], bool]
    ) -> TraceSample:
        """The most recent sample at or before ``sim_time_s`` satisfying ``usable``.

        Raises :class:`TraceGap` when no earlier sample qualifies (there is nothing to hold).
        """
        link = self._links[key]
        index = _governing_index(link.times, sim_time_s, ResampleRule.STEP_HOLD)
        for candidate in range(index, -1, -1):
            sample = link.sample_at(candidate)
            if sample.is_available and usable(sample):
                return sample
        raise TraceGap(
            "no sample at or before the requested time carries the needed measurement to hold",
            key=list(key),
            sim_time_s=sim_time_s,
        )

    def loss_at(self, key: LinkKey, sim_time_s: float) -> float | None:
        """Measured path loss of a traced pair at ``sim_time_s`` (step-hold), if it has one."""
        link = self._links[key]
        index = _governing_index(link.times, sim_time_s, ResampleRule.STEP_HOLD)
        return _number(link.scalars["path_loss_db"], index)


def _cell_or_nan(table: pa.Table, name: str, index: int) -> float:
    value = table.column(name)[index].as_py()
    return math.nan if value is None else float(value)


def _governing_index(times: NDArrayF, sim_time_s: float, resample: ResampleRule) -> int:
    """Index of the sample that governs ``sim_time_s`` under a resample rule.

    ``STEP_HOLD`` takes the last sample at or before the time (a sample exactly at the time
    included), ``NEAREST`` the closest one (the earlier of two equally distant), and ``LINEAR``
    the sample that opens the bracket around the time.
    """
    if resample is ResampleRule.STEP_HOLD:
        return max(int(np.searchsorted(times, sim_time_s, side="right")) - 1, 0)
    right = int(np.searchsorted(times, sim_time_s, side="left"))
    if right == 0:
        return 0
    if right >= times.size:
        return times.size - 1
    left = right - 1
    if resample is ResampleRule.LINEAR:
        return left
    before = sim_time_s - float(times[left])
    after = float(times[right]) - sim_time_s
    return left if before <= after else right


IrReader = AntennaGainGrid | ChannelTraceStore | PerLookupTable | DiscreteEventSchedule


def load_ir(path: Path, kind: MaterializedIrKind, *, ir_schema_version: str) -> IrReader:
    """Read and validate one ``Materialized IR`` file into the reader for its kind."""
    table = read_ir_parquet(path, expected_kind=kind, expected_schema_version=ir_schema_version)
    if kind is MaterializedIrKind.ANTENNA_GAIN_GRID:
        return AntennaGainGrid.from_table(table)
    if kind is MaterializedIrKind.CHANNEL_TRACE_TENSOR:
        return ChannelTraceStore.from_table(table)
    if kind is MaterializedIrKind.PER_LOOKUP_TABLE:
        return PerLookupTable.from_table(table)
    return DiscreteEventSchedule.from_table(table)


# ---------------------------------------------------------------------------
# TRAJECTORY_ATTITUDE & EPHEMERIS Collected Data Asset readers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _NodeTrajectory:
    times: NDArrayF
    positions: NDArrayF  # shape (N, 3)
    attitudes: NDArrayF  # shape (N, 3), NaN when absent


class TrajectoryTraceStore:
    """Time-indexed ``TRAJECTORY_ATTITUDE`` reader with linear interpolation."""

    def __init__(self, nodes: dict[str, _NodeTrajectory]) -> None:
        self._nodes = nodes

    @classmethod
    def from_parquet(cls, path: Path) -> TrajectoryTraceStore:
        return cls.from_table(pq.read_table(path))

    @classmethod
    def from_table(cls, table: pa.Table) -> TrajectoryTraceStore:
        node_ids = [str(v) for v in table.column("node_id").to_pylist()]
        times = _floats(table, "sim_time_s")
        pos = np.column_stack((_floats(table, "x_m"), _floats(table, "y_m"), _floats(table, "z_m")))
        att_cols = []
        for col in ("yaw_deg", "pitch_deg", "roll_deg"):
            if col in table.column_names:
                att_cols.append(
                    np.asarray(
                        [
                            math.nan if v is None else float(v)
                            for v in table.column(col).to_pylist()
                        ],
                        dtype=np.float64,
                    )
                )
            else:
                att_cols.append(np.full(table.num_rows, math.nan, dtype=np.float64))
        att = np.column_stack(att_cols)
        by_node: dict[str, list[int]] = {}
        for idx, nid in enumerate(node_ids):
            by_node.setdefault(nid, []).append(idx)
        nodes: dict[str, _NodeTrajectory] = {}
        for nid, indices in sorted(by_node.items()):
            ordered = sorted(indices, key=lambda i: (float(times[i]), i))
            arr = np.asarray(ordered, dtype=np.intp)
            nodes[nid] = _NodeTrajectory(
                times=times[arr],
                positions=pos[arr],
                attitudes=att[arr],
            )
        return cls(nodes)

    def has_node(self, node_id: str) -> bool:
        return node_id in self._nodes

    def sample(
        self, node_id: str, sim_time_s: float
    ) -> tuple[NDArrayF, NDArrayF, tuple[float, float, float] | None] | None:
        traj = self._nodes.get(node_id)
        if traj is None or traj.times.size == 0:
            return None
        zeros = np.zeros(3, dtype=np.float64)
        if traj.times.size == 1 or sim_time_s <= float(traj.times[0]):
            att0 = traj.attitudes[0]
            attitude = (
                (float(att0[0]), float(att0[1]), float(att0[2]))
                if np.isfinite(att0).all()
                else None
            )
            return traj.positions[0].copy(), zeros, attitude
        if sim_time_s >= float(traj.times[-1]):
            att_last = traj.attitudes[-1]
            attitude = (
                (float(att_last[0]), float(att_last[1]), float(att_last[2]))
                if np.isfinite(att_last).all()
                else None
            )
            return traj.positions[-1].copy(), zeros, attitude
        right = int(np.searchsorted(traj.times, sim_time_s, side="right"))
        left = max(0, right - 1)
        right = min(traj.times.size - 1, right)
        dt = float(traj.times[right] - traj.times[left])
        if dt <= 0.0:
            att_l = traj.attitudes[left]
            attitude = (
                (float(att_l[0]), float(att_l[1]), float(att_l[2]))
                if np.isfinite(att_l).all()
                else None
            )
            return traj.positions[left].copy(), zeros, attitude
        frac = (sim_time_s - float(traj.times[left])) / dt
        p0, p1 = traj.positions[left], traj.positions[right]
        pos = p0 + frac * (p1 - p0)
        vel = (p1 - p0) / dt
        a0, a1 = traj.attitudes[left], traj.attitudes[right]
        attitude = None
        if np.isfinite(a0).all() and np.isfinite(a1).all():
            interp_att = a0 + frac * (a1 - a0)
            attitude = (float(interp_att[0]), float(interp_att[1]), float(interp_att[2]))
        return pos, vel, attitude


@dataclass(frozen=True)
class _SatelliteEphemeris:
    times: NDArrayF
    positions: NDArrayF  # shape (N, 3) ECEF m
    velocities: NDArrayF  # shape (N, 3) ECEF m/s


class EphemerisTraceStore:
    """Time-indexed ``EPHEMERIS`` reader with C1 cubic Hermite interpolation in ECEF."""

    def __init__(self, satellites: dict[str, _SatelliteEphemeris]) -> None:
        self._satellites = satellites

    @classmethod
    def from_parquet(cls, path: Path) -> EphemerisTraceStore:
        return cls.from_table(pq.read_table(path))

    @classmethod
    def from_table(cls, table: pa.Table) -> EphemerisTraceStore:
        node_ids = [str(v) for v in table.column("node_id").to_pylist()]
        times = _floats(table, "sim_time_s")
        pos = np.column_stack((_floats(table, "x_m"), _floats(table, "y_m"), _floats(table, "z_m")))
        vel = np.column_stack(
            (_floats(table, "vx_mps"), _floats(table, "vy_mps"), _floats(table, "vz_mps"))
        )
        by_sat: dict[str, list[int]] = {}
        for idx, nid in enumerate(node_ids):
            by_sat.setdefault(nid, []).append(idx)
        sats: dict[str, _SatelliteEphemeris] = {}
        for nid, indices in sorted(by_sat.items()):
            ordered = sorted(indices, key=lambda i: (float(times[i]), i))
            arr = np.asarray(ordered, dtype=np.intp)
            sats[nid] = _SatelliteEphemeris(
                times=times[arr],
                positions=pos[arr],
                velocities=vel[arr],
            )
        return cls(sats)

    def has_satellite(self, node_id: str) -> bool:
        return node_id in self._satellites

    def state_at(self, node_id: str, sim_time_s: float) -> SatelliteState | None:
        eph = self._satellites.get(node_id)
        if eph is None or eph.times.size == 0:
            return None
        if eph.times.size == 1 or sim_time_s <= float(eph.times[0]):
            return SatelliteState(
                position_m=eph.positions[0].copy(),
                velocity_mps=eph.velocities[0].copy(),
            )
        if sim_time_s >= float(eph.times[-1]):
            return SatelliteState(
                position_m=eph.positions[-1].copy(),
                velocity_mps=eph.velocities[-1].copy(),
            )
        right = int(np.searchsorted(eph.times, sim_time_s, side="right"))
        left = max(0, right - 1)
        right = min(eph.times.size - 1, right)
        dt = float(eph.times[right] - eph.times[left])
        if dt <= 0.0:
            return SatelliteState(
                position_m=eph.positions[left].copy(),
                velocity_mps=eph.velocities[left].copy(),
            )
        u = (sim_time_s - float(eph.times[left])) / dt
        u2 = u * u
        u3 = u2 * u
        p0, p1 = eph.positions[left], eph.positions[right]
        v0, v1 = eph.velocities[left], eph.velocities[right]
        pos = (
            (2.0 * u3 - 3.0 * u2 + 1.0) * p0
            + (u3 - 2.0 * u2 + u) * dt * v0
            + (-2.0 * u3 + 3.0 * u2) * p1
            + (u3 - u2) * dt * v1
        )
        vel = (
            ((6.0 * u2 - 6.0 * u) / dt) * p0
            + (3.0 * u2 - 4.0 * u + 1.0) * v0
            + ((-6.0 * u2 + 6.0 * u) / dt) * p1
            + (3.0 * u2 - 2.0 * u) * v1
        )
        return SatelliteState(position_m=pos, velocity_mps=vel)
