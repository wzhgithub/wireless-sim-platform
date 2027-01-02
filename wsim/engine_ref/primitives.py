"""The ``Engine Primitive`` implementations of the reference engine.

Every primitive is an immutable value built from one ``ModelSpecRef`` by :func:`build_model`.
Primitives hold parameters only; mutable runtime state (frequency, power, pointing, slot table)
lives on the Radio Interface of the simulation world and is changed exclusively through
``Control Knob`` commits.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import numpy as np
import numpy.typing as npt

from wsim.contracts import (
    CapabilityMismatchError,
    ModelSpecRef,
    PrimitiveCategory,
    SchemaValidationError,
)
from wsim.contracts.constellation import OrbitalShell
from wsim.engine_ref import military_ew, ntn_rain, physics, terrain_dem
from wsim.engine_ref.capability import (
    CONTROL_FRAME_DURATION_S,
    DEFAULT_FADING_EXPONENT,
    DEFAULT_WAYPOINT_SPEED_MPS,
    EW_PROFILE_PRIMITIVE,
    EW_PROFILES,
    NTN_DEFAULT_ENVIRONMENT,
    NTN_ENVIRONMENTS,
    NTN_PROPAGATION,
    NTN_RAIN_PRIMITIVE,
    ON_OFF_TRAFFIC,
    ORBIT_MOBILITY,
    PRB_SCHEDULERS,
    RANDOM_WAYPOINT_MOBILITY,
    TERRAIN_DEM_PRIMITIVE,
    TRAJECTORY_MOBILITY,
    UL_GRANT_MAC,
    UL_GRANT_SCHEDULERS,
)
from wsim.engine_ref.ir_readers import AntennaGainGrid
from wsim.engine_ref.ntn_rain import RainAttenuationResult
from wsim.engine_ref.ntn_timing import NTN_TIMING, TimingParams, parse_timing
from wsim.engine_ref.orbits import (
    SatelliteState,
    j2_satellite_state,
    local_axes,
    satellite_state,
    to_local_frame,
)
from wsim.engine_ref.terrain_dem import DemGrid, TerrainLosResult

NDArrayF = npt.NDArray[np.float64]

#: The only primitive version this engine build implements.
PRIMITIVE_VERSION = "1.0.0"

# --- MAC ----------------------------------------------------------------------

TDMA_FRAME_S = 0.05
TDMA_SLOTS_PER_FRAME = 10
MAX_TX_ATTEMPTS = 4
CSMA_SLOT_S = 50e-6
CSMA_CONTENTION_WINDOW_SLOTS = 15
CSMA_CCA_I_OVER_N_DB = 0.0
#: Longest a CSMA interface waits before sensing the channel again while it stays busy.
CSMA_MAX_BACKOFF_S = 0.01


@dataclass(frozen=True)
class TdmaParams:
    """``mac.tdma.v1``: a slotted frame; the interface transmits inside its TX slots only."""

    frame_duration_s: float = TDMA_FRAME_S
    slots_per_frame: int = TDMA_SLOTS_PER_FRAME
    tx_slots: tuple[int, ...] | None = None  # None: assigned automatically at build time
    max_tx_attempts: int = MAX_TX_ATTEMPTS
    #: The timing of the radio interface of Release 17 the interface declares under ``ntn_timing``,
    #: or ``None`` when it declares none (ADR-0015, "The timing of the radio interface").
    timing: TimingParams | None = None
    harq_combining: Literal["none", "chase", "ir"] = "none"
    max_queue_packets: int | None = None
    eesm_beta_profile: Literal["legacy_unity", "nr_3gpp"] = "legacy_unity"
    use_nr_mcs_table: bool = False

    @property
    def slot_duration_s(self) -> float:
        return self.frame_duration_s / self.slots_per_frame


@dataclass(frozen=True)
class CsmaParams:
    """``mac.csma.v1``: carrier sense with a random backoff, then transmit."""

    slot_s: float = CSMA_SLOT_S
    contention_window_slots: int = CSMA_CONTENTION_WINDOW_SLOTS
    cca_threshold_i_over_n_db: float = CSMA_CCA_I_OVER_N_DB
    max_tx_attempts: int = MAX_TX_ATTEMPTS
    max_backoff_s: float = CSMA_MAX_BACKOFF_S
    enable_beb: bool = False
    cw_max_slots: int = 1024
    harq_combining: Literal["none", "chase", "ir"] = "none"
    max_queue_packets: int | None = None
    eesm_beta_profile: Literal["legacy_unity", "nr_3gpp"] = "legacy_unity"
    use_nr_mcs_table: bool = False


#: Defaults of ``mac.prb_ofdma.v1``: a 1 ms slot of 50 Physical Resource Blocks.
PRB_SLOT_S = 0.001
PRB_TOTAL_PRBS = 50
PF_SCHEDULER = "pf"
#: Shortest slot ``mac.prb_ofdma.v1`` accepts. A shorter one schedules more events per second of
#: virtual time than a run can carry.
PRB_MIN_SLOT_S = 1e-4


@dataclass(frozen=True)
class PrbOfdmaParams:
    """``mac.prb_ofdma.v1``: one slot at a time, each divided into ``total_prbs`` blocks.

    At the start of every slot the interface divides the slot's blocks among the links that have
    packets waiting, in the order ``scheduler`` puts them: ``rr`` in turn, ``pf`` by proportional
    fairness, ``priority`` with the nodes of ``priority_node_ids`` first. A frame, at whose
    boundary ``mac.prb_scheduler`` takes effect, is the control frame cut down to whole slots.
    """

    slot_duration_s: float = PRB_SLOT_S
    total_prbs: int = PRB_TOTAL_PRBS
    scheduler: str = PF_SCHEDULER
    priority_node_ids: tuple[str, ...] = ()
    max_tx_attempts: int = MAX_TX_ATTEMPTS
    #: The timing of the radio interface of Release 17 the interface declares under ``ntn_timing``,
    #: or ``None`` when it declares none (ADR-0015, "The timing of the radio interface").
    timing: TimingParams | None = None
    ofdma_mode: Literal["tdma_legacy", "subband_concurrent"] = "tdma_legacy"
    harq_combining: Literal["none", "chase", "ir"] = "none"
    max_queue_packets: int | None = None
    eesm_beta_profile: Literal["legacy_unity", "nr_3gpp"] = "legacy_unity"
    use_nr_mcs_table: bool = False

    def __post_init__(self) -> None:
        _checked(self.slot_duration_s, "slot_duration_s", at_least=PRB_MIN_SLOT_S)
        if self.total_prbs < 1:
            raise _refusal("total_prbs", self.total_prbs, "must be at least 1")
        if self.max_tx_attempts < 1:
            raise _refusal("max_tx_attempts", self.max_tx_attempts, "must be at least 1")
        if self.scheduler not in PRB_SCHEDULERS:
            raise CapabilityMismatchError(
                f"mac.prb_ofdma.v1 names an unknown scheduler '{self.scheduler}'; the engine"
                f" schedules with {', '.join(PRB_SCHEDULERS)}",
                details={"scheduler": self.scheduler, "known_schedulers": list(PRB_SCHEDULERS)},
            )

    @property
    def frame_duration_s(self) -> float:
        """The control frame in whole slots: ten 1 ms slots at the default slot length."""
        slots = max(1, int(CONTROL_FRAME_DURATION_S / self.slot_duration_s + 1e-9))
        return slots * self.slot_duration_s


#: Defaults of ``mac.ul_grant.v1``: a 1 ms slot of 50 Physical Resource Blocks, granted in turn.
UL_GRANT_SLOT_S = 0.001
UL_GRANT_TOTAL_PRBS = 50
UL_GRANT_SCHEDULER = "rr"


def orders_of(params: Any) -> tuple[str, ...] | None:
    """The orders a MAC schedules its slots by, by name; ``None`` for a MAC that schedules no
    slots of blocks."""
    if isinstance(params, PrbOfdmaParams):
        return PRB_SCHEDULERS
    if isinstance(params, UlGrantParams):
        return UL_GRANT_SCHEDULERS
    return None


@dataclass(frozen=True)
class UlGrantParams:
    """``mac.ul_grant.v1``: an uplink the station grants, slot by slot.

    A ``Base Station`` that mounts it divides each slot of ``slot_duration_s`` into
    ``total_prbs`` blocks and grants them to the terminals attached to it that have something to
    send, in the order ``scheduler`` puts them: ``rr`` in turn, each terminal as often as every
    other, or ``pf`` by proportional fairness. Its slots open at ``slot_offset_s`` and then once
    every slot. A terminal that mounts it puts nothing on the uplink without a grant, and keeps
    no slot of its own: the station's parameters are the cell's, and the terminal's are read only
    for ``max_tx_attempts``. A frame, at whose boundary ``mac.prb_scheduler`` takes effect, is the
    control frame cut down to whole slots.
    """

    slot_duration_s: float = UL_GRANT_SLOT_S
    total_prbs: int = UL_GRANT_TOTAL_PRBS
    scheduler: str = UL_GRANT_SCHEDULER
    max_tx_attempts: int = MAX_TX_ATTEMPTS
    slot_offset_s: float = 0.0
    harq_combining: Literal["none", "chase", "ir"] = "none"
    max_queue_packets: int | None = None
    eesm_beta_profile: Literal["legacy_unity", "nr_3gpp"] = "legacy_unity"
    use_nr_mcs_table: bool = False

    def __post_init__(self) -> None:
        _checked(self.slot_duration_s, "slot_duration_s", at_least=PRB_MIN_SLOT_S)
        if not 0.0 <= self.slot_offset_s < self.slot_duration_s:
            raise _refusal(
                "slot_offset_s", self.slot_offset_s, "must lie within the slot it offsets"
            )
        if self.total_prbs < 1:
            raise _refusal("total_prbs", self.total_prbs, "must be at least 1")
        if self.max_tx_attempts < 1:
            raise _refusal("max_tx_attempts", self.max_tx_attempts, "must be at least 1")
        if self.scheduler not in UL_GRANT_SCHEDULERS:
            raise CapabilityMismatchError(
                f"mac.ul_grant.v1 names an unknown scheduler '{self.scheduler}'; a station grants"
                f" its uplink by {', '.join(UL_GRANT_SCHEDULERS)}",
                details={
                    "scheduler": self.scheduler,
                    "known_schedulers": list(UL_GRANT_SCHEDULERS),
                },
            )

    @property
    def frame_duration_s(self) -> float:
        """The control frame in whole slots: ten 1 ms slots at the default slot length."""
        slots = max(1, int(CONTROL_FRAME_DURATION_S / self.slot_duration_s + 1e-9))
        return slots * self.slot_duration_s


#: A MAC that schedules slots of blocks: the slot, its blocks and the order it grants in are
#: read alike from both.
SlotParams = PrbOfdmaParams | UlGrantParams


@dataclass(frozen=True)
class TxOnlyParams:
    """``mac.tx_only.v1``: the interface transmits and never receives (a JAMMER's MAC)."""


# --- Propagation ---------------------------------------------------------------


@dataclass(frozen=True)
class FreeSpacePropagation:
    """``prop.free_space.v1``: Friis loss, optional ACIR."""

    acir_db: float | None = None

    def path_loss_db(self, distance_m: npt.ArrayLike, frequency_hz: npt.ArrayLike) -> Any:
        return physics.free_space_path_loss_db(distance_m, frequency_hz)


@dataclass(frozen=True)
class LogDistancePropagation:
    """``prop.log_distance.v1``: ``PL(d0) + 10·n·log10(d/d0)``."""

    exponent: float = 3.0
    reference_distance_m: float = 1.0
    reference_loss_db: float | None = None
    acir_db: float | None = None

    def path_loss_db(self, distance_m: npt.ArrayLike, frequency_hz: npt.ArrayLike) -> Any:
        return physics.log_distance_path_loss_db(
            distance_m,
            frequency_hz,
            exponent=self.exponent,
            reference_distance_m=self.reference_distance_m,
            reference_loss_db=self.reference_loss_db,
        )


@dataclass(frozen=True)
class DopplerFastFadingPropagation:
    """``prop.doppler_fast_fading.v1``: log-distance loss under fast fading.

    The large-scale loss is that of ``prop.log_distance.v1`` and is what interference coupling
    is pruned on. On top of it the wanted signal of a link fades: its scattering paths turn at
    the Doppler frequencies of the link's relative speed, so a faster link fades faster.
    """

    exponent: float = DEFAULT_FADING_EXPONENT
    reference_distance_m: float = 1.0
    reference_loss_db: float | None = None
    k_factor_db: float = 6.0
    coherence_scale: float = 1.0
    acir_db: float | None = None

    def __post_init__(self) -> None:
        # JSON Schema counts NaN and infinity as numbers, so a range in the schema is not enough:
        # the model checks its own parameters, whatever way they reach it.
        _checked(self.exponent, "exponent", at_least=1.0, at_most=6.0)
        _checked(self.reference_distance_m, "reference_distance_m", above=0.0)
        if self.reference_loss_db is not None:
            _checked(self.reference_loss_db, "reference_loss_db")
        _checked(self.k_factor_db, "k_factor_db")
        _checked(self.coherence_scale, "coherence_scale", above=0.0)

    def path_loss_db(self, distance_m: npt.ArrayLike, frequency_hz: npt.ArrayLike) -> Any:
        return physics.log_distance_path_loss_db(
            distance_m,
            frequency_hz,
            exponent=self.exponent,
            reference_distance_m=self.reference_distance_m,
            reference_loss_db=self.reference_loss_db,
        )

    def doppler_shift_hz(
        self, relative_speed_mps: npt.ArrayLike, frequency_hz: npt.ArrayLike
    ) -> Any:
        """Maximum Doppler shift of a link whose ends approach at ``relative_speed_mps``."""
        return physics.doppler_shift_hz(relative_speed_mps, frequency_hz) / self.coherence_scale

    def fading_db(
        self, phasors: npt.ArrayLike, doppler_hz: npt.ArrayLike, sim_time_s: npt.ArrayLike
    ) -> Any:
        """Loss in dB of the fast fading of links with the phasor tables ``phasors``."""
        return physics.rician_fading_db(
            phasors,
            np.asarray(doppler_hz, dtype=np.float64) / self.coherence_scale,
            self.k_factor_db,
            sim_time_s,
        )


@dataclass(frozen=True)
class PassthroughPropagation:
    """``prop.passthrough.v1``: no synthetic loss on a wanted link.

    ``coupling`` is the log-distance model used for interference coupling between pairs the
    channel trace does not cover. It is ``None`` unless the scenario declares
    ``interference_coupling_exponent``, in which case such pairs have no loss authority.
    """

    coupling: LogDistancePropagation | None = None

    def path_loss_db(self, distance_m: npt.ArrayLike, frequency_hz: npt.ArrayLike) -> Any:
        shape = np.broadcast_shapes(np.shape(distance_m), np.shape(frequency_hz))
        return np.zeros(shape, dtype=np.float64)


@dataclass(frozen=True)
class NtnPropagation:
    """``prop.ntn_38_811.v1``: the channel of TR 38.811 between a satellite and the ground.

    A link with a ``Satellite Node`` at one end takes the loss of the report — the free space loss
    at the slant range, the shadowing and the clutter of its state of line of sight, and the
    attenuation of the gases; the rain and the scintillations where the scenario switches them on
    — and the satellite's antenna gives the gain of the beam that serves the ground node. The
    band, the antenna and the count of beams are those the constellation's preset names for the
    link; the engine reads them, with the geometry, in :mod:`wsim.engine_ref.ntn_link`.

    A link between two nodes on the ground keeps a log-distance model, with the parameters named
    ``terrestrial_*`` here: a scenario with the park's own stations on as well as the satellites
    has both.

    Nothing here judges a packet and nothing is drawn: the state of line of sight and the shadowing
    are drawn per link from a ``DeterministicRng`` of the run, by the engine.
    """

    environment: str = NTN_DEFAULT_ENVIRONMENT
    rain_rate_mm_h: float = 0.0
    scintillation: bool = False
    terrestrial_exponent: float = 3.0
    terrestrial_reference_distance_m: float = 1.0
    terrestrial_reference_loss_db: float | None = None
    acir_db: float | None = None
    handover_interruption_s: float = 0.0
    forward_uplink_interference: bool = False

    def __post_init__(self) -> None:
        if self.environment not in NTN_ENVIRONMENTS:
            raise _refusal(
                "environment", self.environment, f"must be one of {', '.join(NTN_ENVIRONMENTS)}"
            )
        _checked(self.rain_rate_mm_h, "rain_rate_mm_h", at_least=0.0)
        if not isinstance(self.scintillation, bool):
            raise _refusal("scintillation", self.scintillation, "must be true or false")
        _checked(self.terrestrial_exponent, "terrestrial_exponent", at_least=1.0, at_most=6.0)
        _checked(
            self.terrestrial_reference_distance_m, "terrestrial_reference_distance_m", above=0.0
        )
        if self.terrestrial_reference_loss_db is not None:
            _checked(self.terrestrial_reference_loss_db, "terrestrial_reference_loss_db")

    @property
    def terrestrial(self) -> LogDistancePropagation:
        """The model of a link between two nodes on the ground."""
        return LogDistancePropagation(
            exponent=self.terrestrial_exponent,
            reference_distance_m=self.terrestrial_reference_distance_m,
            reference_loss_db=self.terrestrial_reference_loss_db,
        )

    def path_loss_db(self, distance_m: npt.ArrayLike, frequency_hz: npt.ArrayLike) -> Any:
        """The loss of a link between two nodes on the ground; a link with a satellite at an end
        is read from the geometry by :mod:`wsim.engine_ref.ntn_link` instead."""
        return self.terrestrial.path_loss_db(distance_m, frequency_hz)


@dataclass(frozen=True)
class NtnRainParams:
    """``prop.ntn_rain.v1``: the rain on a slant path between a station on the ground and a
    satellite, by ITU-R P.838-3 and the reduction factor of ITU-R P.618
    (:mod:`wsim.engine_ref.ntn_rain`).

    The parameters are those the attenuation is read from: the rain rate exceeded 0.01 percent of
    the time where the station stands, the height of the rain above the ground and the station's
    own height, and the tilt of the polarisation. The clear sky is the default, as it is in the
    channel of TR 38.811. The attenuation is read for a frequency and an elevation with
    :meth:`attenuation_db`; nothing is drawn and no clock is read.

    This is opt-in (M4-T05). It carries parameters and is not the channel of a link: it is built
    by :func:`build_ntn_rain`, and :func:`build_propagation` refuses it.
    """

    rain_rate_mm_h: float = 0.0
    rain_height_km: float = 3.0
    station_height_km: float = 0.0
    polarization_tilt_deg: float = 45.0

    def __post_init__(self) -> None:
        # JSON Schema counts NaN and infinity as numbers, so a range in the schema is not enough:
        # the model checks its own parameters, whatever way they reach it.
        _checked(self.rain_rate_mm_h, "rain_rate_mm_h", at_least=0.0, at_most=500.0)
        _checked(self.rain_height_km, "rain_height_km", at_least=0.0)
        _checked(self.station_height_km, "station_height_km", at_least=0.0)
        _checked(self.polarization_tilt_deg, "polarization_tilt_deg")

    def attenuation_db(self, freq_ghz: float, elevation_deg: float) -> RainAttenuationResult:
        """The attenuation of rain on the slant path a station sees a satellite at from
        ``elevation_deg`` for a signal at ``freq_ghz``: how hard the rain attenuates over a
        kilometre, the length of path the attenuation counts over, and what the two come to, as
        :func:`wsim.engine_ref.ntn_rain.rain_attenuation_db` reads them with these parameters."""
        return ntn_rain.rain_attenuation_db(
            freq_ghz,
            self.rain_rate_mm_h,
            elevation_deg,
            rain_height_km=self.rain_height_km,
            station_height_km=self.station_height_km,
            polarization_tilt_deg=self.polarization_tilt_deg,
        )

    def path_loss_db(self, distance_m: npt.ArrayLike, frequency_hz: npt.ArrayLike) -> Any:
        """Free-space baseline; slant-path rain attenuation is added per link geometry."""
        return physics.free_space_path_loss_db(distance_m, frequency_hz)


@dataclass(frozen=True)
class TerrainDemParams:
    """``prop.terrain_dem.v1``: a digital elevation model, and how a path over it is read
    (:mod:`wsim.engine_ref.terrain_dem`).

    ``grid`` holds the height of the ground at the samples of a square grid, and cannot be changed.
    A line of sight is followed over it at ``num_samples`` evenly spaced interior points and at
    every interior point where it crosses a line of the grid, each reading lifted by the bulge of
    an Earth ``k_factor`` times as effective as its radius (:meth:`los_loss`). Nothing is drawn and
    no clock is read.

    This is opt-in (M4-T05). It carries parameters and is not the channel of a link: it is built
    by :func:`build_terrain_dem`, and :func:`build_propagation` refuses it.
    """

    grid: DemGrid
    k_factor: float = 4.0 / 3.0
    num_samples: int = 64

    def __post_init__(self) -> None:
        if not isinstance(self.grid, DemGrid):
            raise _refusal("dem", type(self.grid).__name__, "must hold a digital elevation model")
        _checked(self.k_factor, "k_factor", above=0.0)
        if isinstance(self.num_samples, bool) or not isinstance(self.num_samples, int):
            raise _refusal("num_samples", self.num_samples, "must be a whole number")
        if self.num_samples < 2:
            raise _refusal("num_samples", self.num_samples, "must be at least 2")

    def los_loss(
        self, tx_pos_m: npt.ArrayLike, rx_pos_m: npt.ArrayLike, freq_hz: float
    ) -> TerrainLosResult:
        """What the ground does to the line of sight from ``tx_pos_m`` to ``rx_pos_m`` — each the
        place of an antenna over the grid and its height in metres — for a signal at ``freq_hz``:
        whether the two see each other, the greatest height of the ground above the line, and the
        loss over the worst intrusion, as :func:`wsim.engine_ref.terrain_dem.terrain_los_loss`
        reads them with these parameters."""
        return terrain_dem.terrain_los_loss(
            self.grid,
            tx_pos_m,
            rx_pos_m,
            freq_hz,
            num_samples=self.num_samples,
            k_factor=self.k_factor,
        )

    def path_loss_db(self, distance_m: npt.ArrayLike, frequency_hz: npt.ArrayLike) -> Any:
        """Free-space baseline; ITU-R P.526 knife-edge diffraction is added per link geometry."""
        return physics.free_space_path_loss_db(distance_m, frequency_hz)


PropagationModel = (
    FreeSpacePropagation
    | LogDistancePropagation
    | PassthroughPropagation
    | DopplerFastFadingPropagation
    | NtnPropagation
    | NtnRainParams
    | TerrainDemParams
)


# --- Antenna -------------------------------------------------------------------


class AntennaModel(Protocol):
    """Gain pattern of one antenna; pointing is supplied by the Radio Interface at call time."""

    def gain_db(
        self, pointing_az_deg: float, pointing_el_deg: float, directions: npt.ArrayLike
    ) -> NDArrayF: ...


@dataclass(frozen=True)
class IsotropicAntenna(AntennaModel):
    """``ant.isotropic.v1``: 0 dB in every direction."""

    def gain_db(
        self, pointing_az_deg: float, pointing_el_deg: float, directions: npt.ArrayLike
    ) -> NDArrayF:
        vectors = np.asarray(directions, dtype=np.float64)
        return np.zeros(vectors.shape[:-1], dtype=np.float64)


@dataclass(frozen=True)
class ParabolicAntenna(AntennaModel):
    """``ant.directional.v1`` with its built-in pattern (no gain grid bound)."""

    max_gain_db: float = 18.0
    beamwidth_3db_deg: float = 65.0
    front_to_back_db: float = 20.0

    def gain_db(
        self, pointing_az_deg: float, pointing_el_deg: float, directions: npt.ArrayLike
    ) -> NDArrayF:
        theta, _ = physics.local_angles(directions, pointing_az_deg, pointing_el_deg)
        return np.asarray(
            physics.parabolic_gain_db(
                theta,
                max_gain_db=self.max_gain_db,
                beamwidth_3db_deg=self.beamwidth_3db_deg,
                front_to_back_db=self.front_to_back_db,
            ),
            dtype=np.float64,
        )


@dataclass(frozen=True)
class GridAntenna(AntennaModel):
    """``ant.directional.v1`` reading an ``ANTENNA_GAIN_GRID`` Materialized IR."""

    grid: AntennaGainGrid
    ir_id: str

    def gain_db(
        self, pointing_az_deg: float, pointing_el_deg: float, directions: npt.ArrayLike
    ) -> NDArrayF:
        theta, phi = physics.local_angles(directions, pointing_az_deg, pointing_el_deg)
        return self.grid.gain(theta, phi)


# --- Mobility ------------------------------------------------------------------


def _zero_velocity() -> NDArrayF:
    return np.zeros(3, dtype=np.float64)


@dataclass(frozen=True)
class StaticMobility:
    """``mob.static.v1``."""

    def position_m(self, origin_m: NDArrayF, sim_time_s: float) -> NDArrayF:
        return origin_m

    def velocity_at(self, origin_m: NDArrayF, sim_time_s: float) -> NDArrayF:
        return _zero_velocity()


@dataclass(frozen=True)
class LinearMobility:
    """``mob.linear.v1``: uniform rectilinear motion from the node's position."""

    velocity_mps: NDArrayF

    def position_m(self, origin_m: NDArrayF, sim_time_s: float) -> NDArrayF:
        return origin_m + self.velocity_mps * sim_time_s

    def velocity_at(self, origin_m: NDArrayF, sim_time_s: float) -> NDArrayF:
        return self.velocity_mps


@dataclass(frozen=True)
class WaypointMobility:
    """``mob.waypoints.v1``: a route through corners, travelled at a constant speed.

    The corners are offsets in metres from the node's position, which is where the route starts.
    The node stands at each corner for ``dwell_s`` before setting out along the next leg, where it
    moves at ``speed_mps``. An open route ends at the last corner, where the node stays; a closed
    loop returns from there to the first corner and goes round again. A route with no corners, or
    with no speed, holds the node where it is. Position and velocity are exact functions of the
    virtual time, never integrated.
    """

    waypoints_m: NDArrayF | None
    speed_mps: float = DEFAULT_WAYPOINT_SPEED_MPS
    closed_loop: bool = False
    dwell_s: float = 0.0
    _plan: Any = field(default=None, init=False, repr=False, compare=False)

    def _get_plan(self) -> Any:
        plan = self._plan
        if plan is not None:
            return plan
        corners = self.waypoints_m
        assert corners is not None
        rows = corners.tolist()
        count = len(rows)
        legs = count if self.closed_loop else count - 1
        speed = self.speed_mps
        leg_lengths: list[float] = []
        leg_times: list[float] = []
        clock = self.dwell_s * count
        for idx in range(legs):
            a = rows[idx]
            b = rows[(idx + 1) % count]
            dx = b[0] - a[0]
            dy = b[1] - a[1]
            dz = b[2] - a[2]
            length = math.sqrt(dx * dx + dy * dy + dz * dz)
            leg_lengths.append(length)
            lt = length / speed
            leg_times.append(lt)
            clock += lt
        plan = (rows, count, legs, leg_lengths, leg_times, clock)
        object.__setattr__(self, "_plan", plan)
        return plan

    def position_m(self, origin_m: NDArrayF, sim_time_s: float) -> NDArrayF:
        offset, _ = self._at(sim_time_s)
        return origin_m + offset

    def velocity_at(self, origin_m: NDArrayF, sim_time_s: float) -> NDArrayF:
        _, velocity = self._at(sim_time_s)
        return velocity

    def _at(self, sim_time_s: float) -> tuple[NDArrayF, NDArrayF]:
        """Offset from the node's position, and velocity, at ``sim_time_s``."""
        still = _zero_velocity()
        corners = self.waypoints_m
        if corners is None or self.speed_mps <= 0.0:
            return np.array(still if corners is None else corners[0], dtype=np.float64), still
        rows, count, legs, leg_lengths, leg_times, clock = self._get_plan()
        if self.closed_loop and clock > 0.0:
            # Inside the loop the route repeats with this period; a time on the seam is the start.
            sim_time_s = sim_time_s - clock * math.floor(sim_time_s / clock + 1e-12)
        elif self.closed_loop:
            return np.array(rows[0], dtype=np.float64), still
        elapsed = 0.0
        dwell_s = self.dwell_s
        speed = self.speed_mps
        for corner in range(count):
            if sim_time_s < elapsed + dwell_s:
                return np.array(rows[corner], dtype=np.float64), still
            elapsed += dwell_s
            if corner >= legs:
                break
            lt = leg_times[corner]
            if lt <= 0.0:
                continue
            if sim_time_s < elapsed + lt:
                fraction = (sim_time_s - elapsed) / lt
                a = rows[corner]
                b = rows[(corner + 1) % count]
                dx = b[0] - a[0]
                dy = b[1] - a[1]
                dz = b[2] - a[2]
                length = leg_lengths[corner]
                scale = speed / length
                return (
                    np.array(
                        (a[0] + fraction * dx, a[1] + fraction * dy, a[2] + fraction * dz),
                        dtype=np.float64,
                    ),
                    np.array((dx * scale, dy * scale, dz * scale), dtype=np.float64),
                )
            elapsed += lt
        return np.array(rows[legs % count], dtype=np.float64), still


@dataclass(frozen=True)
class OrbitMobility:
    """``mob.orbit.v1``: a satellite on its ``Orbit``, where the constellation's shell puts it.

    The satellite is the one at ``satellite_index`` of plane ``plane_index`` of ``shell``. Its
    place at a simulation time is the closed form of :mod:`wsim.engine_ref.orbits` — nothing is
    integrated from one instant to the next — given in the frame of the place at ``latitude_deg``
    and ``longitude_deg``: metres east, north and up, which is the frame the engine reads a node's
    ``position_m`` in. That place is the origin of the scenario's positions, not the satellite's
    own: ``origin_m`` is not read, because a satellite has no place of its own to start from.
    """

    shell: OrbitalShell
    plane_index: int
    satellite_index: int
    latitude_deg: float
    longitude_deg: float
    orbit_model: Literal["circular", "j2"] = "circular"
    ephemeris_state: Callable[[float], SatelliteState | None] | None = None

    @property
    def has_custom_state(self) -> bool:
        return self.orbit_model != "circular" or self.ephemeris_state is not None

    def state_at(self, sim_time_s: float) -> SatelliteState:
        """The satellite in the frame fixed to the Earth at ``sim_time_s``."""
        if self.ephemeris_state is not None:
            sampled = self.ephemeris_state(sim_time_s)
            if sampled is not None:
                return sampled
        if self.orbit_model == "j2":
            return j2_satellite_state(
                self.shell, self.plane_index, self.satellite_index, sim_time_s
            )
        return satellite_state(self.shell, self.plane_index, self.satellite_index, sim_time_s)

    def position_m(self, origin_m: NDArrayF, sim_time_s: float) -> NDArrayF:
        del origin_m
        return to_local_frame(
            self.state_at(sim_time_s).position_m, self.latitude_deg, self.longitude_deg
        )

    def velocity_at(self, origin_m: NDArrayF, sim_time_s: float) -> NDArrayF:
        """The satellite's velocity in the frame fixed to the Earth, read in the frame of the
        place: east, north and up."""
        del origin_m
        east, north, up = local_axes(self.latitude_deg, self.longitude_deg)
        velocity = self.state_at(sim_time_s).velocity_mps
        return np.array([velocity @ east, velocity @ north, velocity @ up], dtype=np.float64)


@dataclass(frozen=True)
class TrajectoryMobility:
    """``mob.trajectory_trace.v1``: node positions & attitudes interpolated from a trace asset."""

    asset_id: str | None = None
    relative_to_origin: bool = False
    sampler: (
        Callable[[float], tuple[NDArrayF, NDArrayF, tuple[float, float, float] | None] | None]
        | None
    ) = None

    def with_sampler(
        self,
        sampler: Callable[
            [float], tuple[NDArrayF, NDArrayF, tuple[float, float, float] | None] | None
        ],
    ) -> TrajectoryMobility:
        return TrajectoryMobility(
            asset_id=self.asset_id,
            relative_to_origin=self.relative_to_origin,
            sampler=sampler,
        )

    def position_m(self, origin_m: NDArrayF, sim_time_s: float) -> NDArrayF:
        if self.sampler is None:
            return origin_m.copy()
        found = self.sampler(sim_time_s)
        if found is None:
            return origin_m.copy()
        pos = found[0]
        return origin_m + pos if self.relative_to_origin else pos

    def velocity_at(self, origin_m: NDArrayF, sim_time_s: float) -> NDArrayF:
        del origin_m
        if self.sampler is None:
            return np.zeros(3, dtype=np.float64)
        found = self.sampler(sim_time_s)
        if found is None:
            return np.zeros(3, dtype=np.float64)
        return found[1]

    def attitude_at(self, sim_time_s: float) -> tuple[float, float, float] | None:
        if self.sampler is None:
            return None
        found = self.sampler(sim_time_s)
        return None if found is None else found[2]


@dataclass(frozen=True)
class RandomWaypointMobility:
    """``mob.random_waypoint.v1``: deterministic Random Waypoint roaming over a 2D box."""

    bounds_m: tuple[float, float, float, float] = (-100.0, 100.0, -100.0, 100.0)
    min_speed_mps: float = 0.5
    max_speed_mps: float = 2.0
    pause_s: float = 1.0
    relative_to_origin: bool = False
    _times: NDArrayF | None = None
    _positions: NDArrayF | None = None

    def __post_init__(self) -> None:
        min_x, max_x, min_y, max_y = self.bounds_m
        if min_x > max_x or min_y > max_y:
            raise _refusal("bounds_m", self.bounds_m, "must have min_x <= max_x and min_y <= max_y")
        _checked(self.min_speed_mps, "min_speed_mps", above=0.0)
        _checked(self.max_speed_mps, "max_speed_mps", at_least=self.min_speed_mps)
        _checked(self.pause_s, "pause_s", at_least=0.0)

    def bind_rng(
        self, draw: Callable[[], float], origin_m: NDArrayF, horizon_s: float
    ) -> RandomWaypointMobility:
        min_x, max_x, min_y, max_y = self.bounds_m
        if self.relative_to_origin:
            min_x += float(origin_m[0])
            max_x += float(origin_m[0])
            min_y += float(origin_m[1])
            max_y += float(origin_m[1])
        z0 = float(origin_m[2])
        times: list[float] = [0.0]
        pts: list[tuple[float, float, float]] = [(float(origin_m[0]), float(origin_m[1]), z0)]
        cursor = 0.0
        target_end = max(float(horizon_s), 1.0) + 1.0
        max_legs = 50_000
        legs = 0
        while cursor < target_end and legs < max_legs:
            legs += 1
            if self.pause_s > 0.0:
                cursor += self.pause_s
                times.append(cursor)
                pts.append(pts[-1])
            nx = min_x + draw() * (max_x - min_x)
            ny = min_y + draw() * (max_y - min_y)
            speed = self.min_speed_mps + draw() * (self.max_speed_mps - self.min_speed_mps)
            dist = math.hypot(nx - pts[-1][0], ny - pts[-1][1])
            dt = dist / max(speed, 1e-9)
            if dt <= 1e-9:
                dt = 0.1
            cursor += dt
            times.append(cursor)
            pts.append((nx, ny, z0))
        return RandomWaypointMobility(
            bounds_m=self.bounds_m,
            min_speed_mps=self.min_speed_mps,
            max_speed_mps=self.max_speed_mps,
            pause_s=self.pause_s,
            relative_to_origin=self.relative_to_origin,
            _times=np.asarray(times, dtype=np.float64),
            _positions=np.asarray(pts, dtype=np.float64),
        )

    def position_m(self, origin_m: NDArrayF, sim_time_s: float) -> NDArrayF:
        pos, _ = self._at(origin_m, sim_time_s)
        return pos

    def velocity_at(self, origin_m: NDArrayF, sim_time_s: float) -> NDArrayF:
        _, vel = self._at(origin_m, sim_time_s)
        return vel

    def _at(self, origin_m: NDArrayF, sim_time_s: float) -> tuple[NDArrayF, NDArrayF]:
        zeros = np.zeros(3, dtype=np.float64)
        if self._times is None or self._positions is None or self._times.size <= 1:
            return origin_m.copy(), zeros
        if sim_time_s <= float(self._times[0]):
            return self._positions[0].copy(), zeros
        if sim_time_s >= float(self._times[-1]):
            return self._positions[-1].copy(), zeros
        right = int(np.searchsorted(self._times, sim_time_s, side="right"))
        left = max(0, right - 1)
        right = min(self._times.size - 1, right)
        dt = float(self._times[right] - self._times[left])
        p0, p1 = self._positions[left], self._positions[right]
        if dt <= 0.0:
            return p0.copy(), zeros
        frac = (sim_time_s - float(self._times[left])) / dt
        return p0 + frac * (p1 - p0), (p1 - p0) / dt


MobilityModel = (
    StaticMobility
    | LinearMobility
    | WaypointMobility
    | OrbitMobility
    | TrajectoryMobility
    | RandomWaypointMobility
)


# --- Traffic -------------------------------------------------------------------


@dataclass(frozen=True)
class CbrTraffic:
    """``traffic.cbr.v1``: one packet every ``1/rate`` seconds from the flow start."""

    rate_pps: float

    def next_interval_s(self, draw: Callable[[], float]) -> float:
        return 1.0 / self.rate_pps


@dataclass(frozen=True)
class PoissonTraffic:
    """``traffic.poisson.v1``: exponentially distributed inter-arrival times."""

    rate_pps: float

    def next_interval_s(self, draw: Callable[[], float]) -> float:
        # Inverse-transform sampling of Exp(rate) from a uniform draw in (0, 1].
        return float(-np.log(1.0 - draw()) / self.rate_pps)


@dataclass(frozen=True)
class OnOffTraffic:
    """``traffic.on_off.v1``: alternating ON burst and OFF silent periods."""

    rate_pps: float = 10.0
    on_duration_s: float = 1.0
    off_duration_s: float = 1.0
    distribution: Literal["exponential", "deterministic"] = "exponential"

    def __post_init__(self) -> None:
        _checked(self.rate_pps, "rate_pps", above=0.0)
        _checked(self.on_duration_s, "on_duration_s", above=0.0)
        _checked(self.off_duration_s, "off_duration_s", at_least=0.0)
        if self.distribution not in ("exponential", "deterministic"):
            raise _refusal(
                "distribution", self.distribution, "must be 'exponential' or 'deterministic'"
            )

    def _draw_duration(self, mean_s: float, draw: Callable[[], float]) -> float:
        if mean_s <= 0.0:
            return 0.0
        if self.distribution == "deterministic":
            return mean_s
        u = min(max(draw(), 0.0), 1.0 - 1e-15)
        return -mean_s * math.log(1.0 - u)

    def build_schedule(
        self, draw: Callable[[], float], start_s: float, stop_s: float
    ) -> tuple[float, ...]:
        if start_s >= stop_s:
            return ()
        dt = 1.0 / self.rate_pps
        arrivals: list[float] = []
        cursor = float(start_s)
        max_packets = 500_000
        while cursor < stop_s and len(arrivals) < max_packets:
            on_dur = self._draw_duration(self.on_duration_s, draw)
            burst_end = round(min(cursor + on_dur, stop_s), 9)
            step = 0
            while len(arrivals) < max_packets:
                pkt_t = round(cursor + step * dt, 9)
                if pkt_t >= burst_end:
                    break
                arrivals.append(pkt_t)
                step += 1
            off_dur = self._draw_duration(self.off_duration_s, draw)
            next_cursor = round(cursor + on_dur + off_dur, 9)
            if next_cursor <= cursor:
                next_cursor = round(cursor + dt, 9)
            cursor = next_cursor
        return tuple(arrivals)


TrafficModel = CbrTraffic | PoissonTraffic | OnOffTraffic


# --- Jammer waveforms ------------------------------------------------------------


@dataclass(frozen=True)
class BarrageWaveform:
    """``jammer.barrage.v1``: continuous emission over the jammer's whole band."""


@dataclass(frozen=True)
class PulsedWaveform:
    """``jammer.pulsed.v1``: on for ``duty_cycle`` of every ``pulse_period_s``."""

    pulse_period_s: float
    duty_cycle: float

    @property
    def on_duration_s(self) -> float:
        return self.pulse_period_s * self.duty_cycle


#: What each profile of ``interf.ew_profile.v1`` reads, by name: the parameters a model slot has
#: to give for that profile.
_EW_PROFILE_READS: dict[str, tuple[str, ...]] = {
    "sweep": ("band_low_hz", "band_high_hz", "sweep_period_s"),
    "reactive": ("dwell_s",),
    "follower": ("jam_bandwidth_hz",),
}


@dataclass(frozen=True)
class EwProfileParams:
    """``interf.ew_profile.v1``: how a jammer of the electronic-warfare module fills its band
    (:mod:`wsim.engine_ref.military_ew`), by the ``profile`` it is given.

    * ``sweep`` fills a band ``sweep_bandwidth_hz`` wide — the whole of ``[band_low_hz,
      band_high_hz]`` when none is given — whose place rises across that band and returns to its
      bottom once every ``sweep_period_s``. It is read at an instant with :meth:`band_at`.
    * ``reactive`` is on the air from ``reaction_delay_s`` after a signal was detected, for as
      long as ``dwell_s``. It is read with :meth:`active_at`.
    * ``follower`` fills a band ``jam_bandwidth_hz`` wide about the place a detected signal is
      believed to be, ``tracking_error_hz`` from where it is. It is read with :meth:`band_about`.

    The profile is named by the slot, and the parameters the profile named reads must be given;
    every parameter given must be one its jammer can read. A reading is taken for the profile it
    belongs to and refuses another with ``ValueError``. Nothing is drawn and no clock is read:
    what a profile gives is a function of its parameters and of the instant or the signal it is
    asked for.

    This is opt-in (M4-T05). It is not the waveform of a jammer of a run: it is built by
    :func:`build_ew_profile`, and :func:`build_waveform` refuses it.
    """

    profile: str
    band_low_hz: float | None = None
    band_high_hz: float | None = None
    sweep_bandwidth_hz: float | None = None
    sweep_period_s: float | None = None
    reaction_delay_s: float = 0.0
    dwell_s: float | None = None
    jam_bandwidth_hz: float | None = None
    tracking_error_hz: float = 0.0

    def __post_init__(self) -> None:
        if self.profile not in EW_PROFILES:
            raise _refusal("profile", self.profile, f"must be one of {', '.join(EW_PROFILES)}")
        if self.band_low_hz is not None:
            _checked(self.band_low_hz, "band_low_hz", at_least=0.0)
        if self.band_high_hz is not None:
            _checked(self.band_high_hz, "band_high_hz")
        if self.sweep_bandwidth_hz is not None:
            _checked(self.sweep_bandwidth_hz, "sweep_bandwidth_hz", above=0.0)
        if self.sweep_period_s is not None:
            _checked(self.sweep_period_s, "sweep_period_s", above=0.0)
        _checked(self.reaction_delay_s, "reaction_delay_s", at_least=0.0)
        if self.dwell_s is not None:
            _checked(self.dwell_s, "dwell_s", above=0.0)
        if self.jam_bandwidth_hz is not None:
            _checked(self.jam_bandwidth_hz, "jam_bandwidth_hz", above=0.0)
        _checked(self.tracking_error_hz, "tracking_error_hz")
        # What the profile named reads has to be given.
        for name in _EW_PROFILE_READS[self.profile]:
            if getattr(self, name) is None:
                raise _refusal(name, None, f"must be a number for a {self.profile} profile")
        if self.profile == "sweep":
            assert self.band_low_hz is not None and self.band_high_hz is not None
            assert self.sweep_period_s is not None
            if self.band_high_hz <= self.band_low_hz:
                raise _refusal(
                    "band_high_hz",
                    self.band_high_hz,
                    "must be greater than band_low_hz for a sweep across the band between them",
                )
            if self.sweep_bandwidth_hz is not None and self.sweep_bandwidth_hz > (
                self.band_high_hz - self.band_low_hz
            ):
                raise _refusal(
                    "sweep_bandwidth_hz",
                    self.sweep_bandwidth_hz,
                    "must not exceed the width of the band the sweep crosses",
                )

    def _require_profile(self, profile: str) -> None:
        if self.profile != profile:
            raise ValueError(
                f"a {profile} profile is read here, and this profile is a {self.profile} one"
            )

    def band_at(self, sim_time_s: float) -> tuple[float, float]:
        """The band a ``sweep`` profile fills at ``sim_time_s``, as ``(low, high)`` in hertz."""
        self._require_profile("sweep")
        assert self.band_low_hz is not None and self.band_high_hz is not None
        assert self.sweep_period_s is not None
        return military_ew.sweep_jammer_band(
            sim_time_s,
            band_low_hz=self.band_low_hz,
            band_high_hz=self.band_high_hz,
            sweep_bandwidth_hz=(
                self.band_high_hz - self.band_low_hz
                if self.sweep_bandwidth_hz is None
                else self.sweep_bandwidth_hz
            ),
            sweep_period_s=self.sweep_period_s,
        )

    def active_at(self, sim_time_s: float, *, signal_detected_at_s: float) -> bool:
        """Whether a ``reactive`` profile is on the air at ``sim_time_s``, a signal having been
        detected at ``signal_detected_at_s``."""
        self._require_profile("reactive")
        assert self.dwell_s is not None
        return military_ew.reactive_jammer_active(
            sim_time_s,
            signal_detected_at_s=signal_detected_at_s,
            reaction_delay_s=self.reaction_delay_s,
            dwell_s=self.dwell_s,
        )

    def band_about(self, detected_center_hz: float) -> tuple[float, float]:
        """The band a ``follower`` profile fills about a signal it detected at
        ``detected_center_hz``, as ``(low, high)`` in hertz."""
        self._require_profile("follower")
        assert self.jam_bandwidth_hz is not None
        return military_ew.follower_jammer_band(
            detected_center_hz,
            jam_bandwidth_hz=self.jam_bandwidth_hz,
            tracking_error_hz=self.tracking_error_hz,
        )


JammerWaveform = BarrageWaveform | PulsedWaveform | EwProfileParams


# --- Faults --------------------------------------------------------------------


@dataclass(frozen=True)
class OutageWindow:
    """Window ``[start_s, end_s)`` of a ``fault.node_outage.v1`` / ``fault.link_outage.v1`` rule."""

    start_s: float = 0.0
    end_s: float | None = None

    def contains(self, sim_time_s: float) -> bool:
        return self.start_s <= sim_time_s and (self.end_s is None or sim_time_s < self.end_s)


# --- factory -------------------------------------------------------------------

#: Model slots the engine resolves itself; any other slot is a Materialized Plugin whose
#: ``DISCRETE_EVENT_STREAM`` drives it (traffic packets, jammer windows, fault windows).
OUTAGE_PRIMITIVE_IDS = frozenset({"fault.node_outage.v1", "fault.link_outage.v1"})
WAVEFORM_PRIMITIVE_IDS = frozenset({"jammer.barrage.v1", "jammer.pulsed.v1", EW_PROFILE_PRIMITIVE})
TRAFFIC_PRIMITIVE_IDS = frozenset({"traffic.cbr.v1", "traffic.poisson.v1", ON_OFF_TRAFFIC})


def _checked(
    value: Any,
    name: str,
    *,
    at_least: float | None = None,
    at_most: float | None = None,
    above: float | None = None,
) -> float:
    """A parameter that must be a finite number, and lie where the primitive needs it.

    Raises :class:`~wsim.contracts.errors.SchemaValidationError` for anything else, naming the
    parameter.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _refusal(name, value, "must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise _refusal(name, value, "must be a finite number")
    if at_least is not None and number < at_least:
        raise _refusal(name, value, f"must be at least {at_least:g}")
    if at_most is not None and number > at_most:
        raise _refusal(name, value, f"must be at most {at_most:g}")
    if above is not None and number <= above:
        raise _refusal(name, value, f"must be greater than {above:g}")
    return number


def _checked_parameter(
    params: dict[str, Any], name: str, default: float | None = None, **limits: float
) -> float:
    value = params.get(name, default)
    if value is None:
        raise _refusal(name, value, "must be a number")
    return _checked(value, name, **limits)


def _checked_points(value: Any, name: str, *, count: int | None = None) -> NDArrayF:
    """A parameter that must be a sequence of points, each ``count`` finite coordinates."""
    try:
        rows = list(value)
    except TypeError as error:
        raise _refusal(name, value, "must be a sequence of points") from error
    if count is not None and len(rows) < count:
        raise _refusal(name, value, f"must hold at least {count} points")
    if not rows:
        raise _refusal(name, value, "must hold at least one point")
    isfinite = math.isfinite
    points: list[tuple[float, float, float]] = []
    for row in rows:
        if len(row) != 3:
            raise _refusal(name, row, "must hold three coordinates, x, y and z")
        x, y, z = row[0], row[1], row[2]
        if (
            (type(x) is float or type(x) is int)
            and (type(y) is float or type(y) is int)
            and (type(z) is float or type(z) is int)
            and isfinite(x)
            and isfinite(y)
            and isfinite(z)
        ):
            points.append((float(x), float(y), float(z)))
        else:
            points.append((_checked(x, name), _checked(y, name), _checked(z, name)))
    return np.asarray(points, dtype=np.float64)


def _checked_count(params: dict[str, Any], name: str, default: int, *, at_least: int) -> int:
    """A parameter that must be a whole number no smaller than ``at_least``."""
    value = params.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise _refusal(name, value, "must be a whole number")
    if value < at_least:
        raise _refusal(name, value, f"must be at least {at_least}")
    return int(value)


def _refusal(name: str, value: Any, what: str) -> SchemaValidationError:
    return SchemaValidationError(
        f"parameter '{name}' {what}, found {value!r}",
        details={"reason": "invalid_parameter", "parameter": name},
    )


def _number(params: dict[str, Any], name: str, default: float) -> float:
    value = params.get(name, default)
    return float(value)


def _optional_number(params: dict[str, Any], name: str) -> float | None:
    value = params.get(name)
    return None if value is None else float(value)


def _integer(params: dict[str, Any], name: str, default: int) -> int:
    return int(params.get(name, default))


def build_propagation(ref: ModelSpecRef) -> PropagationModel:
    """Build the environment propagation primitive named by ``ref``."""
    _require(ref, PrimitiveCategory.CHANNEL)
    params = ref.params
    if ref.type == "prop.free_space.v1":
        acir = params.get("acir_db")
        return FreeSpacePropagation(
            acir_db=None if acir is None else _checked_parameter(params, "acir_db", at_least=0.0)
        )
    if ref.type == "prop.log_distance.v1":
        acir = params.get("acir_db")
        return LogDistancePropagation(
            exponent=_number(params, "exponent", 3.0),
            reference_distance_m=_number(params, "reference_distance_m", 1.0),
            reference_loss_db=_optional_number(params, "reference_loss_db"),
            acir_db=None if acir is None else _checked_parameter(params, "acir_db", at_least=0.0),
        )
    if ref.type == "prop.passthrough.v1":
        exponent = _optional_number(params, "interference_coupling_exponent")
        coupling = None
        if exponent is not None:
            coupling = LogDistancePropagation(
                exponent=exponent,
                reference_distance_m=_number(
                    params, "interference_coupling_reference_distance_m", 1.0
                ),
                reference_loss_db=_optional_number(
                    params, "interference_coupling_reference_loss_db"
                ),
            )
        return PassthroughPropagation(coupling=coupling)
    if ref.type == "prop.doppler_fast_fading.v1":
        reference_loss = params.get("reference_loss_db")
        acir = params.get("acir_db")
        return DopplerFastFadingPropagation(
            exponent=_checked_parameter(
                params, "exponent", DEFAULT_FADING_EXPONENT, at_least=1.0, at_most=6.0
            ),
            reference_distance_m=_checked_parameter(params, "reference_distance_m", 1.0, above=0.0),
            reference_loss_db=(
                None if reference_loss is None else _checked_parameter(params, "reference_loss_db")
            ),
            k_factor_db=_checked_parameter(params, "k_factor_db", 6.0),
            coherence_scale=_checked_parameter(params, "coherence_scale", 1.0, above=0.0),
            acir_db=None if acir is None else _checked_parameter(params, "acir_db", at_least=0.0),
        )
    if ref.type == NTN_PROPAGATION:
        scintillation = params.get("scintillation", False)
        if not isinstance(scintillation, bool):
            raise _refusal("scintillation", scintillation, "must be true or false")
        fwd_ul = params.get("forward_uplink_interference", False)
        if not isinstance(fwd_ul, bool):
            raise _refusal("forward_uplink_interference", fwd_ul, "must be true or false")
        reference_loss = params.get("terrestrial_reference_loss_db")
        acir = params.get("acir_db")
        return NtnPropagation(
            environment=str(params.get("environment", NTN_DEFAULT_ENVIRONMENT)),
            rain_rate_mm_h=_checked_parameter(params, "rain_rate_mm_h", 0.0, at_least=0.0),
            scintillation=scintillation,
            terrestrial_exponent=_checked_parameter(
                params, "terrestrial_exponent", 3.0, at_least=1.0, at_most=6.0
            ),
            terrestrial_reference_distance_m=_checked_parameter(
                params, "terrestrial_reference_distance_m", 1.0, above=0.0
            ),
            terrestrial_reference_loss_db=(
                None
                if reference_loss is None
                else _checked_parameter(params, "terrestrial_reference_loss_db")
            ),
            acir_db=None if acir is None else _checked_parameter(params, "acir_db", at_least=0.0),
            handover_interruption_s=_checked_parameter(
                params, "handover_interruption_s", 0.0, at_least=0.0
            ),
            forward_uplink_interference=fwd_ul,
        )
    if ref.type == NTN_RAIN_PRIMITIVE:
        return build_ntn_rain(ref)
    if ref.type == TERRAIN_DEM_PRIMITIVE:
        return build_terrain_dem(ref)
    raise _unknown(ref, PrimitiveCategory.CHANNEL)


def build_ntn_rain(ref: ModelSpecRef) -> NtnRainParams:
    """Build the rain on a slant path that ``ref`` names, ``prop.ntn_rain.v1``."""
    _require(ref, PrimitiveCategory.CHANNEL)
    if ref.type != NTN_RAIN_PRIMITIVE:
        raise _unknown(ref, PrimitiveCategory.CHANNEL)
    params = ref.params
    return NtnRainParams(
        rain_rate_mm_h=_checked_parameter(
            params, "rain_rate_mm_h", 0.0, at_least=0.0, at_most=500.0
        ),
        rain_height_km=_checked_parameter(params, "rain_height_km", 3.0, at_least=0.0),
        station_height_km=_checked_parameter(params, "station_height_km", 0.0, at_least=0.0),
        polarization_tilt_deg=_checked_parameter(params, "polarization_tilt_deg", 45.0),
    )


#: The fields of ``dem``, the grid of ``prop.terrain_dem.v1``, as :class:`DemGrid` reads them.
_DEM_FIELDS = frozenset({"elevations_m", "origin_xy_m", "step_m", "nodata"})


def build_terrain_dem(ref: ModelSpecRef) -> TerrainDemParams:
    """Build the digital elevation model that ``ref`` names, ``prop.terrain_dem.v1``.

    ``dem`` holds the grid — its heights, where its first sample stands and how far apart the
    samples are — and is read by :class:`wsim.engine_ref.terrain_dem.DemGrid`, whose refusals are
    given here as :class:`~wsim.contracts.errors.SchemaValidationError`, naming the parameter. A
    field of ``dem`` no grid holds is refused the same way, as it is by the schema.
    """
    _require(ref, PrimitiveCategory.CHANNEL)
    if ref.type != TERRAIN_DEM_PRIMITIVE:
        raise _unknown(ref, PrimitiveCategory.CHANNEL)
    params = ref.params
    written = params.get("dem")
    if not isinstance(written, dict):
        raise SchemaValidationError(
            "parameter 'dem' must be an object holding a digital elevation model, found"
            f" {type(written).__name__}",
            details={"reason": "invalid_parameter", "parameter": "dem"},
        )
    extra = sorted(set(written) - _DEM_FIELDS)
    if extra:
        raise SchemaValidationError(
            f"parameter 'dem' names what no digital elevation model holds: {', '.join(extra)}",
            details={"reason": "invalid_parameter", "parameter": "dem"},
        )
    try:
        # The four are whatever the slot wrote; the grid checks each as it is built, and refuses
        # what is not a table of finite heights with a place and a spacing as ``ValueError``.
        heights: Any = written.get("elevations_m")
        origin: Any = written.get("origin_xy_m")
        step: Any = written.get("step_m")
        nodata: Any = written.get("nodata")
        grid = DemGrid(elevations_m=heights, origin_xy_m=origin, step_m=step, nodata=nodata)
    except (TypeError, ValueError) as refused:
        raise SchemaValidationError(
            f"parameter 'dem' does not hold a digital elevation model: {refused}",
            details={"reason": "invalid_parameter", "parameter": "dem"},
        ) from refused
    return TerrainDemParams(
        grid=grid,
        k_factor=_checked_parameter(params, "k_factor", 4.0 / 3.0, above=0.0),
        num_samples=_checked_count(params, "num_samples", 64, at_least=2),
    )


def build_antenna(ref: ModelSpecRef, grids: dict[str, AntennaGainGrid]) -> AntennaModel:
    """Build an antenna primitive; ``grids`` holds the antenna grids of the plan by ``ir_id``."""
    _require(ref, PrimitiveCategory.ANTENNA)
    params = ref.params
    if ref.type == "ant.isotropic.v1":
        return IsotropicAntenna()
    if ref.type == "ant.directional.v1":
        grid_id = params.get("gain_grid_ir_id")
        if grid_id is not None:
            grid = grids.get(str(grid_id))
            if grid is None:
                raise CapabilityMismatchError(
                    f"antenna '{ref.type}' references gain grid ir_id '{grid_id}', which the"
                    " BuildPlan does not hold",
                    details={"gain_grid_ir_id": str(grid_id), "known_ir_ids": sorted(grids)},
                )
            return GridAntenna(grid, str(grid_id))
        if len(grids) == 1:
            ((ir_id, grid),) = grids.items()
            return GridAntenna(grid, ir_id)
        return ParabolicAntenna(
            max_gain_db=_number(params, "max_gain_db", 18.0),
            beamwidth_3db_deg=_number(params, "beamwidth_3db_deg", 65.0),
            front_to_back_db=_number(params, "front_to_back_db", 20.0),
        )
    raise _unknown(ref, PrimitiveCategory.ANTENNA)


def build_mobility(ref: ModelSpecRef) -> MobilityModel:
    _require(ref, PrimitiveCategory.MOBILITY)
    if ref.type == "mob.static.v1":
        return StaticMobility()
    if ref.type == "mob.linear.v1":
        return LinearMobility(np.asarray(ref.params["velocity_mps"], dtype=np.float64))
    if ref.type == "mob.waypoints.v1":
        params = ref.params
        corners = params.get("waypoints_m")
        return WaypointMobility(
            waypoints_m=None
            if corners is None
            else _checked_points(corners, "waypoints_m", count=2),
            speed_mps=_checked_parameter(
                params, "speed_mps", DEFAULT_WAYPOINT_SPEED_MPS, at_least=0.0
            ),
            closed_loop=bool(params.get("closed_loop", False)),
            dwell_s=_checked_parameter(params, "dwell_s", 0.0, at_least=0.0),
        )
    if ref.type == TRAJECTORY_MOBILITY:
        params = ref.params
        raw_asset = params.get("asset_id")
        if raw_asset is not None and (not isinstance(raw_asset, str) or not raw_asset.strip()):
            raise _refusal("asset_id", raw_asset, "must be a non-empty string or null")
        rel = params.get("relative_to_origin", False)
        if not isinstance(rel, bool):
            raise _refusal("relative_to_origin", rel, "must be true or false")
        return TrajectoryMobility(asset_id=raw_asset, relative_to_origin=rel)
    if ref.type == RANDOM_WAYPOINT_MOBILITY:
        params = ref.params
        raw_bounds = params.get("bounds_m")
        bounds = (-100.0, 100.0, -100.0, 100.0)
        if raw_bounds is not None:
            if not isinstance(raw_bounds, (list, tuple)) or len(raw_bounds) != 4:
                raise _refusal("bounds_m", raw_bounds, "must be [min_x, max_x, min_y, max_y]")
            bounds = (
                _checked(raw_bounds[0], "bounds_m"),
                _checked(raw_bounds[1], "bounds_m"),
                _checked(raw_bounds[2], "bounds_m"),
                _checked(raw_bounds[3], "bounds_m"),
            )
        min_spd = _checked_parameter(params, "min_speed_mps", 0.5, above=0.0)
        max_spd = _checked_parameter(params, "max_speed_mps", max(2.0, min_spd), at_least=min_spd)
        pause_s = _checked_parameter(params, "pause_s", 1.0, at_least=0.0)
        rel = params.get("relative_to_origin", False)
        if not isinstance(rel, bool):
            raise _refusal("relative_to_origin", rel, "must be true or false")
        return RandomWaypointMobility(
            bounds_m=bounds,
            min_speed_mps=min_spd,
            max_speed_mps=max_spd,
            pause_s=pause_s,
            relative_to_origin=rel,
        )
    if ref.type == ORBIT_MOBILITY:
        raise CapabilityMismatchError(
            f"'{ORBIT_MOBILITY}' is the mobility of a Satellite Node, which the engine builds for"
            " each node from the constellation it claims a satellite of, and not from a Node"
            " Profile alone",
            details={"model_type": ref.type, "model_version": ref.version},
        )
    raise _unknown(ref, PrimitiveCategory.MOBILITY)


def build_mac(
    ref: ModelSpecRef,
) -> TdmaParams | CsmaParams | TxOnlyParams | PrbOfdmaParams | UlGrantParams:
    """Build the MAC primitive of a Radio Interface's ``protocol_stack``."""
    _require(ref, PrimitiveCategory.MAC)
    params = ref.params
    if ref.type in {"mac.csma.v1", "mac.tx_only.v1"} and NTN_TIMING in params:
        # The timing of Release 17 is the timing of a frame; a carrier-sense interface or a
        # transmit-only one has none to time, and the random access of a satellite link is not
        # built.
        raise CapabilityMismatchError(
            f"'{ref.type}' does not take the parameter '{NTN_TIMING}': the timing of the radio"
            " interface of Release 17 is declared on a Radio Interface that transmits in slots"
            " (mac.tdma.v1, mac.prb_ofdma.v1)",
            details={"model_type": ref.type, "parameter": NTN_TIMING},
        )
    timing = parse_timing(params)
    harq_raw = str(params.get("harq_combining", "none"))
    if harq_raw not in ("none", "chase", "ir"):
        raise _refusal("harq_combining", harq_raw, "must be 'none', 'chase' or 'ir'")
    harq_combining: Literal["none", "chase", "ir"] = harq_raw  # type: ignore[assignment]
    max_q_raw = params.get("max_queue_packets")
    max_queue_packets = (
        None if max_q_raw is None else _checked_count(params, "max_queue_packets", 1, at_least=1)
    )
    beta_raw = str(params.get("eesm_beta_profile", "legacy_unity"))
    if beta_raw not in ("legacy_unity", "nr_3gpp"):
        raise _refusal("eesm_beta_profile", beta_raw, "must be 'legacy_unity' or 'nr_3gpp'")
    eesm_beta_profile: Literal["legacy_unity", "nr_3gpp"] = beta_raw  # type: ignore[assignment]
    use_nr_mcs_table = bool(params.get("use_nr_mcs_table", False))
    if ref.type == "mac.tdma.v1":
        tx_slots = params.get("tx_slots")
        return TdmaParams(
            frame_duration_s=_number(params, "frame_duration_s", TDMA_FRAME_S),
            slots_per_frame=_integer(params, "slots_per_frame", TDMA_SLOTS_PER_FRAME),
            tx_slots=None if tx_slots is None else tuple(sorted(int(slot) for slot in tx_slots)),
            max_tx_attempts=_integer(params, "max_tx_attempts", MAX_TX_ATTEMPTS),
            timing=timing,
            harq_combining=harq_combining,
            max_queue_packets=max_queue_packets,
            eesm_beta_profile=eesm_beta_profile,
            use_nr_mcs_table=use_nr_mcs_table,
        )
    if ref.type == "mac.csma.v1":
        return CsmaParams(
            slot_s=_number(params, "slot_s", CSMA_SLOT_S),
            contention_window_slots=_integer(
                params, "contention_window_slots", CSMA_CONTENTION_WINDOW_SLOTS
            ),
            cca_threshold_i_over_n_db=_number(
                params, "cca_threshold_i_over_n_db", CSMA_CCA_I_OVER_N_DB
            ),
            max_tx_attempts=_integer(params, "max_tx_attempts", MAX_TX_ATTEMPTS),
            enable_beb=bool(params.get("enable_beb", False)),
            cw_max_slots=_checked_count(params, "cw_max_slots", 1024, at_least=1),
            harq_combining=harq_combining,
            max_queue_packets=max_queue_packets,
            eesm_beta_profile=eesm_beta_profile,
            use_nr_mcs_table=use_nr_mcs_table,
        )
    if ref.type == "mac.tx_only.v1":
        return TxOnlyParams()
    if ref.type == "mac.prb_ofdma.v1":
        scheduler = params.get("scheduler", PF_SCHEDULER)
        if scheduler not in PRB_SCHEDULERS:
            raise CapabilityMismatchError(
                f"mac.prb_ofdma.v1 names an unknown scheduler {scheduler!r}; the engine schedules"
                f" with {', '.join(PRB_SCHEDULERS)}",
                details={"scheduler": str(scheduler), "known_schedulers": list(PRB_SCHEDULERS)},
            )
        ofdma_raw = str(params.get("ofdma_mode", "tdma_legacy"))
        if ofdma_raw not in ("tdma_legacy", "subband_concurrent"):
            raise _refusal("ofdma_mode", ofdma_raw, "must be 'tdma_legacy' or 'subband_concurrent'")
        ofdma_mode: Literal["tdma_legacy", "subband_concurrent"] = ofdma_raw  # type: ignore[assignment]
        return PrbOfdmaParams(
            slot_duration_s=_checked_parameter(
                params, "slot_duration_s", PRB_SLOT_S, at_least=PRB_MIN_SLOT_S
            ),
            total_prbs=_checked_count(params, "total_prbs", PRB_TOTAL_PRBS, at_least=1),
            scheduler=str(scheduler),
            priority_node_ids=tuple(str(node) for node in params.get("priority_node_ids", ())),
            max_tx_attempts=_checked_count(params, "max_tx_attempts", MAX_TX_ATTEMPTS, at_least=1),
            timing=timing,
            ofdma_mode=ofdma_mode,
            harq_combining=harq_combining,
            max_queue_packets=max_queue_packets,
            eesm_beta_profile=eesm_beta_profile,
            use_nr_mcs_table=use_nr_mcs_table,
        )
    if ref.type == UL_GRANT_MAC:
        scheduler = params.get("scheduler", UL_GRANT_SCHEDULER)
        if scheduler not in UL_GRANT_SCHEDULERS:
            raise CapabilityMismatchError(
                f"mac.ul_grant.v1 names an unknown scheduler {scheduler!r}; a station grants its"
                f" uplink by {', '.join(UL_GRANT_SCHEDULERS)}",
                details={
                    "scheduler": str(scheduler),
                    "known_schedulers": list(UL_GRANT_SCHEDULERS),
                },
            )
        return UlGrantParams(
            slot_duration_s=_checked_parameter(
                params, "slot_duration_s", UL_GRANT_SLOT_S, at_least=PRB_MIN_SLOT_S
            ),
            total_prbs=_checked_count(params, "total_prbs", UL_GRANT_TOTAL_PRBS, at_least=1),
            scheduler=str(scheduler),
            max_tx_attempts=_checked_count(params, "max_tx_attempts", MAX_TX_ATTEMPTS, at_least=1),
            slot_offset_s=_checked_parameter(params, "slot_offset_s", 0.0, at_least=0.0),
            harq_combining=harq_combining,
            max_queue_packets=max_queue_packets,
            eesm_beta_profile=eesm_beta_profile,
            use_nr_mcs_table=use_nr_mcs_table,
        )
    raise _unknown(ref, PrimitiveCategory.MAC)


def build_traffic(ref: ModelSpecRef) -> TrafficModel:
    _require(ref, PrimitiveCategory.TRAFFIC)
    if ref.type == ON_OFF_TRAFFIC:
        params = ref.params
        dist_raw = params.get("distribution", "exponential")
        if dist_raw not in ("exponential", "deterministic"):
            raise _refusal("distribution", dist_raw, "must be 'exponential' or 'deterministic'")
        dist: Literal["exponential", "deterministic"] = (
            "deterministic" if dist_raw == "deterministic" else "exponential"
        )
        return OnOffTraffic(
            rate_pps=_checked_parameter(params, "rate_pps", 10.0, above=0.0),
            on_duration_s=_checked_parameter(params, "on_duration_s", 1.0, above=0.0),
            off_duration_s=_checked_parameter(params, "off_duration_s", 1.0, at_least=0.0),
            distribution=dist,
        )
    rate = float(ref.params["rate_pps"])
    if ref.type == "traffic.cbr.v1":
        return CbrTraffic(rate)
    if ref.type == "traffic.poisson.v1":
        return PoissonTraffic(rate)
    raise _unknown(ref, PrimitiveCategory.TRAFFIC)


def build_waveform(ref: ModelSpecRef) -> JammerWaveform:
    _require(ref, PrimitiveCategory.JAMMER)
    if ref.type == "jammer.barrage.v1":
        return BarrageWaveform()
    if ref.type == "jammer.pulsed.v1":
        return PulsedWaveform(
            pulse_period_s=float(ref.params["pulse_period_s"]),
            duty_cycle=float(ref.params["duty_cycle"]),
        )
    if ref.type == EW_PROFILE_PRIMITIVE:
        return build_ew_profile(ref)
    raise _unknown(ref, PrimitiveCategory.JAMMER)


def build_ew_profile(ref: ModelSpecRef) -> EwProfileParams:
    """Build the electronic-warfare profile that ``ref`` names, ``interf.ew_profile.v1``: the
    ``profile`` and the parameters given for it, each checked where it is given."""
    _require(ref, PrimitiveCategory.JAMMER)
    if ref.type != EW_PROFILE_PRIMITIVE:
        raise _unknown(ref, PrimitiveCategory.JAMMER)
    params = ref.params

    def given(name: str) -> float | None:
        """The number the slot gives under ``name``, checked; nothing where it gives none."""
        value = params.get(name)
        return None if value is None else _checked_parameter(params, name)

    profile = params.get("profile")
    if profile is None:
        raise _refusal("profile", None, f"must be one of {', '.join(EW_PROFILES)}")
    reaction, tracking = given("reaction_delay_s"), given("tracking_error_hz")
    return EwProfileParams(
        profile=profile,
        band_low_hz=given("band_low_hz"),
        band_high_hz=given("band_high_hz"),
        sweep_bandwidth_hz=given("sweep_bandwidth_hz"),
        sweep_period_s=given("sweep_period_s"),
        reaction_delay_s=0.0 if reaction is None else reaction,
        dwell_s=given("dwell_s"),
        jam_bandwidth_hz=given("jam_bandwidth_hz"),
        tracking_error_hz=0.0 if tracking is None else tracking,
    )


def build_outage_rule(ref: ModelSpecRef) -> OutageWindow:
    _require(ref, PrimitiveCategory.FAULT)
    if ref.type in {"fault.node_outage.v1", "fault.link_outage.v1"}:
        end_s = ref.params.get("end_s")
        return OutageWindow(
            start_s=_number(ref.params, "start_s", 0.0),
            end_s=None if end_s is None else float(end_s),
        )
    raise _unknown(ref, PrimitiveCategory.FAULT)


def _require(ref: ModelSpecRef, category: PrimitiveCategory) -> None:
    if ref.version != PRIMITIVE_VERSION:
        raise CapabilityMismatchError(
            f"model '{ref.type}@{ref.version}' is not implemented by the reference engine,"
            f" which provides '{ref.type}@{PRIMITIVE_VERSION}'",
            details={"model_type": ref.type, "model_version": ref.version},
        )


def _read_elsewhere(
    ref: ModelSpecRef,
    category: PrimitiveCategory,
    *,
    slot: str,
    what: str,
    builder: str,
) -> CapabilityMismatchError:
    """The refusal of an opt-in primitive named where the slot it is in reads something else: the
    primitive is built by ``builder`` and is not what the slot reads."""
    return CapabilityMismatchError(
        f"'{ref.type}' is not {slot}: it {what}, and is built by {builder}()",
        details={"model_type": ref.type, "model_version": ref.version, "category": category.value},
    )


def _unknown(ref: ModelSpecRef, category: PrimitiveCategory) -> CapabilityMismatchError:
    return CapabilityMismatchError(
        f"model '{ref.type}@{ref.version}' is not a {category.value} Engine Primitive of the"
        " reference engine",
        details={"model_type": ref.type, "model_version": ref.version, "category": category.value},
    )
