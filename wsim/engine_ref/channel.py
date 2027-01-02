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

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
import numpy.typing as npt

from wsim.compiler.semantics import binding_covers
from wsim.compute.backend import ComputeBackend, resolve_backend
from wsim.compute.kernels.coupling import compute_band_overlap, pairwise_geometry
from wsim.contracts import (
    ChannelAuthorityConflictError,
    ChannelAuthorityMode,
    DataAlignmentPolicy,
    DataAssetKind,
    DataBindingEntry,
    DataGapError,
    GapPolicy,
    LinkRole,
    OutOfRangeError,
    OutOfRangePolicy,
    ResampleRule,
)
from wsim.engine_ref import physics
from wsim.engine_ref.adjudication import WantedChannel
from wsim.engine_ref.dual_graph import CouplingSnapshot
from wsim.engine_ref.ir_readers import (
    ChannelTraceStore,
    LinkKey,
    TraceGap,
    TraceOutOfRange,
    TraceSample,
)
from wsim.engine_ref.ntn_link import (
    NtnLinks,
    RadioLeg,
    feeder_station_in_sight,
    in_band_db,
    is_satellite,
)
from wsim.engine_ref.physics import (
    FADING_PATHS,
    band_of,
    band_overlap_hz,
    fading_phasors,
    linear_to_db,
    noise_power_dbm,
    noise_psd_dbm_hz,
)
from wsim.engine_ref.primitives import (
    DopplerFastFadingPropagation,
    IsotropicAntenna,
    NtnPropagation,
    NtnRainParams,
    PassthroughPropagation,
    PropagationModel,
    TerrainDemParams,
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
    """Resolves wanted channels, coupling losses and runtime data policies for one run.

    ``backend`` is the compute backend the coupling kernel runs on. Left unset, it is the host's:
    NVIDIA CUDA where there is one, and NumPy everywhere else.
    """

    def __init__(self, world: SimulationWorld, *, backend: ComputeBackend | None = None) -> None:
        self._world = world
        self._backend = resolve_backend() if backend is None else backend
        environment = world.scenario.environment
        self._propagation = build_propagation(environment.propagation)
        self._fallback_propagation: PropagationModel | None = (
            build_propagation(environment.fallback_propagation)
            if environment.fallback_propagation is not None
            else None
        )
        self._interface_propagations: dict[str, PropagationModel] = {
            interface.target_id: build_propagation(interface.spec.propagation)
            for interface in world.interfaces
            if interface.spec.propagation is not None
        }
        # The channel of TR 38.811 for the links between the satellites and the ground, when the
        # scenario's propagation primitive is that one (ADR-0015, N3b).
        ntn_model: NtnPropagation | None = None
        if isinstance(self._propagation, NtnPropagation):
            ntn_model = self._propagation
        elif isinstance(self._fallback_propagation, NtnPropagation):
            ntn_model = self._fallback_propagation
        else:
            for model in self._interface_propagations.values():
                if isinstance(model, NtnPropagation):
                    ntn_model = model
                    break
        self._ntn: NtnLinks | None = NtnLinks(world, ntn_model) if ntn_model is not None else None
        self._ambient_psd_dbm_hz = environment.ambient_psd_dbm_hz
        self._default_noise_figure_db = environment.noise_figure_db
        self._noise_psd_dbm_hz = noise_psd_dbm_hz(
            environment.ambient_psd_dbm_hz, environment.noise_figure_db
        )
        self._trace_stores: list[ChannelTraceStore] = []
        #: Phasor tables of the fast fading, by directed link: derived from the seed, never drawn.
        self._phasors: dict[tuple[str, str], npt.NDArray[np.complex128]] = {}
        self._last_snapshot: CouplingSnapshot | None = None
        self._last_snapshot_time_s: float = -1.0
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

    @property
    def acir_db(self) -> float | None:
        """Opt-in Adjacent-Channel Interference Ratio (dB) on the environment propagation model."""
        return getattr(self._propagation, "acir_db", None)

    @property
    def handover_interruption_s(self) -> float:
        """Opt-in satellite handover interruption duration in seconds (0.0 when disabled)."""
        if isinstance(self._propagation, NtnPropagation):
            return self._propagation.handover_interruption_s
        return 0.0

    @property
    def forward_uplink_interference(self) -> bool:
        """Whether a transparent transponder forwards uplink co-channel interference."""
        if isinstance(self._propagation, NtnPropagation):
            return self._propagation.forward_uplink_interference
        return False

    def set_beam_target(
        self,
        satellite_node_id: str,
        target_ground_position_m: npt.ArrayLike | None,
        *,
        max_off_nadir_deg: float = 45.0,
    ) -> None:
        """Steer or clear the beams of ``satellite_node_id`` in the NTN channel when active."""
        if self._ntn is None:
            return
        if target_ground_position_m is None:
            self._ntn._beam_targets.pop(satellite_node_id, None)
        else:
            self._ntn.set_beam_target(
                satellite_node_id,
                target_ground_position_m,
                max_off_nadir_deg=max_off_nadir_deg,
            )

    def has_synthetic_authority_for(self, interface: InterfaceRuntime) -> bool:
        """True when ``interface`` has a synthetic propagation model (own, env, or fallback)."""
        if interface.target_id in self._interface_propagations:
            return True
        if not self.is_passthrough:
            return True
        return self._fallback_propagation is not None

    def _effective_propagation(
        self, dst: InterfaceRuntime | None = None
    ) -> PropagationModel | None:
        """Synthetic propagation model governing ``dst`` (ADR-0017)."""
        if dst is not None and dst.target_id in self._interface_propagations:
            return self._interface_propagations[dst.target_id]
        if not isinstance(self._propagation, PassthroughPropagation):
            return self._propagation
        if self._fallback_propagation is not None:
            return self._fallback_propagation
        return self._propagation.coupling

    def policy_for(self, interface: InterfaceRuntime) -> DataAlignmentPolicy:
        return self._policies[interface.target_id]

    def noise_dbm(self, bandwidth_hz: float, noise_figure_db: float | None = None) -> float:
        """Thermal noise power over ``bandwidth_hz`` (honoring per-interface noise figure)."""
        psd = (
            self._noise_psd_dbm_hz
            if noise_figure_db is None
            else noise_psd_dbm_hz(self._ambient_psd_dbm_hz, noise_figure_db)
        )
        return noise_power_dbm(psd, bandwidth_hz)

    # -- wanted channels ----------------------------------------------------

    def synthetic_rx_power_dbm(
        self, src: InterfaceRuntime, dst: InterfaceRuntime, at_s: float
    ) -> float:
        """Wanted power at ``dst`` under the environment's synthetic propagation model."""
        if self._is_ntn_link(src, dst):
            assert self._ntn is not None
            return self._ntn.direct_channel_power_dbm(src, dst, at_s)
        return self._link_power(src, dst, self._synthetic_loss(src, dst, at_s), at_s)

    def _is_ntn_link(self, src: InterfaceRuntime, dst: InterfaceRuntime) -> bool:
        """Whether the pair is a link between a satellite and the ground under the channel of
        TR 38.811 — or an ``Inter-Satellite Link`` of a constellation that declares its links, which
        the channel reads as the ideal link."""
        return self._ntn is not None and self._ntn.touches_a_satellite(src, dst)

    def satellite_is_fed(self, satellite: InterfaceRuntime, at_s: float) -> bool:
        """Whether a ``Transparent Payload`` has a ``Feeder Station`` in its sight at ``at_s``: it
        carries a terminal's traffic only while it does (ADR-0015, "The ground")."""
        return feeder_station_in_sight(self._world, satellite, at_s)

    def leg_is_up(self, leg: RadioLeg, at_s: float) -> bool:
        """Whether a leg of a radio path with a satellite at one end can be travelled at ``at_s``.

        Under the channel of TR 38.811 the satellite serves the node on the ground: it stands at
        or above the constellation's minimum elevation as the node sees it, with the Earth not
        between them, and inside the pattern of its beams. Under any other model the satellite
        needs only to be visible to the node, as its view of it says. An ``Inter-Satellite Link``
        stands while its two satellites see each other, within the constellation's range limit.
        """
        if self._is_inter_satellite(leg.transmitter, leg.receiver):
            return self.inter_satellite_link_is_up(leg.transmitter, leg.receiver, at_s)
        if is_satellite(leg.transmitter.node):
            ground, satellite = leg.receiver, leg.transmitter
        else:
            ground, satellite = leg.transmitter, leg.receiver
        if self._ntn is not None:
            return self._ntn.serves(ground, satellite, at_s)
        return self._world.satellites.is_visible(ground.node.node_id, satellite.node.node_id, at_s)

    def _declares_inter_satellite_links(self) -> bool:
        """Whether the constellation declares its ``Inter-Satellite Link`` s."""
        constellation = self._world.plan.constellation
        return constellation is not None and constellation.inter_satellite_links is not None

    def _is_inter_satellite(self, src: InterfaceRuntime, dst: InterfaceRuntime) -> bool:
        """Whether the pair is an ``Inter-Satellite Link``: the two ``Inter-Satellite Link`` Radio
        Interfaces of two satellites of a constellation that declares its links. Under the channel
        of TR 38.811 the link is the ideal one of :mod:`wsim.engine_ref.ntn_link`; under any other
        model it is a link of that model between the antennas the scenario mounts."""
        if not self._declares_inter_satellite_links() or not (
            is_satellite(src.node) and is_satellite(dst.node)
        ):
            return False
        return self._on_inter_satellite_links(src, dst)

    def _on_inter_satellite_links(self, src: InterfaceRuntime, dst: InterfaceRuntime) -> bool:
        if self._ntn is not None:
            return self._ntn.on_an_inter_satellite_link(src, dst)
        ends = {src.target_id, dst.target_id}
        return any(
            link.link_role is LinkRole.INTER_SATELLITE
            and ends
            == {
                f"iface:{link.src_node_id}:{link.src_interface_id}",
                f"iface:{link.dst_node_id}:{link.dst_interface_id}",
            }
            for link in self._world.logical.links.values()
        )

    def inter_satellite_link_is_up(
        self, src: InterfaceRuntime, dst: InterfaceRuntime, at_s: float
    ) -> bool:
        """Whether the ``Inter-Satellite Link`` from ``src`` to ``dst`` stands at ``at_s``: the
        two satellites see each other and lie within the constellation's range limit. Under a
        propagation model other than the channel of TR 38.811 only the sight is asked."""
        if self._ntn is not None:
            return self._ntn.inter_satellite_link_is_up(src, dst, at_s)
        return self._world.satellites.see_each_other(src.node.node_id, dst.node.node_id, at_s)

    def relative_doppler_hz(
        self, src: InterfaceRuntime, dst: InterfaceRuntime, at_s: float
    ) -> float:
        """Maximum Doppler shift of the link ``src -> dst``: how fast its ends close, times the
        transmitter's frequency over the speed of light."""
        closing = float(np.linalg.norm(src.node.velocity_at(at_s) - dst.node.velocity_at(at_s)))
        return float(physics.doppler_shift_hz(closing, src.center_freq_hz))

    def wanted_power_matrix(
        self,
        sources: Sequence[InterfaceRuntime],
        receivers: Sequence[InterfaceRuntime],
        at_s: float,
    ) -> NDArrayF:
        """Power in dBm each of ``receivers`` gets from each of ``sources``, as
        ``[source, receiver]``.

        Every entry is the wanted power of a reception under the same budget :meth:`wanted_channel`
        gives a packet: transmit power, both antenna gains, the synthetic loss (with its fast
        fading) or the traced one in its place, and the share of the source's band the receiver
        accepts. A pair with no band in common, or no loss authority, is ``-inf``.
        """
        count_src, count_rx = len(sources), len(receivers)
        power = np.full((count_src, count_rx), float("-inf"), dtype=np.float64)
        if not count_src or not count_rx:
            return power
        source_at = np.asarray([item.node.position_at(at_s) for item in sources], dtype=np.float64)
        receiver_at = np.asarray(
            [item.node.position_at(at_s) for item in receivers], dtype=np.float64
        )
        offsets = receiver_at[None, :, :] - source_at[:, None, :]
        distance_m = np.linalg.norm(offsets, axis=-1)
        tx_gain = np.zeros((count_src, count_rx), dtype=np.float64)
        rx_gain = np.zeros((count_src, count_rx), dtype=np.float64)
        for index, source in enumerate(sources):
            if not isinstance(source.antenna, IsotropicAntenna):
                tx_gain[index, :] = source.antenna.gain_db(
                    source.pointing_az_deg,
                    source.pointing_el_deg,
                    unit_vectors_rows(offsets[index]),
                )
        for index, receiver in enumerate(receivers):
            if not isinstance(receiver.antenna, IsotropicAntenna):
                rx_gain[:, index] = receiver.antenna.gain_db(
                    receiver.pointing_az_deg,
                    receiver.pointing_el_deg,
                    unit_vectors_rows(-offsets[:, index, :]),
                )
        centers = np.asarray([item.center_freq_hz for item in sources], dtype=np.float64)
        bandwidths = np.asarray([item.bandwidth_hz for item in sources], dtype=np.float64)
        loss_db = np.array(
            self._synthetic_loss_matrix(distance_m, centers, receivers=receivers), dtype=np.float64
        )
        self._overlay_traced_losses(loss_db, sources, receivers)
        loss_db += self._fading_matrix(sources, receivers, at_s)
        receiver_centers = np.asarray([item.center_freq_hz for item in receivers], dtype=np.float64)
        receiver_bandwidths = np.asarray(
            [item.bandwidth_hz for item in receivers], dtype=np.float64
        )
        source_low, source_high = centers - bandwidths / 2.0, centers + bandwidths / 2.0
        receiver_low = receiver_centers - receiver_bandwidths / 2.0
        receiver_high = receiver_centers + receiver_bandwidths / 2.0
        overlap = band_overlap_hz(
            source_low[:, None], source_high[:, None], receiver_low[None, :], receiver_high[None, :]
        )
        heard = (overlap > 0.0) & np.isfinite(loss_db)
        with np.errstate(divide="ignore", invalid="ignore"):
            in_band = 10.0 * np.log10(np.where(heard, overlap, np.nan) / bandwidths[:, None])
            budget = (
                np.asarray([item.tx_power_dbm for item in sources], dtype=np.float64)[:, None]
                + tx_gain
                - loss_db
                + rx_gain
                + in_band
            )
        power[heard] = budget[heard]
        for column, receiver in enumerate(receivers):
            if receiver.channel_mode is ChannelAuthorityMode.PHYSICAL_MODEL:
                continue
            # Where a trace is the authority for what the receiver gets (ADR-0006), no budget
            # of this matrix speaks for it: each entry is taken from the trace, as a packet's
            # wanted channel would be. A pair the trace does not measure is simply not heard.
            for row, source in enumerate(sources):
                power[row, column] = self._traced_power_dbm(source, receiver, at_s)
        return power

    def _traced_power_dbm(self, src: InterfaceRuntime, dst: InterfaceRuntime, at_s: float) -> float:
        """Wanted power at a ``MEASURED_*`` receiver from ``src``, or ``-inf`` when the trace
        gives none at ``at_s``."""
        try:
            level = self.wanted_channel(src, dst, at_s).rx_power_dbm
        except (DataGapError, OutOfRangeError):
            return float("-inf")
        return float("-inf") if level is None else float(level)

    def traced_loss_db(self, src: InterfaceRuntime, dst: InterfaceRuntime) -> float | None:
        """Measured coupling loss ``(src -> dst)`` at the current time, when the trace covers it."""
        link = self._trace_link(src, dst)
        if link is None:
            return None
        store, key = link
        return store.loss_at(key, self._world.now)

    def wanted_channel(
        self,
        src: InterfaceRuntime,
        dst: InterfaceRuntime,
        sim_time_s: float,
        *,
        legs: tuple[RadioLeg, RadioLeg] | None = None,
    ) -> WantedChannel:
        """The wanted signal and noise floor of a reception at ``dst``, before interference.

        ``legs`` names the two links of a ``Transparent Payload`` the reception travelled over;
        under the physical model the channel is then read once, at ``dst``, from both (ADR-0015).
        A receiver under a measured trace keeps its trace as the authority, as for any link.
        """
        mode = dst.channel_mode
        thermal = dst.noise_dbm
        if mode is ChannelAuthorityMode.PHYSICAL_MODEL:
            if legs is not None:
                if self._ntn is not None:
                    base = self._ntn.path_channel(legs, sim_time_s)
                    if self.forward_uplink_interference and base.rx_power_dbm is not None:
                        return self._apply_transparent_uplink_interference(base, legs, sim_time_s)
                    return base
                return self._lossless_path_channel(legs, sim_time_s)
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
            if self.is_passthrough and self._fallback_propagation is None:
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
        geometry = pairwise_geometry(positions, positions, backend=self._backend)
        offsets, distance_m = geometry.offsets_m, geometry.distance_m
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
        loss_db = self._synthetic_loss_matrix(distance_m, centers, receivers=interfaces)
        rx_gain_db = gain_db.T
        unreachable = np.zeros((size, size), dtype=np.bool_)
        if self._ntn is not None:
            # The links between the satellites and the ground take the loss of TR 38.811 and the
            # gain of the satellite's beam, in place of the scenario's antenna for the satellite.
            rx_gain_db, unreachable = self._overlay_ntn(loss_db, gain_db, interfaces)
        # A traced loss is the authority where there is one: it is written over the model's.
        self._apply_traced_losses(loss_db, ids)
        band = compute_band_overlap(centers, bandwidths, centers, bandwidths, backend=self._backend)
        low_hz, high_hz, overlapping = band.low_hz, band.high_hz, band.overlapping
        acir = self.acir_db
        if acir is not None:
            src_low = centers - bandwidths / 2.0
            src_high = centers + bandwidths / 2.0
            gap_hz = np.maximum(
                0.0,
                np.maximum(
                    src_low[:, None] - src_high[None, :], src_low[None, :] - src_high[:, None]
                ),
            )
            adjacent = (~overlapping) & (
                gap_hz <= 0.5 * (bandwidths[:, None] + bandwidths[None, :])
            )
            if np.any(adjacent):
                eff_bw = np.minimum(bandwidths[:, None], bandwidths[None, :])
                loss_db = np.where(adjacent, loss_db + acir, loss_db)
                low_hz = np.where(adjacent, src_low[None, :], low_hz)
                high_hz = np.where(adjacent, src_low[None, :] + eff_bw, high_hz)
                overlapping = overlapping | adjacent
        node_index = {node_id: index for index, node_id in enumerate(sorted(self._world.nodes))}
        owners = np.asarray(
            [node_index[interface.node.node_id] for interface in interfaces], dtype=np.intp
        )
        # A node the ``node.enabled`` knob switched off neither emits nor receives. (A node in
        # outage keeps its couplings: a fault declares no graph dirty, and a reception at such a
        # node is refused before it starts.)
        may_transmit = np.asarray(
            [interface.may_transmit and interface.node.enabled for interface in interfaces],
            dtype=np.bool_,
        )
        can_receive = np.asarray(
            [interface.can_receive and interface.node.enabled for interface in interfaces],
            dtype=np.bool_,
        )
        candidate = (
            may_transmit[:, None]
            & can_receive[None, :]
            & (owners[:, None] != owners[None, :])
            & overlapping
            # A satellite with a node below its horizon, or outside the pattern of its beams,
            # has no link to it: the pair couples no more than two nodes with no band in common,
            # and it is not a pair without a loss authority.
            & ~unreachable
        )
        snapshot = CouplingSnapshot(
            ids=ids,
            tx_psd_dbm_hz=np.asarray(
                [interface.tx_psd_dbm_hz for interface in interfaces], dtype=np.float64
            ),
            noise_dbm=np.asarray(
                [
                    self.noise_dbm(interface.bandwidth_hz, interface.spec.noise_figure_db)
                    for interface in interfaces
                ],
                dtype=np.float64,
            ),
            coupling_db=gain_db - loss_db,
            rx_gain_db=np.ascontiguousarray(rx_gain_db),
            low_hz=low_hz,
            high_hz=high_hz,
            distance_m=distance_m,
            candidate=candidate,
        )
        self._last_snapshot = snapshot
        self._last_snapshot_time_s = self._world.now
        return snapshot

    def coupling_snapshot_for(self, interfaces: tuple[str, ...] | None) -> CouplingSnapshot:
        """Incremental ``CouplingSnapshot`` when only a small subset of interfaces changed at the
        current instant; falls back to full :meth:`coupling_snapshot` otherwise."""
        if (
            interfaces is None
            or self._last_snapshot is None
            or self._last_snapshot_time_s != self._world.now
            or self._ntn is not None
            or self._trace_stores
            or self.acir_db is not None
            or isinstance(self._propagation, (TerrainDemParams, NtnRainParams))
        ):
            return self.coupling_snapshot()
        all_ifaces = self._world.interfaces
        size = len(all_ifaces)
        if len(interfaces) * 2 >= size or len(self._last_snapshot.ids) != size:
            return self.coupling_snapshot()
        prev = self._last_snapshot
        dirty_indices = sorted({prev.index_of(item) for item in interfaces if item in prev.ids})
        if not dirty_indices:
            return prev
        positions = self._world.interface_positions()
        dirty_arr = np.asarray(dirty_indices, dtype=np.intp)
        dirty_pos = positions[dirty_arr]
        geom_rows = pairwise_geometry(dirty_pos, positions, backend=self._backend)
        distance_m = prev.distance_m.copy()
        distance_m[dirty_arr, :] = geom_rows.distance_m
        distance_m[:, dirty_arr] = geom_rows.distance_m.T
        coupling_db = prev.coupling_db.copy()
        rx_gain_db = prev.rx_gain_db.copy()
        centers = np.asarray([item.center_freq_hz for item in all_ifaces], dtype=np.float64)
        bandwidths = np.asarray([item.bandwidth_hz for item in all_ifaces], dtype=np.float64)
        # Recompute TX/RX gains and synthetic loss for dirty rows & columns.
        row_gains = np.zeros((len(dirty_indices), size), dtype=np.float64)
        for local_i, global_i in enumerate(dirty_indices):
            iface = all_ifaces[global_i]
            if not isinstance(iface.antenna, IsotropicAntenna):
                row_gains[local_i, :] = iface.antenna.gain_db(
                    iface.pointing_az_deg,
                    iface.pointing_el_deg,
                    unit_vectors_rows(geom_rows.offsets_m[local_i]),
                )
        col_gains = np.zeros((size, len(dirty_indices)), dtype=np.float64)
        col_offsets = positions[None, dirty_arr, :] - positions[:, None, :]
        for global_i, iface in enumerate(all_ifaces):
            if not isinstance(iface.antenna, IsotropicAntenna):
                col_gains[global_i, :] = iface.antenna.gain_db(
                    iface.pointing_az_deg,
                    iface.pointing_el_deg,
                    unit_vectors_rows(col_offsets[global_i]),
                )
        row_loss = self._synthetic_loss_matrix(
            geom_rows.distance_m, centers[dirty_arr], receivers=all_ifaces
        )
        dirty_ifaces = [all_ifaces[idx] for idx in dirty_indices]
        col_loss = self._synthetic_loss_matrix(
            geom_rows.distance_m.T, centers, receivers=dirty_ifaces
        )
        coupling_db[dirty_arr, :] = row_gains - row_loss
        coupling_db[:, dirty_arr] = col_gains - col_loss
        rx_gain_db[:, dirty_arr] = row_gains.T
        rx_gain_db[dirty_arr, :] = col_gains.T
        band_rows = compute_band_overlap(
            centers[dirty_arr], bandwidths[dirty_arr], centers, bandwidths, backend=self._backend
        )
        low_hz = prev.low_hz.copy()
        high_hz = prev.high_hz.copy()
        low_hz[dirty_arr, :] = band_rows.low_hz
        low_hz[:, dirty_arr] = band_rows.low_hz.T
        high_hz[dirty_arr, :] = band_rows.high_hz
        high_hz[:, dirty_arr] = band_rows.high_hz.T
        tx_psd_dbm_hz = prev.tx_psd_dbm_hz.copy()
        noise_dbm = prev.noise_dbm.copy()
        for idx in dirty_indices:
            iface = all_ifaces[idx]
            tx_psd_dbm_hz[idx] = iface.tx_psd_dbm_hz
            noise_dbm[idx] = self.noise_dbm(iface.bandwidth_hz, iface.spec.noise_figure_db)
        node_index = {node_id: idx for idx, node_id in enumerate(sorted(self._world.nodes))}
        owners = np.asarray([node_index[item.node.node_id] for item in all_ifaces], dtype=np.intp)
        may_tx = np.asarray(
            [item.may_transmit and item.node.enabled for item in all_ifaces], dtype=np.bool_
        )
        can_rx = np.asarray(
            [item.can_receive and item.node.enabled for item in all_ifaces], dtype=np.bool_
        )
        candidate = prev.candidate.copy()
        candidate[dirty_arr, :] = (
            may_tx[dirty_arr, None]
            & can_rx[None, :]
            & (owners[dirty_arr, None] != owners[None, :])
            & band_rows.overlapping
        )
        candidate[:, dirty_arr] = (
            may_tx[:, None]
            & can_rx[None, dirty_arr]
            & (owners[:, None] != owners[None, dirty_arr])
            & band_rows.overlapping.T
        )
        snapshot = CouplingSnapshot(
            ids=prev.ids,
            tx_psd_dbm_hz=tx_psd_dbm_hz,
            noise_dbm=noise_dbm,
            coupling_db=coupling_db,
            rx_gain_db=np.ascontiguousarray(rx_gain_db),
            low_hz=low_hz,
            high_hz=high_hz,
            distance_m=distance_m,
            candidate=candidate,
        )
        self._last_snapshot = snapshot
        return snapshot

    def _overlay_ntn(
        self,
        loss_db: NDArrayF,
        gain_db: NDArrayF,
        interfaces: Sequence[InterfaceRuntime],
    ) -> tuple[NDArrayF, npt.NDArray[np.bool_]]:
        """Write the channel of TR 38.811 over the pairs between a satellite and the ground.

        ``loss_db[src, dst]`` takes the large-scale loss of the link at the source's frequency,
        ``gain_db[satellite, ground]`` the gain of the satellite's beam on transmit towards the
        ground node, and the returned receive gains those of its beams on receive. A satellite
        with the ground node below its horizon or outside its pattern has no link to it: the
        loss is infinite and the pair is returned as unreachable.
        """
        assert self._ntn is not None
        now = self._world.now
        satellites = [index for index, item in enumerate(interfaces) if is_satellite(item.node)]
        grounds = [index for index, item in enumerate(interfaces) if not is_satellite(item.node)]
        unreachable = np.zeros(loss_db.shape, dtype=np.bool_)
        # Precompute Earth-fixed positions once per unique satellite / ground node instead of
        # re-evaluating orbital kinematics 4x per (satellite, ground) interface pair.
        sat_states = {
            interfaces[idx].node.node_id: self._world.satellites.satellite_state(
                interfaces[idx].node.node_id, now
            )
            for idx in satellites
        }
        ground_positions = {
            interfaces[idx].node.node_id: self._world.satellites.ground_position_m(
                interfaces[idx].node.node_id, now
            )
            for idx in grounds
        }
        sat_rx_gains: list[tuple[int, int, float]] = []
        for row_s in satellites:
            satellite = interfaces[row_s]
            sat_state = sat_states[satellite.node.node_id]
            for column_g in grounds:
                ground = interfaces[column_g]
                loss_s_to_g, loss_g_to_s, tx_gain, rx_gain = self._ntn.coupling_pair_overlay(
                    ground,
                    satellite,
                    ground_positions[ground.node.node_id],
                    sat_state,
                )
                loss_db[row_s, column_g] = loss_s_to_g
                loss_db[column_g, row_s] = loss_g_to_s
                unreach_dl = not np.isfinite(loss_s_to_g)
                unreach_ul = not np.isfinite(loss_g_to_s)
                unreachable[row_s, column_g] = unreach_dl
                unreachable[column_g, row_s] = unreach_ul
                if not unreach_dl and tx_gain is not None:
                    gain_db[row_s, column_g] = tx_gain
                if not unreach_ul and rx_gain is not None:
                    sat_rx_gains.append((column_g, row_s, rx_gain))
        rx_gain_db = gain_db.T.copy()
        for column_g, row_s, rx_gain in sat_rx_gains:
            rx_gain_db[column_g, row_s] = rx_gain
        # Two satellites of a constellation that declares its Inter-Satellite Links have the free
        # space loss of TR 38.811 between them where they see each other, and no link where they
        # do not, whatever radios they speak with — the cut is by sight alone, and the pruning
        # rules judge the rest. The antenna the constellation gives an Inter-Satellite Link points
        # at the other end of its link, so a satellite hears its own peer through it: between the
        # two Radio Interfaces a declared link joins, that gain stands in place of the scenario's
        # antenna at the receiving end. A transmission is counted at its source with the antenna
        # the scenario mounts, for when it reaches a satellite it was not sent to — a neighbour's
        # link sending on to another — it leaves on that antenna and not on the one aimed at its
        # own peer; the wanted signal of a link is read with both gains, in
        # ``NtnLinks.inter_satellite_power_dbm``. Every other pair keeps the antennas the scenario
        # mounts, as a satellite's feeder radio reaching another satellite does.
        if self._declares_inter_satellite_links() and len(satellites) > 1:
            block = self._ntn.inter_satellite_loss_matrix(
                [interfaces[row] for row in satellites], now
            )
            loss_db[np.ix_(satellites, satellites)] = block
            unreachable[np.ix_(satellites, satellites)] = ~np.isfinite(block)
            for row, column in zip(*np.nonzero(np.isfinite(block)), strict=True):
                if self._is_inter_satellite(
                    interfaces[satellites[row]], interfaces[satellites[column]]
                ):
                    rx_gain_db[satellites[row], satellites[column]] = (
                        self._ntn.inter_satellite_antenna_gain_db()
                    )
        return np.ascontiguousarray(rx_gain_db), unreachable

    def pairs_without_loss_authority(
        self, snapshot: CouplingSnapshot
    ) -> tuple[tuple[str, str], ...]:
        """Co-channel ``(transmitter, receiver)`` pairs whose coupling loss has no authority."""
        missing = snapshot.candidate & ~np.isfinite(snapshot.coupling_db)
        return tuple((snapshot.ids[src], snapshot.ids[dst]) for src, dst in np.argwhere(missing))

    # -- internals ------------------------------------------------------------

    def _synthetic_loss_matrix(
        self,
        distance_m: NDArrayF,
        centers_hz: NDArrayF,
        *,
        receivers: Sequence[InterfaceRuntime] | None = None,
    ) -> NDArrayF:
        base_model: PropagationModel | None
        if isinstance(self._propagation, PassthroughPropagation):
            base_model = (
                self._propagation.coupling
                if self._propagation.coupling is not None
                else self._fallback_propagation
            )
        else:
            base_model = self._propagation
        if base_model is None:
            result = np.full(distance_m.shape, np.nan, dtype=np.float64)
        else:
            result = np.asarray(
                base_model.path_loss_db(distance_m, centers_hz[:, None]), dtype=np.float64
            )
        if receivers is not None and self._interface_propagations:
            for col, receiver in enumerate(receivers):
                override = self._interface_propagations.get(receiver.target_id)
                if override is not None:
                    result[:, col] = np.asarray(
                        override.path_loss_db(distance_m[:, col], centers_hz), dtype=np.float64
                    )
        # Apply geometry-dependent extra loss for M4 opt-in primitives (prop.terrain_dem.v1,
        # prop.ntn_rain.v1) across all pairs when active.
        if (
            receivers is not None
            and len(receivers) == distance_m.shape[1]
            and len(self._world.interfaces) == distance_m.shape[0]
            and (
                isinstance(base_model, (TerrainDemParams, NtnRainParams))
                or any(
                    isinstance(m, (TerrainDemParams, NtnRainParams))
                    for m in self._interface_propagations.values()
                )
            )
        ):
            at_s = self._world.now
            sources = self._world.interfaces
            for row, src in enumerate(sources):
                for col, dst in enumerate(receivers):
                    if src.node.node_id == dst.node.node_id:
                        continue
                    model = self._effective_propagation(dst)
                    extra = self._geometry_extra_loss_db(model, src, dst, at_s)
                    if extra != 0.0:
                        result[row, col] += extra
        return result

    def _geometry_extra_loss_db(
        self,
        model: PropagationModel | None,
        src: InterfaceRuntime,
        dst: InterfaceRuntime,
        at_s: float,
    ) -> float:
        """Additional path loss (dB) from ``prop.terrain_dem.v1`` or ``prop.ntn_rain.v1``."""
        if isinstance(model, TerrainDemParams):
            tx_pos = src.node.position_at(at_s)
            rx_pos = dst.node.position_at(at_s)
            if math.hypot(float(rx_pos[0] - tx_pos[0]), float(rx_pos[1] - tx_pos[1])) <= 1e-6:
                return 0.0
            try:
                return float(model.los_loss(tx_pos, rx_pos, src.center_freq_hz).diffraction_loss_db)
            except ValueError:
                return 0.0
        if isinstance(model, NtnRainParams):
            if model.rain_rate_mm_h <= 0.0:
                return 0.0
            freq_ghz = src.center_freq_hz / 1e9
            if not 1.0 <= freq_ghz <= 100.0:
                return 0.0
            if is_satellite(src.node) != is_satellite(dst.node):
                ground, satellite = (dst, src) if is_satellite(src.node) else (src, dst)
                sat_pos = self._world.satellites.satellite_state(
                    satellite.node.node_id, at_s
                ).position_m
                gnd_pos = self._world.satellites.ground_position_m(ground.node.node_id, at_s)
                offset = sat_pos - gnd_pos
                slant = float(np.linalg.norm(offset))
                if slant <= 0.0:
                    return 0.0
                up = gnd_pos / float(np.linalg.norm(gnd_pos))
                el_deg = math.degrees(
                    math.asin(float(np.clip(float(offset @ up) / slant, -1.0, 1.0)))
                )
            else:
                tx_pos = src.node.position_at(at_s)
                rx_pos = dst.node.position_at(at_s)
                delta = rx_pos - tx_pos
                horiz = math.hypot(float(delta[0]), float(delta[1]))
                vert = abs(float(delta[2]))
                el_deg = math.degrees(math.atan2(vert, horiz)) if horiz > 0.0 else 90.0
            if el_deg <= 0.0:
                return 0.0
            return float(model.attenuation_db(freq_ghz, max(el_deg, 1.0)).attenuation_db)
        return 0.0

    def _apply_transparent_uplink_interference(
        self,
        base: WantedChannel,
        legs: tuple[RadioLeg, RadioLeg],
        at_s: float,
    ) -> WantedChannel:
        """Fold active co-channel uplink interference at the transparent satellite into noise."""
        uplink = legs[0]
        sat_rx = uplink.receiver
        uplink_tx = uplink.transmitter
        if base.noise_dbm is None or base.rx_power_dbm is None:
            return base
        # Sum linear interference power from any other active transmitter coupled into sat_rx.
        i_ul_linear = 0.0
        for active_tx in self._world.active:
            if active_tx.src is uplink_tx or active_tx.src.node is sat_rx.node:
                continue
            edge = self._world.coupling.edge(active_tx.src.target_id, sat_rx.target_id)
            if edge is None or edge.overlap_hz <= 0.0:
                continue
            i_ul_linear += physics.db_to_linear(
                active_tx.src.tx_psd_dbm_hz
                + edge.coupling_db
                + edge.rx_gain_db
                + 10.0 * math.log10(edge.overlap_hz)
            )
        if i_ul_linear <= 0.0:
            return base
        # Uplink signal power at satellite; fold uplink I/S into effective end-to-end noise floor.
        s_ul_dbm = self.synthetic_rx_power_dbm(uplink_tx, sat_rx, at_s)
        s_ul_linear = physics.db_to_linear(s_ul_dbm)
        if s_ul_linear <= 0.0:
            return base
        s_dl_linear = physics.db_to_linear(base.rx_power_dbm)
        n_dl_linear = physics.db_to_linear(base.noise_dbm)
        # 1/SINR_e2e = (N_dl / S_dl) + (I_ul / S_ul)  =>  N_eff = N_dl + S_dl * (I_ul / S_ul)
        n_eff_linear = n_dl_linear + s_dl_linear * (i_ul_linear / s_ul_linear)
        return WantedChannel(
            mode=base.mode,
            thermal_noise_dbm=base.thermal_noise_dbm,
            rx_power_dbm=base.rx_power_dbm,
            noise_dbm=linear_to_db(n_eff_linear),
        )

    def _fading_matrix(
        self,
        sources: Sequence[InterfaceRuntime],
        receivers: Sequence[InterfaceRuntime],
        at_s: float,
    ) -> NDArrayF:
        """Fast-fading loss in dB of every ``(source, receiver)`` pair; zeros without fading."""
        model = self._propagation
        if not isinstance(model, DopplerFastFadingPropagation):
            return np.zeros((len(sources), len(receivers)), dtype=np.float64)
        tables = np.empty((len(sources), len(receivers), FADING_PATHS), dtype=np.complex128)
        for row, source in enumerate(sources):
            for column, receiver in enumerate(receivers):
                tables[row, column] = self._phasor_table(source, receiver)
        source_speed = np.asarray(
            [item.node.velocity_at(at_s) for item in sources], dtype=np.float64
        )
        receiver_speed = np.asarray(
            [item.node.velocity_at(at_s) for item in receivers], dtype=np.float64
        )
        closing = np.linalg.norm(source_speed[:, None, :] - receiver_speed[None, :, :], axis=-1)
        centers = np.asarray([item.center_freq_hz for item in sources], dtype=np.float64)
        fading = model.fading_db(tables, physics.doppler_shift_hz(closing, centers[:, None]), at_s)
        return np.asarray(fading, dtype=np.float64)

    def _overlay_traced_losses(
        self,
        loss_db: NDArrayF,
        sources: Sequence[InterfaceRuntime],
        receivers: Sequence[InterfaceRuntime],
    ) -> None:
        """Put the traced loss of every covered pair of ``sources x receivers`` in place of the
        synthetic one."""
        rows_of = {item.target_id: index for index, item in enumerate(sources)}
        columns_of = {item.target_id: index for index, item in enumerate(receivers)}
        for store in self._trace_stores:
            for key in store.link_keys:
                loss = store.loss_at(key, self._world.now)
                if loss is None:
                    continue
                rows = [
                    rows_of[item.target_id]
                    for item in self._world.interface_indices(key[0], key[1])
                    if item.target_id in rows_of
                ]
                columns = [
                    columns_of[item.target_id]
                    for item in self._world.interface_indices(key[2], key[3])
                    if item.target_id in columns_of
                ]
                if rows and columns:
                    loss_db[np.ix_(rows, columns)] = loss

    def _phasor_table(
        self, src: InterfaceRuntime, dst: InterfaceRuntime
    ) -> npt.NDArray[np.complex128]:
        """The fading phasors of the directed link ``src -> dst``, derived from the run's seed."""
        key = (src.target_id, dst.target_id)
        table = self._phasors.get(key)
        if table is None:
            table = fading_phasors(self._world.seed, *key)
            self._phasors[key] = table
        return table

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
        """Loss of the environment's or receiver interface's synthetic model (``nan`` if none)."""
        if self._is_ntn_link(src, dst):
            assert self._ntn is not None
            if self._is_inter_satellite(src, dst):
                return self._ntn.inter_satellite_loss_db(src, dst, at_s)
            ground, satellite = (dst, src) if is_satellite(src.node) else (src, dst)
            return self._ntn.loss_db(ground, satellite, at_s, frequency_hz=src.center_freq_hz)
        model = self._effective_propagation(dst)
        if model is None:
            return float("nan")
        loss = float(
            np.asarray(
                model.path_loss_db(self._world.distance_m(src, dst, at_s), src.center_freq_hz),
                dtype=np.float64,
            )
        )
        if isinstance(model, DopplerFastFadingPropagation):
            # The fast fading of a wanted link is taken at the instant asked for.
            loss += float(
                model.fading_db(
                    self._phasor_table(src, dst),
                    self.relative_doppler_hz(src, dst, at_s),
                    at_s,
                )
            )
        else:
            loss += self._geometry_extra_loss_db(model, src, dst, at_s)
        return loss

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

    def _lossless_path_channel(self, legs: tuple[RadioLeg, RadioLeg], at_s: float) -> WantedChannel:
        """The wanted channel of a ``Transparent Payload`` under a propagation model other than
        the channel of TR 38.811: the two losses of the path and the gains of the antennas the
        scenario mounts, the satellite adding nothing of its own."""
        first, second = legs
        source, receiver = first.transmitter, second.receiver
        power_dbm = source.tx_power_dbm
        for leg in legs:
            tx_gain_db, rx_gain_db = self._world.gains(leg.transmitter, leg.receiver, at_s)
            loss_db = self._synthetic_loss(leg.transmitter, leg.receiver, at_s)
            power_dbm += tx_gain_db - loss_db + rx_gain_db
            power_dbm += in_band_db(leg.transmitter, leg.receiver)
        return WantedChannel(
            ChannelAuthorityMode.PHYSICAL_MODEL,
            receiver.noise_dbm,
            rx_power_dbm=float(power_dbm),
            noise_dbm=receiver.noise_dbm,
        )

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
    unbacked_physical = [
        interface.target_id
        for interface in world.interfaces
        if interface.channel_mode is ChannelAuthorityMode.PHYSICAL_MODEL
        and interface.can_receive
        and not authority.has_synthetic_authority_for(interface)
    ]
    if unbacked_physical:
        raise ChannelAuthorityConflictError(
            "Radio Interfaces using ChannelAuthorityMode PHYSICAL_MODEL need a synthetic"
            " environment propagation model, but the scenario's is passthrough",
            details={"interfaces": unbacked_physical},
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
