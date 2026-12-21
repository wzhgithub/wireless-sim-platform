"""Channel authority of the reference engine: where the loss of every path comes from (ADR-0006).

A Radio Interface's ``ChannelAuthorityMode`` decides who is the authority for the *wanted* signal
of a reception at that interface:

* ``PHYSICAL_MODEL`` — the environment propagation model, both antennas, thermal noise;
* ``MEASURED_LOSS_TRACE`` — the traced path loss replaces the synthetic propagation loss. The
  antennas of the scenario still apply, so a trace recorded between isotropic antennas is the
  total loss of the link;
* ``MEASURED_SINR_TRACE`` — the traced SINR (scalar, or as signal and noise-plus-interference
  PSDs) is the authority. External interference is added as ``ΔPSD``:
  ``1/SINR_new = 1/SINR_old + ΔI/S``, which needs the reference signal power ``S(t)``.

The authority for *interference coupling* between a transmitter and a receiver that are not the
two ends of a wanted link is separate: a traced ``(transmitter -> receiver)`` loss wins, then
the environment propagation model. When that model is ``prop.passthrough.v1`` (mandatory as
soon as a Radio Interface uses ``MEASURED_LOSS_TRACE``), only its declared
``interference_coupling_*`` parameters can supply a coupling loss; a co-channel pair left without
one is rejected before the run starts instead of being silently dropped from SINR.

Runtime ``GapPolicy`` and ``OutOfRangePolicy`` are resolved per Radio Interface from the data
bindings whose ``Binding Map`` covers it (the compiler's own coverage rule).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
import numpy.typing as npt

from wsim.compiler.semantics import binding_covers
from wsim.contracts import (
    ChannelAuthorityConflictError,
    ChannelAuthorityMode,
    DataAlignmentPolicy,
    DataAssetKind,
    DataBindingEntry,
    DataGapError,
    GapPolicy,
    OutOfRangeError,
    OutOfRangePolicy,
    ResampleRule,
)
from wsim.engine_ref.adjudication import WantedChannel
from wsim.engine_ref.dual_graph import CouplingSnapshot
from wsim.engine_ref.ir_readers import (
    ChannelTraceStore,
    LinkKey,
    TraceGap,
    TraceOutOfRange,
    TraceSample,
)
from wsim.engine_ref.physics import (
    band_of,
    band_overlap_hz,
    linear_to_db,
    noise_power_dbm,
    noise_psd_dbm_hz,
)
from wsim.engine_ref.primitives import (
    IsotropicAntenna,
    PassthroughPropagation,
    build_propagation,
)

if TYPE_CHECKING:
    from wsim.engine_ref.world import InterfaceRuntime, SimulationWorld

NDArrayF = npt.NDArray[np.float64]

_TRACE_KINDS = (DataAssetKind.LINK_LOSS_OR_SNR, DataAssetKind.INTERFERENCE_PSD)
#: From the strictest (never invent data) to the most permissive gap policy.
_GAP_STRICTNESS: tuple[GapPolicy, ...] = (
    GapPolicy.FAIL_FAST,
    GapPolicy.MARK_UNAVAILABLE,
    GapPolicy.HOLD_LAST,
    GapPolicy.FALLBACK_MODEL,
)


@dataclass(frozen=True)
class _Resolved:
    """Result of a measured-sample lookup before the channel is built from it."""

    sample: TraceSample | None = None
    use_fallback_model: bool = False


def resolve_runtime_policy(
    covering: Sequence[DataBindingEntry], kinds: Mapping[str, DataAssetKind]
) -> DataAlignmentPolicy:
    """Runtime alignment policy of a Radio Interface covered by ``covering`` data bindings.

    The gap policy comes from the bindings of time-series assets (link traces, interference PSDs)
    and the out-of-range policy from the PER table bindings, or from every covering binding when
    no PER table is bound. Where covering bindings disagree the strictest value applies: a
    fallback is honoured only when every asset that covers the Radio Interface allows it. The
    resample rule is the common rule of the time-series bindings, or step-hold when they differ.
    """
    time_series = [b for b in covering if kinds.get(b.asset_id) in _TRACE_KINDS]
    per_tables = [b for b in covering if kinds.get(b.asset_id) is DataAssetKind.PER_BLER_TABLE]
    gap_policies = {binding.alignment.gap_policy for binding in time_series}
    out_of_range = {binding.alignment.out_of_range_policy for binding in (per_tables or covering)}
    resample_rules = {binding.alignment.resample for binding in time_series}
    return DataAlignmentPolicy(
        resample=resample_rules.pop() if len(resample_rules) == 1 else ResampleRule.STEP_HOLD,
        gap_policy=next(
            (policy for policy in _GAP_STRICTNESS if policy in gap_policies), GapPolicy.FAIL_FAST
        ),
        out_of_range_policy=(
            OutOfRangePolicy.CLAMP_UNSCALED
            if out_of_range and OutOfRangePolicy.FAIL_FAST not in out_of_range
            else OutOfRangePolicy.FAIL_FAST
        ),
    )


class ChannelAuthority:
    """Resolves wanted channels, coupling losses and runtime data policies for one run."""

    def __init__(self, world: SimulationWorld) -> None:
        self._world = world
        environment = world.scenario.environment
        self._propagation = build_propagation(environment.propagation)
        self._noise_psd_dbm_hz = noise_psd_dbm_hz(
            environment.ambient_psd_dbm_hz, environment.noise_figure_db
        )
        self._trace_stores: list[ChannelTraceStore] = []
        kinds = {asset.asset_id: asset.kind for asset in world.plan.resolved_assets}
        self._policies: dict[str, DataAlignmentPolicy] = {
            interface.target_id: resolve_runtime_policy(
                [
                    binding
                    for binding in world.scenario.data_bindings
                    if binding_covers(binding, interface.node.node_id, interface.interface_id)
                ],
                kinds,
            )
            for interface in world.interfaces
        }

    # -- configuration ------------------------------------------------------

    def add_trace_store(self, store: ChannelTraceStore) -> None:
        self._trace_stores.append(store)

    @property
    def is_passthrough(self) -> bool:
        """True when the environment applies no synthetic loss of its own."""
        return isinstance(self._propagation, PassthroughPropagation)

    def policy_for(self, interface: InterfaceRuntime) -> DataAlignmentPolicy:
        return self._policies[interface.target_id]

    def noise_dbm(self, bandwidth_hz: float) -> float:
        """Thermal noise power over ``bandwidth_hz``."""
        return noise_power_dbm(self._noise_psd_dbm_hz, bandwidth_hz)

    # -- wanted channels ----------------------------------------------------

    def synthetic_rx_power_dbm(
        self, src: InterfaceRuntime, dst: InterfaceRuntime, at_s: float
    ) -> float:
        """Wanted power at ``dst`` under the environment's synthetic propagation model."""
        return self._link_power(src, dst, self._synthetic_loss(src, dst, at_s), at_s)

    def traced_loss_db(self, src: InterfaceRuntime, dst: InterfaceRuntime) -> float | None:
        """Measured coupling loss ``(src -> dst)`` at the current time, when the trace covers it."""
        link = self._trace_link(src, dst)
        if link is None:
            return None
        store, key = link
        return store.loss_at(key, self._world.now)

    def wanted_channel(
        self, src: InterfaceRuntime, dst: InterfaceRuntime, sim_time_s: float
    ) -> WantedChannel:
        """The wanted signal and noise floor of a reception at ``dst``, before interference."""
        mode = dst.channel_mode
        thermal = dst.noise_dbm
        if mode is ChannelAuthorityMode.PHYSICAL_MODEL:
            return WantedChannel(
                mode,
                thermal,
                rx_power_dbm=self.synthetic_rx_power_dbm(src, dst, sim_time_s),
                noise_dbm=thermal,
            )
        policy = self.policy_for(dst)
        needs = _has_loss if mode is ChannelAuthorityMode.MEASURED_LOSS_TRACE else _has_sinr
        resolved = self._resolve_sample(src, dst, sim_time_s, needs=needs, policy=policy)
        if resolved.use_fallback_model:
            if self.is_passthrough:
                raise DataGapError(
                    "FALLBACK_MODEL gap policy cannot bridge a data gap: the environment"
                    " propagation model is passthrough, so there is no model to fall back to",
                    details={"src": src.target_id, "dst": dst.target_id, "sim_time_s": sim_time_s},
                )
            return WantedChannel(
                mode,
                thermal,
                rx_power_dbm=self.synthetic_rx_power_dbm(src, dst, sim_time_s),
                noise_dbm=thermal,
            )
        if resolved.sample is None:
            return WantedChannel(mode, thermal, unavailable=True)
        sample = resolved.sample
        if mode is ChannelAuthorityMode.MEASURED_LOSS_TRACE:
            measured_loss = sample.path_loss_db
            assert measured_loss is not None  # guaranteed by _has_loss
            return WantedChannel(
                mode,
                thermal,
                rx_power_dbm=self._link_power(src, dst, measured_loss, sim_time_s),
                noise_dbm=thermal,
            )
        if sample.has_psd:
            edges = _bin_edges(sample)
            return WantedChannel(
                mode,
                thermal,
                rx_power_dbm=_psd_power_dbm(sample.ref_signal_psd_dbm_per_hz, edges),
                floor_dbm=_psd_power_dbm(sample.noise_plus_interference_psd_dbm_per_hz, edges),
                sinr_db=sample.sinr_db,
                signal_psd_dbm_per_hz=sample.ref_signal_psd_dbm_per_hz,
                floor_psd_dbm_per_hz=sample.noise_plus_interference_psd_dbm_per_hz,
                psd_bin_edges_hz=edges,
            )
        return WantedChannel(
            mode,
            thermal,
            rx_power_dbm=sample.ref_signal_power_dbm,
            sinr_db=sample.sinr_db,
            floor_dbm=sample.noise_plus_interference_dbm,
        )

    def _resolve_sample(
        self,
        src: InterfaceRuntime,
        dst: InterfaceRuntime,
        sim_time_s: float,
        *,
        needs: Callable[[TraceSample], bool],
        policy: DataAlignmentPolicy,
    ) -> _Resolved:
        """The trace sample governing ``sim_time_s``, after the gap and out-of-range policies."""
        link = self._trace_link(src, dst)
        if link is not None:
            store, key = link
            try:
                sample = store.sample(key, sim_time_s, resample=policy.resample)
            except TraceOutOfRange as error:
                if policy.out_of_range_policy is not OutOfRangePolicy.CLAMP_UNSCALED:
                    raise OutOfRangeError(
                        f"sim_time_s={sim_time_s} lies outside the channel trace"
                        f" [{error.details['first_sample_s']},"
                        f" {error.details['last_sample_s']}] of link {error.details['key']}",
                        details=dict(error.details),
                    ) from error
                sample = store.edge_sample(key, sim_time_s)
            if sample.is_available and needs(sample):
                return _Resolved(sample)

        gap = policy.gap_policy
        location = {
            "src": src.target_id,
            "dst": dst.target_id,
            "sim_time_s": sim_time_s,
            "gap_policy": gap.value,
        }
        if gap is GapPolicy.FAIL_FAST:
            raise DataGapError(
                f"channel trace carries no measurement for {src.target_id} ->"
                f" {dst.target_id} at sim_time_s={sim_time_s}",
                details=location,
            )
        if gap is GapPolicy.MARK_UNAVAILABLE:
            return _Resolved()
        if gap is GapPolicy.HOLD_LAST and link is not None:
            store, key = link
            try:
                return _Resolved(
                    store.last_usable(key, sim_time_s, lambda s: s.is_available and needs(s))
                )
            except TraceGap:
                pass
        if gap is GapPolicy.HOLD_LAST:
            raise DataGapError(
                "HOLD_LAST gap policy found no earlier sample carrying the needed measurement",
                details=location,
            )
        return _Resolved(use_fallback_model=True)

    # -- coupling graph input -------------------------------------------------

    def coupling_snapshot(self) -> CouplingSnapshot:
        """Geometry, antenna gains and coupling losses of every ordered pair at the current time."""
        interfaces = self._world.interfaces
        size = len(interfaces)
        ids = tuple(interface.target_id for interface in interfaces)
        positions = self._world.interface_positions()
        offsets = positions[None, :, :] - positions[:, None, :]  # offsets[src, dst]
        distance_m = np.linalg.norm(offsets, axis=-1)
        gain_db = np.zeros((size, size), dtype=np.float64)
        for index, interface in enumerate(interfaces):
            if isinstance(interface.antenna, IsotropicAntenna):
                continue
            gain_db[index, :] = interface.antenna.gain_db(
                interface.pointing_az_deg,
                interface.pointing_el_deg,
                unit_vectors_rows(offsets[index]),
            )
        centers = np.asarray([interface.center_freq_hz for interface in interfaces])
        bandwidths = np.asarray([interface.bandwidth_hz for interface in interfaces])
        lows = centers - bandwidths / 2.0
        highs = centers + bandwidths / 2.0
        loss_db = self._synthetic_loss_matrix(distance_m, centers)
        self._apply_traced_losses(loss_db, ids)
        low_hz = np.maximum(lows[:, None], lows[None, :])
        high_hz = np.minimum(highs[:, None], highs[None, :])
        overlapping = high_hz > low_hz
        low_hz = np.where(overlapping, low_hz, 0.0)
        high_hz = np.where(overlapping, high_hz, 0.0)
        node_index = {node_id: index for index, node_id in enumerate(sorted(self._world.nodes))}
        owners = np.asarray(
            [node_index[interface.node.node_id] for interface in interfaces], dtype=np.intp
        )
        may_transmit = np.asarray(
            [interface.may_transmit for interface in interfaces], dtype=np.bool_
        )
        can_receive = np.asarray(
            [interface.can_receive for interface in interfaces], dtype=np.bool_
        )
        candidate = (
            may_transmit[:, None]
            & can_receive[None, :]
            & (owners[:, None] != owners[None, :])
            & overlapping
        )
        return CouplingSnapshot(
            ids=ids,
            tx_psd_dbm_hz=np.asarray(
                [interface.tx_psd_dbm_hz for interface in interfaces], dtype=np.float64
            ),
            noise_dbm=np.asarray(
                [self.noise_dbm(bandwidth) for bandwidth in bandwidths], dtype=np.float64
            ),
            coupling_db=gain_db - loss_db,
            rx_gain_db=np.ascontiguousarray(gain_db.T),
            low_hz=low_hz,
            high_hz=high_hz,
            distance_m=distance_m,
            candidate=candidate,
        )

    def pairs_without_loss_authority(
        self, snapshot: CouplingSnapshot
    ) -> tuple[tuple[str, str], ...]:
        """Co-channel ``(transmitter, receiver)`` pairs whose coupling loss has no authority."""
        missing = snapshot.candidate & ~np.isfinite(snapshot.coupling_db)
        return tuple((snapshot.ids[src], snapshot.ids[dst]) for src, dst in np.argwhere(missing))

    # -- internals ------------------------------------------------------------

    def _synthetic_loss_matrix(self, distance_m: NDArrayF, centers_hz: NDArrayF) -> NDArrayF:
        if isinstance(self._propagation, PassthroughPropagation):
            model = self._propagation.coupling
            if model is None:
                return np.full(distance_m.shape, np.nan, dtype=np.float64)
            return np.asarray(model.path_loss_db(distance_m, centers_hz[:, None]), dtype=np.float64)
        return np.asarray(
            self._propagation.path_loss_db(distance_m, centers_hz[:, None]), dtype=np.float64
        )

    def _apply_traced_losses(self, loss_db: NDArrayF, ids: tuple[str, ...]) -> None:
        index = {target_id: position for position, target_id in enumerate(ids)}
        for store in self._trace_stores:
            for key in store.link_keys:
                loss = store.loss_at(key, self._world.now)
                if loss is None:
                    continue
                sources = self._world.interface_indices(key[0], key[1])
                targets = self._world.interface_indices(key[2], key[3])
                rows = np.asarray([index[item.target_id] for item in sources], dtype=np.intp)
                columns = np.asarray([index[item.target_id] for item in targets], dtype=np.intp)
                loss_db[np.ix_(rows, columns)] = loss

    def _synthetic_loss(self, src: InterfaceRuntime, dst: InterfaceRuntime, at_s: float) -> float:
        """Loss of the environment's synthetic model (``nan`` when there is none)."""
        model = (
            self._propagation.coupling
            if isinstance(self._propagation, PassthroughPropagation)
            else self._propagation
        )
        if model is None:
            return float("nan")
        return float(
            np.asarray(
                model.path_loss_db(self._world.distance_m(src, dst, at_s), src.center_freq_hz),
                dtype=np.float64,
            )
        )

    def _link_power(
        self,
        src: InterfaceRuntime,
        dst: InterfaceRuntime,
        path_loss_db: float,
        at_s: float,
    ) -> float:
        """Wanted power at ``dst`` for a transmit power, both antenna gains and a path loss."""
        tx_gain_db, rx_gain_db = self._world.gains(src, dst, at_s)
        source_low, source_high = band_of(src.center_freq_hz, src.bandwidth_hz)
        dst_low, dst_high = band_of(dst.center_freq_hz, dst.bandwidth_hz)
        overlap = float(band_overlap_hz(source_low, source_high, dst_low, dst_high))
        if overlap <= 0.0:
            return float("-inf")
        in_band_db = 10.0 * np.log10(overlap / src.bandwidth_hz)
        return float(src.tx_power_dbm + tx_gain_db - path_loss_db + rx_gain_db + in_band_db)

    def _trace_link(
        self, src: InterfaceRuntime, dst: InterfaceRuntime
    ) -> tuple[ChannelTraceStore, LinkKey] | None:
        for store in self._trace_stores:
            key = store.link_for(
                src.node.node_id,
                src.interface_id,
                dst.node.node_id,
                dst.interface_id,
            )
            if key is not None:
                return store, key
        return None


