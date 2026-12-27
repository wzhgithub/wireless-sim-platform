"""Builders for the tests of satellites in the engine.

One small constellation serves most of them: a single satellite on a polar orbit over the park's
meridian, whose phase at the start says where over the Earth it is. With the first phase below it
stands at the zenith of the park at the start of the simulation; turned by half a turn it stands
over the antipode of the park, below its horizon. Nothing here reads a clock or draws a number.
"""

from __future__ import annotations

from typing import Any

from test_engine_and_golden_phy.support import (
    ScenarioBuilder,
    interface,
    profile,
)

from wsim.contracts import LinkRole, NodeProfile, NodeRole, RadioInterfaceSpec, ScenarioSpec
from wsim.contracts.constellation import Constellation, OrbitalShell
from wsim.contracts.models import GroundOrigin, HeterogeneousNodeSpec, OrbitSlot
from wsim.engine_ref.beams import layout_of, satellite_axes, uv_coordinates
from wsim.engine_ref.orbits import satellite_state

#: ``(center_hz, bandwidth_hz)`` of the service link the tests use: S band, where the figures
#: of 3GPP are.
S_BAND = (2e9, 20e6)
#: ``(center_hz, bandwidth_hz)`` of the feeder link the tests use: Ka band, the band the presets
#: feed in.
KA_BAND = (20e9, 100e6)
#: The propagation primitive of the channel of TR 38.811 (N3b).
NTN_PROPAGATION = "prop.ntn_38_811.v1"
#: The test constellation, as a run names it.
TEST_CONSTELLATION_REF = "test-orbit@1.0.0"

#: The service band and the powers with which a terminal's uplink closes over a ``Transparent
#: Payload`` under the channel of TR 38.811: 2 MHz, a terminal sending at 30 dBm and a satellite
#: feeding at 30 dBm. The handheld of TR 38.821 is budgeted over a fraction of a megahertz, and
#: the path is judged once at the gateway, from both links.
NARROW_SERVICE_BAND = (2e9, 2e6)
BENT_PIPE_POWER_DBM = 30.0
#: The antenna a gateway mounts to hear the feeder link of a satellite over the park: a dish
#: pointed at the zenith, wide enough to hold a satellite that stands high over the park.
GATEWAY_DISH = {"max_gain_db": 40.0, "beamwidth_3db_deg": 60.0, "pointing_el_deg": 90.0}

#: A dish wide enough to hear a satellite anywhere from the zenith down to the 45 degrees of
#: elevation the geostationary preset serves at: the gateway of the scenarios timed by Release 17.
WIDE_GATEWAY_DISH = {"max_gain_db": 40.0, "beamwidth_3db_deg": 160.0, "pointing_el_deg": 90.0}

#: Where the first satellite of the test constellation stands at the start, over the park.
OVERHEAD_PHASE_DEG = 30.0
#: Half a turn on: over the antipode of the park, as far below its horizon as it can be.
ANTIPODE_PHASE_DEG = 210.0


def orbiting_constellation(
    phase_offset_deg: float = OVERHEAD_PHASE_DEG, **changes: Any
) -> Constellation:
    """One satellite at 550 km on a polar orbit in the plane of the park's meridian.

    The frames coincide at the start, so a right ascension of 120° puts the ascending node over
    the park's meridian, and a satellite 30° along its orbit stands over 30° north: the park.
    """
    shell = OrbitalShell.model_validate(
        {
            "shell_id": "polar",
            "altitude_km": 550.0,
            "inclination_deg": 90.0,
            "plane_count": 1,
            "satellites_per_plane": 1,
            "raan_offset_deg": 120.0,
            "phase_offset_deg": phase_offset_deg,
            **changes,
        }
    )
    return Constellation(
        constellation_id="test-orbit",
        version="1.0.0",
        name="测试星座",
        service_band="S",
        feeder_band="Ka",
        shells=(shell,),
    )


def two_satellite_constellation() -> Constellation:
    """Two satellites over the park at the start, in two shells of one satellite each on the park's
    meridian: ``sat-1`` half a degree of phase behind the zenith, about 55 km south of it, and
    ``sat-2`` at the zenith. Both are in sight of the park."""
    return Constellation.model_validate(
        {
            "constellation_id": "test-orbit",
            "version": "1.0.0",
            "name": "测试星座",
            "service_band": "S",
            "feeder_band": "Ka",
            "shells": [
                {
                    "shell_id": "lead",
                    "altitude_km": 550.0,
                    "inclination_deg": 90.0,
                    "plane_count": 1,
                    "satellites_per_plane": 1,
                    "raan_offset_deg": 120.0,
                    "phase_offset_deg": 29.5,
                },
                {
                    "shell_id": "zenith",
                    "altitude_km": 550.0,
                    "inclination_deg": 90.0,
                    "plane_count": 1,
                    "satellites_per_plane": 1,
                    "raan_offset_deg": 120.0,
                    "phase_offset_deg": 30.0,
                },
            ],
        }
    )


