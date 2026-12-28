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
from typing import Any, Protocol

import numpy as np
import numpy.typing as npt

from wsim.contracts import (
    CapabilityMismatchError,
    ModelSpecRef,
    PrimitiveCategory,
    SchemaValidationError,
)
from wsim.contracts.constellation import OrbitalShell
from wsim.engine_ref import physics
from wsim.engine_ref.capability import (
    CONTROL_FRAME_DURATION_S,
    DEFAULT_FADING_EXPONENT,
    DEFAULT_WAYPOINT_SPEED_MPS,
    NTN_DEFAULT_ENVIRONMENT,
    NTN_ENVIRONMENTS,
    NTN_PROPAGATION,
    ORBIT_MOBILITY,
    PRB_SCHEDULERS,
    UL_GRANT_MAC,
    UL_GRANT_SCHEDULERS,
)
from wsim.engine_ref.ir_readers import AntennaGainGrid
from wsim.engine_ref.ntn_timing import NTN_TIMING, TimingParams, parse_timing
from wsim.engine_ref.orbits import SatelliteState, local_axes, satellite_state, to_local_frame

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
    """``prop.free_space.v1``: Friis loss, no parameters."""

    def path_loss_db(self, distance_m: npt.ArrayLike, frequency_hz: npt.ArrayLike) -> Any:
        return physics.free_space_path_loss_db(distance_m, frequency_hz)


@dataclass(frozen=True)
class LogDistancePropagation:
    """``prop.log_distance.v1``: ``PL(d0) + 10·n·log10(d/d0)``."""

    exponent: float = 3.0
    reference_distance_m: float = 1.0
    reference_loss_db: float | None = None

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


PropagationModel = (
    FreeSpacePropagation
    | LogDistancePropagation
    | PassthroughPropagation
    | DopplerFastFadingPropagation
    | NtnPropagation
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

    def state_at(self, sim_time_s: float) -> SatelliteState:
        """The satellite in the frame fixed to the Earth at ``sim_time_s``."""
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


MobilityModel = StaticMobility | LinearMobility | WaypointMobility | OrbitMobility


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


TrafficModel = CbrTraffic | PoissonTraffic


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


JammerWaveform = BarrageWaveform | PulsedWaveform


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
WAVEFORM_PRIMITIVE_IDS = frozenset({"jammer.barrage.v1", "jammer.pulsed.v1"})
TRAFFIC_PRIMITIVE_IDS = frozenset({"traffic.cbr.v1", "traffic.poisson.v1"})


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
        return FreeSpacePropagation()
    if ref.type == "prop.log_distance.v1":
        return LogDistancePropagation(
            exponent=_number(params, "exponent", 3.0),
            reference_distance_m=_number(params, "reference_distance_m", 1.0),
            reference_loss_db=_optional_number(params, "reference_loss_db"),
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
        )
    if ref.type == NTN_PROPAGATION:
        scintillation = params.get("scintillation", False)
        if not isinstance(scintillation, bool):
            raise _refusal("scintillation", scintillation, "must be true or false")
        reference_loss = params.get("terrestrial_reference_loss_db")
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
        )
    raise _unknown(ref, PrimitiveCategory.CHANNEL)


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
    if ref.type == "mac.tdma.v1":
        tx_slots = params.get("tx_slots")
        return TdmaParams(
            frame_duration_s=_number(params, "frame_duration_s", TDMA_FRAME_S),
            slots_per_frame=_integer(params, "slots_per_frame", TDMA_SLOTS_PER_FRAME),
            tx_slots=None if tx_slots is None else tuple(sorted(int(slot) for slot in tx_slots)),
            max_tx_attempts=_integer(params, "max_tx_attempts", MAX_TX_ATTEMPTS),
            timing=timing,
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
        return PrbOfdmaParams(
            slot_duration_s=_checked_parameter(
                params, "slot_duration_s", PRB_SLOT_S, at_least=PRB_MIN_SLOT_S
            ),
            total_prbs=_checked_count(params, "total_prbs", PRB_TOTAL_PRBS, at_least=1),
            scheduler=str(scheduler),
            priority_node_ids=tuple(str(node) for node in params.get("priority_node_ids", ())),
            max_tx_attempts=_checked_count(params, "max_tx_attempts", MAX_TX_ATTEMPTS, at_least=1),
            timing=timing,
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
        )
    raise _unknown(ref, PrimitiveCategory.MAC)


def build_traffic(ref: ModelSpecRef) -> TrafficModel:
    _require(ref, PrimitiveCategory.TRAFFIC)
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
    raise _unknown(ref, PrimitiveCategory.JAMMER)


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


def _unknown(ref: ModelSpecRef, category: PrimitiveCategory) -> CapabilityMismatchError:
    return CapabilityMismatchError(
        f"model '{ref.type}@{ref.version}' is not a {category.value} Engine Primitive of the"
        " reference engine",
        details={"model_type": ref.type, "model_version": ref.version, "category": category.value},
    )