def unit_vectors_rows(offsets: NDArrayF) -> NDArrayF:
    """Unit vectors of each row of ``offsets`` (zero rows stay zero)."""
    norms = np.linalg.norm(offsets, axis=-1, keepdims=True)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(norms > 0.0, offsets / norms, 0.0)


def _has_loss(sample: TraceSample) -> bool:
    return sample.path_loss_db is not None


def _has_sinr(sample: TraceSample) -> bool:
    return sample.has_psd or sample.sinr_db is not None


def _bin_edges(sample: TraceSample) -> NDArrayF:
    """Frequency edges ``[f_0, ..., f_K]`` of a sample's PSD bins."""
    centers = np.asarray(sample.psd_freq_centers_hz, dtype=np.float64)
    widths = np.asarray(sample.psd_bin_bandwidth_hz, dtype=np.float64)
    return np.concatenate(((centers - widths / 2.0), (centers[-1:] + widths[-1:] / 2.0)))


def _psd_power_dbm(psd_dbm_per_hz: NDArrayF | None, edges_hz: NDArrayF) -> float:
    """Power of a piecewise-constant PSD integrated over its bins."""
    assert psd_dbm_per_hz is not None
    widths = np.diff(edges_hz)
    return linear_to_db(
        float(np.sum(np.power(10.0, (psd_dbm_per_hz + 10.0 * np.log10(widths)) / 10.0)))
    )