def beam_index_by_the_orbits(
    constellation: Constellation,
    shell_id: str,
    plane_index: int,
    satellite_index: int,
    place_m: Any,
    at_s: float,
) -> int | None:
    """Which ``Beam`` of one satellite holds the place ``place_m`` — in metres in the frame fixed
    to the Earth, a place the satellite can see — at ``at_s``, or ``None`` when the place stands in
    none: by the mathematics of orbits and by the layout of the beams of TR 38.821, and by nothing
    of the engine."""
    shell = next(item for item in constellation.shells if item.shell_id == shell_id)
    state = satellite_state(shell, plane_index, satellite_index, at_s)
    layout = layout_of(constellation, shell.altitude_km, band=constellation.service_band)
    u, v = uv_coordinates(state.position_m, satellite_axes(state), place_m)
    beam = layout.beam_at(float(u), float(v))
    return None if beam is None else beam.index


def satellite_profile(
    profile_id: str = "satellite",
    *,
    band: tuple[float, float] = S_BAND,
    interfaces: tuple[str, ...] = ("service",),
    tx_power_dbm: float = 30.0,
) -> NodeProfile:
    """A ``Satellite Node`` with one Radio Interface per link, on the mobility of an orbit."""
    return profile(
        profile_id,
        NodeRole.SATELLITE,
        *(interface(name, band, tx_power_dbm=tx_power_dbm) for name in interfaces),
        mobility="mob.orbit.v1",
    )


def satellite_node(
    node_id: str = "sat-1",
    profile_id: str = "satellite",
    *,
    shell_id: str = "polar",
    plane_index: int = 0,
    satellite_index: int = 0,
) -> HeterogeneousNodeSpec:
    """A ``Satellite Node`` that claims one satellite of the constellation by its place in it."""
    return HeterogeneousNodeSpec(
        node_id=node_id,
        profile_id=profile_id,
        orbit=OrbitSlot(
            shell_id=shell_id, plane_index=plane_index, satellite_index=satellite_index
        ),
    )


def feeder_interface(interface_id: str = "feeder") -> RadioInterfaceSpec:
    """A satellite's Radio Interface on its ``Feeder Link``, in Ka band, feeding at the power with
    which the bent pipe closes (:data:`BENT_PIPE_POWER_DBM`)."""
    return interface(interface_id, KA_BAND, tx_power_dbm=BENT_PIPE_POWER_DBM)


def gateway_with_a_dish(profile_id: str = "gateway", *, interface_id: str = "rf0") -> NodeProfile:
    """A gateway on the ground that hears a satellite's feeder link on a dish
    (:data:`GATEWAY_DISH`)."""
    mounted = interface(interface_id, KA_BAND)
    dish = mounted.model_copy(
        update={
            "antenna": mounted.antenna.model_copy(
                update={"type": "ant.directional.v1", "params": dict(GATEWAY_DISH)}
            )
        }
    )
    return profile(profile_id, NodeRole.GATEWAY, dish)


def feeder_downlink(
    builder: ScenarioBuilder, satellite_id: str = "sat-1", *, gateway_id: str = "gw"
) -> None:
    """Give ``builder`` a gateway ``gateway_id`` at the park, mounted by
    :func:`gateway_with_a_dish`, and the ``Feeder Link`` from ``satellite_id``'s ``feeder``
    interface down to it.

    A satellite carries a ``Transparent Payload``, which is no destination: a terminal's traffic
    goes on over this link to the gateway and is judged there, once, with the delay of the two
    legs (ADR-0015, "Delay and Doppler"). The satellite's profile mounts
    :func:`feeder_interface`."""
    builder.with_profiles(gateway_with_a_dish())
    builder.with_node(gateway_id, "gateway", position=(0.0, 0.0, 20.0))
    builder.with_link(
        satellite_id, "feeder", gateway_id, "rf0", link_id="feeder-down", role=LinkRole.FEEDER
    )


