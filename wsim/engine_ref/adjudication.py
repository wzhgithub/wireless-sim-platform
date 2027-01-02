"""The Unified Per-Packet Adjudication Chain (ADR-0004 / ADR-0006).

Every over-the-air reception decision of the reference engine passes through
:meth:`UnifiedAdjudicationChain.adjudicate`, in this order and nowhere else:

1. **Interference PSD superposition** — the interference registered for the reception is cut
   into time chunks wherever an interferer starts or stops, and superposed as a power spectral
   density over the receiver's band (or over the bins of a measured PSD).
2. **Chunked SINR / EESM** — each time chunk (and, for a measured PSD, each frequency bin)
   yields a SINR; the effective SINR is the exponential effective SINR over the packet's
   time-frequency chunks, weighted by the resources each chunk occupies.
3. **Header sync** — the header is demodulated on the chunks it occupies; below
   ``header_sync_sinr_db`` the reception fails with ``HEADER_SYNC_FAILED``.
4. **PER lookup** — the packet error rate of the effective SINR for the packet's MCS, from a
   ``PER_LOOKUP_TABLE`` or the built-in curve. A SINR outside the table follows the scenario's
   ``OutOfRangePolicy``: fail fast, or clamp to the table edge unscaled.
5. **CRC** — one draw from the packet's own deterministic RNG stream turns the PER into a
   deterministic outcome: ``CRC_FAILED``, or delivery.

A lost packet whose dominant impairment is jammer interference is reported as
``JAMMING_DOMINANT``; a packet the PER table declares certainly lost is ``LOW_SINR``. The
chain never emits a MAC or routing failure code: those are decided before a packet reaches it.

Wanted-signal values (propagation, antenna gain, measured traces) are supplied by the caller as
a :class:`WantedChannel`; this module adds interference, SINR, PER and CRC.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

import numpy as np
import numpy.typing as npt

from wsim.contracts import (
    ChannelAuthorityConflictError,
    ChannelAuthorityMode,
    FailureReasonCode,
    OutOfRangeError,
    OutOfRangePolicy,
)
from wsim.engine_ref.ir_readers import PerLookupTable
from wsim.engine_ref.physics import (
    InterfererInterval,
    TimeChunk,
    db_to_linear,
    eesm_sinr_db,
    linear_to_db,
    nr_default_per,
    nr_eesm_beta,
    nr_mcs_rate_bps,
    split_time_chunks,
)
from wsim.store.rng import SeededRng

NDArrayF = npt.NDArray[np.float64]


@dataclass(frozen=True)
class PhyConfig:
    """PHY numerics shared by every Radio Interface of one engine build."""

    header_bytes: int = 24
    base_rate_bps: float = 1e6
    header_sync_sinr_db: float = -10.0
    #: Built-in PER curve: SINR required at MCS 0, extra SINR per MCS index, transition width.
    default_required_sinr_db: float = 4.0
    default_sinr_step_db: float = 3.0
    default_transition_db: float = 12.0
    #: Opt-in 3GPP NR EESM beta & MCS table profile (defaults preserve legacy golden digests).
    eesm_beta_profile: Literal["legacy_unity", "nr_3gpp"] = "legacy_unity"
    use_nr_mcs_table: bool = False
    nr_reference_bandwidth_hz: float = 20e6

    @property
    def header_duration_s(self) -> float:
        """Airtime of the header, always sent at the base rate."""
        return self.header_bytes * 8.0 / self.base_rate_bps

    def rate_bps(self, mcs: int, *, bandwidth_hz: float | None = None) -> float:
        """Payload rate of an MCS index (legacy power-of-two or opt-in 3GPP NR table)."""
        if self.use_nr_mcs_table:
            bw = self.nr_reference_bandwidth_hz if bandwidth_hz is None else bandwidth_hz
            return nr_mcs_rate_bps(mcs, bw)
        return float(self.base_rate_bps * (2**mcs))

    def airtime_s(
        self, payload_bytes: int, mcs: int, *, bandwidth_hz: float | None = None
    ) -> float:
        """Total airtime of a packet: header at the base rate plus payload at its MCS rate."""
        return self.header_duration_s + payload_bytes * 8.0 / self.rate_bps(
            mcs, bandwidth_hz=bandwidth_hz
        )

    def eesm_beta_for(self, mcs: int) -> float:
        """EESM scaling factor ``beta`` for ``mcs`` under the active profile."""
        return nr_eesm_beta(mcs) if self.eesm_beta_profile == "nr_3gpp" else 1.0

    def default_per(self, mcs: int, sinr_db: float) -> float:
        """Built-in raised-cosine PER curve, defined for every SINR.

        ``required = default_required_sinr_db + mcs · default_sinr_step_db``: the PER is 1 up to
        ``required − transition / 3`` and 0 from ``required + 2 · transition / 3``.
        """
        if self.use_nr_mcs_table:
            return nr_default_per(mcs, sinr_db)
        required = self.default_required_sinr_db + mcs * self.default_sinr_step_db
        lower = required - self.default_transition_db / 3.0
        if sinr_db <= lower:
            return 1.0
        position = (sinr_db - lower) / self.default_transition_db
        if position >= 1.0:
            return 0.0
        return float(0.5 * (1.0 + math.cos(math.pi * position)))


@dataclass(frozen=True)
class WantedChannel:
    """The wanted signal and noise floor of one reception, before any interference is added.

    One of three shapes is populated, following the receiver's ``ChannelAuthorityMode``:

    * uniform signal — ``rx_power_dbm`` and ``noise_dbm`` (``PHYSICAL_MODEL`` and
      ``MEASURED_LOSS_TRACE``: a synthetic or measured loss, thermal noise);
    * measured scalar SINR — ``sinr_db`` plus, when the trace carries them, ``rx_power_dbm``
      (the reference signal power ``S(t)``) and ``floor_dbm`` (the measured noise plus
      interference);
    * measured PSD — ``signal_psd_dbm_per_hz`` and ``floor_psd_dbm_per_hz`` on the bins
      delimited by ``psd_bin_edges_hz``.

    ``unavailable`` marks a reception whose measured channel had no data (``MARK_UNAVAILABLE``).
    """

    mode: ChannelAuthorityMode
    thermal_noise_dbm: float
    unavailable: bool = False
    rx_power_dbm: float | None = None
    noise_dbm: float | None = None
    sinr_db: float | None = None
    floor_dbm: float | None = None
    signal_psd_dbm_per_hz: NDArrayF | None = None
    floor_psd_dbm_per_hz: NDArrayF | None = None
    psd_bin_edges_hz: NDArrayF | None = None

    @property
    def has_psd(self) -> bool:
        return (
            self.signal_psd_dbm_per_hz is not None
            and self.floor_psd_dbm_per_hz is not None
            and self.psd_bin_edges_hz is not None
        )


@dataclass(frozen=True)
class ChainVerdict:
    """Outcome of one pass through the chain."""

    delivered: bool
    failure_reason: FailureReasonCode | None
    rx_power_dbm: float | None
    interference_dbm: float | None
    noise_dbm: float | None
    effective_sinr_db: float | None
    header_sinr_db: float | None
    per: float | None
    jamming_dominant: bool
    chunk_count: int
    interferer_count: int
    rng_stream_id: str


@dataclass(frozen=True)
class _ChunkSinr:
    """SINR and interference powers (linear) of one time chunk."""

    duration_s: float
    sinr_db: float
    interference_linear: float
    jamming_linear: float


_PHY_LOSSES = frozenset(
    {
        FailureReasonCode.HEADER_SYNC_FAILED,
        FailureReasonCode.LOW_SINR,
        FailureReasonCode.CRC_FAILED,
    }
)


class UnifiedAdjudicationChain:
    """The single reception pipeline; one instance serves the Radio Interfaces it is built for."""

    def __init__(
        self,
        *,
        phy: PhyConfig,
        per_table: PerLookupTable | None,
        out_of_range_policy: OutOfRangePolicy,
        seed: int,
    ) -> None:
        self._phy = phy
        self._per_table = per_table
        self._out_of_range_policy = out_of_range_policy
        self._seed = seed

    def adjudicate(
        self,
        wanted: WantedChannel,
        interferers: list[InterfererInterval],
        *,
        payload_bytes: int,
        mcs: int,
        crc_stream_key: str,
        eesm_beta: float | None = None,
        harq_combining: Literal["none", "chase", "ir"] = "none",
        harq_prior_sinr_linear: float = 0.0,
        harq_attempt: int = 1,
        bandwidth_hz: float | None = None,
    ) -> ChainVerdict:
        """Adjudicate one reception of ``payload_bytes`` at ``mcs`` under ``interferers``.

        Interferer intervals are relative to the start of the reception. ``crc_stream_key`` names
        the deterministic RNG stream of this packet's CRC draw.
        """
        if wanted.unavailable:
            return self._assemble(
                wanted,
                interferers,
                chunk_count=0,
                measured=(),
                failure_reason=FailureReasonCode.DATA_GAP_UNAVAILABLE,
                per=None,
                rng_stream_id="",
            )
        airtime = self._phy.airtime_s(payload_bytes, mcs, bandwidth_hz=bandwidth_hz)
        beta = self._phy.eesm_beta_for(mcs) if eesm_beta is None else float(eesm_beta)
        chunks = split_time_chunks(0.0, airtime, interferers)
        if wanted.has_psd:
            measured = [
                _ChunkSinr(c.duration_s, *self._psd_chunk(wanted, c, beta=beta)) for c in chunks
            ]
        else:
            measured = [_ChunkSinr(c.duration_s, *self._scalar_chunk(wanted, c)) for c in chunks]
        measured_tuple = tuple(measured)

        effective = eesm_sinr_db(
            [c.sinr_db for c in measured], [c.duration_s for c in measured], beta=beta
        )
        header = self._header_sinr(measured_tuple, beta=beta)
        if header < self._phy.header_sync_sinr_db:
            return self._assemble(
                wanted,
                interferers,
                chunk_count=len(chunks),
                measured=measured_tuple,
                failure_reason=FailureReasonCode.HEADER_SYNC_FAILED,
                per=None,
                rng_stream_id="",
                sinr=effective,
                header_sinr=header,
            )
        if effective == float("-inf"):
            # A chunk without wanted power: the packet is certainly lost, no table is consulted.
            return self._assemble(
                wanted,
                interferers,
                chunk_count=len(chunks),
                measured=measured_tuple,
                failure_reason=FailureReasonCode.LOW_SINR,
                per=None,
                rng_stream_id="",
                sinr=effective,
                header_sinr=header,
            )
        # Opt-in HARQ Chase / Incremental Redundancy soft combining across retries of the same TB.
        if harq_combining != "none" and harq_prior_sinr_linear > 0.0 and math.isfinite(effective):
            combined_linear = harq_prior_sinr_linear + db_to_linear(effective)
            effective = linear_to_db(combined_linear)
            if harq_combining == "ir" and harq_attempt > 1:
                # Incremental Redundancy coding gain from lower effective code rate (capped at RV4).
                effective += 1.5 * math.log2(min(harq_attempt, 4))
        per = self._packet_error_rate(mcs, effective)
        if per >= 1.0:
            failure: FailureReasonCode | None = FailureReasonCode.LOW_SINR
        elif SeededRng(self._seed, crc_stream_key).random() < per:
            failure = FailureReasonCode.CRC_FAILED
        else:
            failure = None
        return self._assemble(
            wanted,
            interferers,
            chunk_count=len(chunks),
            measured=measured_tuple,
            failure_reason=failure,
            per=per,
            rng_stream_id=crc_stream_key,
            sinr=effective,
            header_sinr=header,
        )

    def _assemble(
        self,
        wanted: WantedChannel,
        interferers: list[InterfererInterval],
        *,
        chunk_count: int,
        measured: tuple[_ChunkSinr, ...],
        failure_reason: FailureReasonCode | None,
        per: float | None,
        rng_stream_id: str,
        sinr: float | None = None,
        header_sinr: float | None = None,
    ) -> ChainVerdict:
        total = 0.0
        jamming = 0.0
        duration = 0.0
        for chunk in measured:
            total += chunk.interference_linear * chunk.duration_s
            jamming += chunk.jamming_linear * chunk.duration_s
            duration += chunk.duration_s
        # Average powers over the packet, to compare like with like (the floor is a power).
        floor = self._floor_linear(wanted)
        if duration > 0.0:
            jamming /= duration
            total /= duration
        dominant = jamming > 0.0 and jamming > floor and 2.0 * jamming >= total
        if failure_reason in _PHY_LOSSES and dominant:
            failure_reason = FailureReasonCode.JAMMING_DOMINANT
        interference_dbm = None if total <= 0.0 else linear_to_db(total)
        finite_sinr = None if sinr is None or not math.isfinite(sinr) else float(sinr)
        finite_header = (
            None if header_sinr is None or not math.isfinite(header_sinr) else float(header_sinr)
        )
        return ChainVerdict(
            delivered=failure_reason is None,
            failure_reason=failure_reason,
            rx_power_dbm=wanted.rx_power_dbm,
            interference_dbm=interference_dbm,
            noise_dbm=self._noise_dbm(wanted),
            effective_sinr_db=finite_sinr,
            header_sinr_db=finite_header,
            per=per,
            jamming_dominant=dominant,
            chunk_count=chunk_count,
            interferer_count=len(interferers),
            rng_stream_id=rng_stream_id,
        )

    def _scalar_chunk(self, wanted: WantedChannel, chunk: TimeChunk) -> tuple[float, float, float]:
        """``(sinr_db, interference, jamming)`` of a chunk for a uniform or scalar-SINR channel."""
        interference = chunk.power_linear()
        jamming = chunk.power_linear(jammers_only=True)
        if wanted.mode is ChannelAuthorityMode.MEASURED_SINR_TRACE:
            if wanted.sinr_db is None:
                raise ChannelAuthorityConflictError(
                    "a MEASURED_SINR_TRACE reception has no measured SINR",
                    details={"channel_mode": wanted.mode.value},
                )
            if interference <= 0.0:
                return wanted.sinr_db, 0.0, 0.0
            signal = wanted.rx_power_dbm
            if signal is None or signal == float("-inf"):
                raise ChannelAuthorityConflictError(
                    "MEASURED_SINR_TRACE reception under external interference has no reference"
                    " signal power S(t): 1/SINR_new = 1/SINR_old + dI/S is undefined without it",
                    details={
                        "channel_mode": wanted.mode.value,
                        "measured_sinr_db": wanted.sinr_db,
                        "interference_dbm": linear_to_db(interference),
                    },
                )
            inverse = db_to_linear(-wanted.sinr_db) + interference / db_to_linear(signal)
            return float(-10.0 * math.log10(inverse)), interference, jamming
        signal = float("-inf") if wanted.rx_power_dbm is None else wanted.rx_power_dbm
        noise = float("-inf") if wanted.noise_dbm is None else wanted.noise_dbm
        signal_linear = db_to_linear(signal)
        noise_linear = db_to_linear(noise)
        return linear_to_db(signal_linear / (noise_linear + interference)), interference, jamming

    def _psd_chunk(
        self, wanted: WantedChannel, chunk: TimeChunk, *, beta: float = 1.0
    ) -> tuple[float, float, float]:
        """``(sinr_db, interference, jamming)`` of a chunk for a measured PSD channel."""
        edges = np.asarray(wanted.psd_bin_edges_hz, dtype=np.float64)
        signal = np.asarray(wanted.signal_psd_dbm_per_hz, dtype=np.float64)
        floor = np.asarray(wanted.floor_psd_dbm_per_hz, dtype=np.float64)
        widths = np.diff(edges)
        delta = np.zeros_like(widths)
        delta_jamming = np.zeros_like(widths)
        for item in chunk.interferers:
            overlap = np.clip(
                np.minimum(edges[1:], item.high_hz) - np.maximum(edges[:-1], item.low_hz),
                0.0,
                None,
            )
            density = db_to_linear(item.psd_dbm_hz + item.rx_gain_db)
            delta += density * overlap
            if item.is_jammer:
                delta_jamming += density * overlap
        signal_power = np.power(10.0, (signal + 10.0 * np.log10(widths)) / 10.0)
        floor_power = np.power(10.0, (floor + 10.0 * np.log10(widths)) / 10.0)
        with np.errstate(divide="ignore", invalid="ignore"):
            bin_sinr = 10.0 * np.log10(signal_power / (floor_power + delta))
        return (
            eesm_sinr_db(bin_sinr, widths, beta=beta),
            float(np.sum(delta)),
            float(np.sum(delta_jamming)),
        )

    def _header_sinr(self, measured: tuple[_ChunkSinr, ...], *, beta: float = 1.0) -> float:
        """Effective SINR over the header portion of the packet."""
        header_end = self._phy.header_duration_s
        elapsed = 0.0
        sinrs: list[float] = []
        weights: list[float] = []
        for chunk in measured:
            covered = min(elapsed + chunk.duration_s, header_end) - min(elapsed, header_end)
            if covered > 0.0:
                sinrs.append(chunk.sinr_db)
                weights.append(covered)
            elapsed += chunk.duration_s
        return eesm_sinr_db(sinrs, weights, beta=beta)

    def _floor_linear(self, wanted: WantedChannel) -> float:
        """Power (linear) the jamming must exceed to be the dominant impairment."""
        if wanted.noise_dbm is not None:
            return db_to_linear(wanted.noise_dbm)
        if wanted.floor_dbm is not None:
            return db_to_linear(wanted.floor_dbm)
        if wanted.has_psd:
            edges = np.asarray(wanted.psd_bin_edges_hz, dtype=np.float64)
            floor = np.asarray(wanted.floor_psd_dbm_per_hz, dtype=np.float64)
            return float(np.sum(np.power(10.0, (floor + 10.0 * np.log10(np.diff(edges))) / 10.0)))
        return db_to_linear(wanted.thermal_noise_dbm)

    def _noise_dbm(self, wanted: WantedChannel) -> float | None:
        if wanted.noise_dbm is not None:
            return wanted.noise_dbm
        if wanted.floor_dbm is not None:
            return wanted.floor_dbm
        if wanted.has_psd:
            return linear_to_db(self._floor_linear(wanted))
        return None

    def _packet_error_rate(self, mcs: int, sinr_db: float) -> float:
        """PER for ``sinr_db``; a table lookup outside its range follows the out-of-range policy."""
        table = self._per_table
        if table is None:
            return self._phy.default_per(mcs, sinr_db)
        if table.covers(mcs, sinr_db):
            return table.lookup(mcs, sinr_db)
        clamp = self._out_of_range_policy is OutOfRangePolicy.CLAMP_UNSCALED
        if clamp and table.covers_mcs(mcs):
            return table.lookup(mcs, table.clamp(mcs, sinr_db))
        raise OutOfRangeError(
            f"effective SINR {sinr_db:.3f} dB of MCS {mcs} lies outside the PER lookup table"
            f" [{table.sinr_range_db(mcs)[0]:g}, {table.sinr_range_db(mcs)[1]:g}] dB",
            details={
                "mcs": mcs,
                "effective_sinr_db": sinr_db,
                "table_min_sinr_db": table.sinr_range_db(mcs)[0],
                "table_max_sinr_db": table.sinr_range_db(mcs)[1],
                "out_of_range_policy": self._out_of_range_policy.value,
            },
        )