def validate_channel_authority(world: SimulationWorld) -> None:
    """Reject, before the run starts, every configuration without a loss authority.

    * a ``PHYSICAL_MODEL`` receiver needs a synthetic environment propagation model, which a
      passthrough model is not;
    * every co-channel ``(transmitter, receiver)`` pair needs a coupling loss: a traced one, or
      one from the environment model, or from the coupling parameters of ``prop.passthrough.v1``.
    """
    authority = world.channel
    if authority.is_passthrough and any(
        interface.channel_mode is ChannelAuthorityMode.PHYSICAL_MODEL and interface.can_receive
        for interface in world.interfaces
    ):
        raise ChannelAuthorityConflictError(
            "Radio Interfaces using ChannelAuthorityMode PHYSICAL_MODEL need a synthetic"
            " environment propagation model, but the scenario's is passthrough",
            details={
                "interfaces": [
                    interface.target_id
                    for interface in world.interfaces
                    if interface.channel_mode is ChannelAuthorityMode.PHYSICAL_MODEL
                    and interface.can_receive
                ]
            },
        )
    missing = authority.pairs_without_loss_authority(authority.coupling_snapshot())
    if missing:
        raise ChannelAuthorityConflictError(
            f"{len(missing)} co-channel (transmitter, receiver) pair(s), starting with"
            f" '{missing[0][0]}' -> '{missing[0][1]}', have no loss authority for interference"
            " coupling: add their rows to the CHANNEL_TRACE_TENSOR, or declare"
            " interference_coupling_exponent on prop.passthrough.v1",
            details={"pairs": [list(pair) for pair in missing[:20]]},
        )