def single_pass_scenario(
    *,
    phase_offset_deg: float = OVERHEAD_PHASE_DEG,
    duration_s: float = 2.0,
    constellation_ref: str | None = TEST_CONSTELLATION_REF,
    link_role: LinkRole = LinkRole.SERVICE,
    ground_band: tuple[float, float] = S_BAND,
    satellite_band: tuple[float, float] = S_BAND,
    propagation: str = "prop.log_distance.v1",
    satellite: HeterogeneousNodeSpec | None = None,
    **propagation_params: Any,
) -> ScenarioSpec:
    """One terminal at the park and one satellite over it, joined by one link of ``link_role``.

    The link runs from the terminal to the satellite, so the terminal's is the interface that may
    transmit. The satellite is ``satellite`` or the first of the test constellation, which
    ``phase_offset_deg`` places."""
    builder = ScenarioBuilder("single-pass", duration_s=duration_s)
    if not propagation_params and propagation == "prop.log_distance.v1":
        propagation_params = {"exponent": 3.0}
    builder.with_propagation(propagation, **propagation_params)
    builder.with_profiles(
        profile("terminal", NodeRole.TERMINAL, interface("rf0", ground_band)),
        satellite_profile(band=satellite_band),
    )
    builder.with_node("ue", "terminal", position=(0.0, 0.0, 1.5))
    node = satellite if satellite is not None else satellite_node()
    builder.nodes[node.node_id] = node
    builder.with_link("ue", "rf0", node.node_id, "service", link_id="service-up", role=link_role)
    spec = builder.build()
    return spec.model_copy(update={"constellation_ref": constellation_ref})


def bent_pipe_scenario(
    *,
    duration_s: float = 1.0,
    propagation: str = NTN_PROPAGATION,
    uplink_pps: float = 10.0,
    downlink_pps: float = 0.0,
    gateway_slot: int = 6,
    terminal_slot: int = 0,
    packet_size_bytes: int = 64,
    mcs: int = 0,
    gateway_position_m: tuple[float, float, float] = (0.0, 0.0, 20.0),
    service_band: tuple[float, float] = S_BAND,
    terminal_tx_power_dbm: float = 20.0,
    satellite_tx_power_dbm: float = 20.0,
    **propagation_params: Any,
) -> ScenarioSpec:
    """A terminal and a gateway at the park, joined through one satellite overhead by its
    ``Service Link`` and its ``Feeder Link``: a ``Transparent Payload``, one radio path from the
    terminal's ``rf0`` to the gateway's ``rf0`` and back.

    The terminal sends ``uplink_pps`` packets a second to the gateway and the gateway
    ``downlink_pps`` to the terminal. Each transmits in its own TDMA slot of a 1 ms frame — the
    terminal in ``terminal_slot``, the gateway in ``gateway_slot`` — so the instants at which
    either is on the air are known. The satellite has one Radio Interface on each link: ``service``
    in the service band and ``feeder`` in Ka band, both transmitting at
    ``satellite_tx_power_dbm``; the terminal transmits at ``terminal_tx_power_dbm``.
    """
    slot = {"frame_duration_s": 0.01, "slots_per_frame": 10, "max_tx_attempts": 1}
    builder = ScenarioBuilder("bent-pipe", duration_s=duration_s)
    if not propagation_params and propagation == "prop.log_distance.v1":
        propagation_params = {"exponent": 3.0}
    builder.with_propagation(propagation, **propagation_params)
    builder.with_profiles(
        profile(
            "terminal",
            NodeRole.TERMINAL,
            interface(
                "rf0",
                service_band,
                tx_power_dbm=terminal_tx_power_dbm,
                stack_params={**slot, "tx_slots": [terminal_slot]},
            ),
        ),
        profile(
            "gateway",
            NodeRole.GATEWAY,
            interface("rf0", KA_BAND, stack_params={**slot, "tx_slots": [gateway_slot]}),
        ),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            interface("service", service_band, tx_power_dbm=satellite_tx_power_dbm),
            interface("feeder", KA_BAND, tx_power_dbm=satellite_tx_power_dbm),
            mobility="mob.orbit.v1",
        ),
    )
    builder.with_node("ue", "terminal", position=(0.0, 0.0, 1.5))
    builder.with_node("gw", "gateway", position=gateway_position_m)
    builder.nodes["sat-1"] = satellite_node()
    builder.with_link("ue", "rf0", "sat-1", "service", link_id="service-up", role=LinkRole.SERVICE)
    builder.with_link(
        "sat-1", "service", "ue", "rf0", link_id="service-down", role=LinkRole.SERVICE
    )
    builder.with_link("gw", "rf0", "sat-1", "feeder", link_id="feeder-up", role=LinkRole.FEEDER)
    builder.with_link("sat-1", "feeder", "gw", "rf0", link_id="feeder-down", role=LinkRole.FEEDER)
    if uplink_pps:
        builder.with_flow(
            "uplink",
            "ue",
            "gw",
            rate_pps=uplink_pps,
            packet_size_bytes=packet_size_bytes,
            mcs=mcs,
        )
    if downlink_pps:
        builder.with_flow(
            "downlink",
            "gw",
            "ue",
            rate_pps=downlink_pps,
            packet_size_bytes=packet_size_bytes,
            mcs=mcs,
        )
    return builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})


def park_link_scenario(
    *,
    duration_s: float = 0.5,
    with_constellation: bool = True,
    sender_position_m: tuple[float, float, float] = (0.0, 0.0, 1.5),
    receiver_position_m: tuple[float, float, float] = (0.0, 300.0, 1.5),
    receiver_slot: int | None = None,
    interferer_position_m: tuple[float, float, float] | None = None,
    interferer_bytes: int = 64,
    interferer_mcs: int = 0,
) -> ScenarioSpec:
    """One link ``a -> b`` between two nodes on the ground, under TDMA slots of 1 ms: ``a`` sends
    a 64-byte packet at MCS 0 in slot 0 of every frame, 704 µs on the air.

    With ``with_constellation`` the scenario names the test constellation and declares no
    satellite: every link then carries its delay of propagation, which is the distance between the
    two ends over the speed of light. With ``interferer_position_m`` a second pair ``x -> y``
    talks in the same slot — ``x`` there, ``y`` 100 m north of it — with a packet of
    ``interferer_bytes`` at ``interferer_mcs``, so that what reaches ``b`` and when is fixed by
    the distances alone.
    """
    slot = {"frame_duration_s": 0.01, "slots_per_frame": 10, "max_tx_attempts": 1}
    builder = ScenarioBuilder("park-link", duration_s=duration_s)
    builder.with_propagation("prop.log_distance.v1", exponent=3.0)
    builder.with_profiles(
        profile(
            "sender",
            NodeRole.TERMINAL,
            interface("rf0", S_BAND, stack_params={**slot, "tx_slots": [0]}),
        ),
        profile(
            "receiver",
            NodeRole.TERMINAL,
            interface(
                "rf0",
                S_BAND,
                stack_params={**slot, "tx_slots": [] if receiver_slot is None else [receiver_slot]},
            ),
        ),
    )
    builder.with_node("a", "sender", position=sender_position_m)
    builder.with_node("b", "receiver", position=receiver_position_m)
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=10.0, packet_size_bytes=64, mcs=0)
    if interferer_position_m is not None:
        # The talker's reach into ``b`` is kept whatever its strength: the pruning rule is not
        # what these scenarios are about.
        builder.with_pruning(min_i_over_n_db=-40.0)
        x, y, z = interferer_position_m
        builder.with_node("x", "sender", position=interferer_position_m)
        builder.with_node("y", "receiver", position=(x, y + 100.0, z))
        builder.with_link("x", "rf0", "y", "rf0")
        builder.with_flow(
            "talker",
            "x",
            "y",
            rate_pps=10.0,
            packet_size_bytes=interferer_bytes,
            mcs=interferer_mcs,
        )
    spec = builder.build()
    return (
        spec.model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})
        if with_constellation
        else spec
    )


def geostationary_constellation(**changes: Any) -> Constellation:
    """One satellite on the geostationary orbit, over the park's meridian for the whole run.

    The frames coincide at the start, so a satellite 120° along the equator stands over 120° east
    at the start of the simulation; as the orbit is geostationary, it stands there ever after. Its
    antenna is the one the presets take at the geostationary orbit: Set 1, whose central beam is
    pointed at the target of 45° of elevation of TR 38.821, not at the point beneath it.
    """
    shell = OrbitalShell.model_validate(
        {
            "shell_id": "equatorial",
            "altitude_km": 35786.0,
            "inclination_deg": 0.0,
            "plane_count": 1,
            "satellites_per_plane": 1,
            "phase_offset_deg": 120.0,
            **changes,
        }
    )
    return Constellation(
        constellation_id="test-geo",
        version="1.0.0",
        name="测试同步星座",
        service_band="S",
        feeder_band="Ka",
        shells=(shell,),
    )


def ground_point_of_beam(
    constellation: Constellation, beam_index: int, *, at_s: float = 0.0
) -> tuple[float, float]:
    """Where on Earth the axis of the ``beam_index``-th beam of the constellation's first
    satellite meets the ground at ``at_s``, as ``(latitude, longitude)`` in degrees: by the
    ephemeris and the layout of the beams, and by nothing of the engine. A terminal standing there
    is at the centre of that beam."""
    import math

    import numpy as np

    from wsim.engine_ref.ntn_channel import ray_from_satellite

    shell = constellation.shells[0]
    state = satellite_state(shell, 0, 0, at_s)
    layout = layout_of(constellation, shell.altitude_km, band=constellation.service_band)
    u, v = (float(value) for value in layout.boresights[beam_index])
    u_axis, v_axis, zenith = satellite_axes(state)
    towards = u * u_axis + v * v_axis - math.sqrt(1.0 - u * u - v * v) * zenith
    slant_range_m, _ = ray_from_satellite(u, v, shell.altitude_km * 1e3)
    place = state.position_m + towards * slant_range_m
    radius = float(np.linalg.norm(place))
    return (
        math.degrees(math.asin(float(place[2]) / radius)),
        math.degrees(math.atan2(float(place[1]), float(place[0]))),
    )


#: The parameter of a MAC primitive that switches on the timing of the radio interface of
#: Release 17 (N4): an object whose fields are the offsets and the processes the interface
#: declares, and whose absence keeps the engine's behaviour as it was.
NTN_TIMING = "ntn_timing"
#: A slot of the radio interface: the 15 kHz numerology of Release 17.
SLOT_S = 0.001
#: ``N_TA,offset`` and the transition times ``N_Rx-Tx`` and ``N_Tx-Rx`` of FR1, in units of
#: ``T_c`` (TS 38.211 clause 4.3.1 and Table 4.3.2-3).
FR1_OFFSET_TC = 25600
#: ``T_c``, the basic time unit of NR: ``1 / (480 kHz · 4096)`` (TS 38.211 clause 4.1).
TC_S = 1.0 / (480e3 * 4096.0)


def timed_uplink_scenario(
    *,
    duration_s: float = 0.03,
    terminals: dict[str, tuple[float, float, float]] | None = None,
    uplink_pps: float = 1000.0,
    downlink_pps: float = 0.0,
    packet_size_bytes: int = 64,
    slot_s: float = SLOT_S,
    total_prbs: int = 50,
    terminal_timing: dict[str, Any] | None = None,
    gateway_timing: dict[str, Any] | None = None,
    terminal_tx_power_dbm: float = 30.0,
    satellite_tx_power_dbm: float = BENT_PIPE_POWER_DBM,
    gateway_position_m: tuple[float, float, float] = (0.0, 0.0, 20.0),
    ground_origin: tuple[float, float] | None = None,
    residual_s: float | None = None,
    satellite: HeterogeneousNodeSpec | None = None,
    terminal_slotted: bool = False,
) -> ScenarioSpec:
    """Terminals at the park and a gateway at the park, joined through one satellite overhead by
    its ``Service Link`` and its ``Feeder Link``: a ``Transparent Payload``, one radio path.

    Each terminal sends ``uplink_pps`` packets a second to the gateway and the gateway
    ``downlink_pps`` to the first terminal, with ``mac.prb_ofdma.v1`` on both sides, in slots of
    ``slot_s``. ``terminal_timing`` is what each terminal's Radio Interface declares under
    :data:`NTN_TIMING` and ``gateway_timing`` what the gateway's does: ``{}`` switches the timing
    of Release 17 on with the values the orbit gives, and ``None`` — the default — declares
    nothing: the interface is then timed as the engine timed it before. The terminal transmits at
    ``terminal_tx_power_dbm``; the satellite feeds at ``satellite_tx_power_dbm``. The service
    band is the narrow one over which a terminal's uplink closes. A ``terminal_slotted`` terminal
    transmits in the one slot of every frame with ``mac.tdma.v1`` instead.
    """
    if terminals is None:
        terminals = {"ue": (0.0, 0.0, 1.5)}
    prb = {"slot_duration_s": slot_s, "total_prbs": total_prbs}

    def stack(declared: dict[str, Any] | None) -> dict[str, Any]:
        return dict(prb) if declared is None else {**prb, NTN_TIMING: dict(declared)}

    tdma = {"frame_duration_s": slot_s, "slots_per_frame": 1, "tx_slots": [0]}

    def slotted(declared: dict[str, Any] | None) -> dict[str, Any]:
        """A terminal that transmits in the one slot of every frame of ``slot_s``: the TDMA frame as
        a grant fixed in advance."""
        return dict(tdma) if declared is None else {**tdma, NTN_TIMING: dict(declared)}

    builder = ScenarioBuilder("timed-uplink", duration_s=duration_s)
    builder.with_propagation(NTN_PROPAGATION)
    gateway = interface(
        "rf0", KA_BAND, stack="mac.prb_ofdma.v1", stack_params=stack(gateway_timing)
    )
    gateway = gateway.model_copy(
        update={
            "antenna": gateway.antenna.model_copy(
                update={"type": "ant.directional.v1", "params": dict(WIDE_GATEWAY_DISH)}
            )
        }
    )
    builder.with_profiles(
        profile(
            "terminal",
            NodeRole.TERMINAL,
            interface(
                "rf0",
                NARROW_SERVICE_BAND,
                tx_power_dbm=terminal_tx_power_dbm,
                stack="mac.tdma.v1" if terminal_slotted else "mac.prb_ofdma.v1",
                stack_params=slotted(terminal_timing)
                if terminal_slotted
                else stack(terminal_timing),
            ),
        ),
        profile("gateway", NodeRole.GATEWAY, gateway),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            interface("service", NARROW_SERVICE_BAND, tx_power_dbm=satellite_tx_power_dbm),
            interface("feeder", KA_BAND, tx_power_dbm=satellite_tx_power_dbm),
            mobility="mob.orbit.v1",
        ),
    )
    builder.with_node("gw", "gateway", position=gateway_position_m)
    for node_id, position in terminals.items():
        builder.with_node(node_id, "terminal", position=position)
        builder.with_link(
            node_id,
            "rf0",
            "sat-1",
            "service",
            link_id=f"service-up-{node_id}",
            role=LinkRole.SERVICE,
        )
        builder.with_link(
            "sat-1",
            "service",
            node_id,
            "rf0",
            link_id=f"service-down-{node_id}",
            role=LinkRole.SERVICE,
        )
    builder.nodes["sat-1"] = satellite_node() if satellite is None else satellite
    builder.with_link("gw", "rf0", "sat-1", "feeder", link_id="feeder-up", role=LinkRole.FEEDER)
    builder.with_link("sat-1", "feeder", "gw", "rf0", link_id="feeder-down", role=LinkRole.FEEDER)
    for node_id in terminals:
        if uplink_pps:
            builder.with_flow(
                f"uplink-{node_id}",
                node_id,
                "gw",
                rate_pps=uplink_pps,
                packet_size_bytes=packet_size_bytes,
                mcs=0,
            )
    if downlink_pps:
        builder.with_flow(
            "downlink",
            "gw",
            next(iter(terminals)),
            rate_pps=downlink_pps,
            packet_size_bytes=packet_size_bytes,
            mcs=0,
        )
    spec = builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})
    changes: dict[str, Any] = {}
    if ground_origin is not None:
        changes["ground_origin"] = GroundOrigin(
            latitude_deg=ground_origin[0], longitude_deg=ground_origin[1]
        )
    if residual_s is not None:
        changes["timing_advance_residual_s"] = residual_s
    return spec.model_copy(update=changes) if changes else spec


__all__ = [
    "ANTIPODE_PHASE_DEG",
    "BENT_PIPE_POWER_DBM",
    "FR1_OFFSET_TC",
    "GATEWAY_DISH",
    "KA_BAND",
    "NARROW_SERVICE_BAND",
    "NTN_PROPAGATION",
    "NTN_TIMING",
    "SLOT_S",
    "TC_S",
    "WIDE_GATEWAY_DISH",
    "beam_index_by_the_orbits",
    "bent_pipe_scenario",
    "feeder_downlink",
    "feeder_interface",
    "geostationary_constellation",
    "ground_point_of_beam",
    "gateway_with_a_dish",
    "orbiting_constellation",
    "OVERHEAD_PHASE_DEG",
    "park_link_scenario",
    "S_BAND",
    "satellite_node",
    "satellite_profile",
    "single_pass_scenario",
    "TEST_CONSTELLATION_REF",
    "timed_uplink_scenario",
    "two_satellite_constellation",
]
