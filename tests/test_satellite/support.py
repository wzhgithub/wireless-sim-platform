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

from wsim.contracts import LinkRole, NodeProfile, NodeRole, ScenarioSpec
from wsim.contracts.constellation import Constellation, OrbitalShell
from wsim.contracts.models import HeterogeneousNodeSpec, OrbitSlot
from wsim.engine_ref.beams import layout_of, satellite_axes, uv_coordinates
from wsim.engine_ref.orbits import satellite_state

#: ``(center_hz, bandwidth_hz)`` of the service link the tests use: S band, where the figures
#: of 3GPP are.
S_BAND = (2e9, 20e6)
#: The test constellation, as a run names it.
TEST_CONSTELLATION_REF = "test-orbit@1.0.0"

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


__all__ = [
    "ANTIPODE_PHASE_DEG",
    "beam_index_by_the_orbits",
    "OVERHEAD_PHASE_DEG",
    "S_BAND",
    "TEST_CONSTELLATION_REF",
    "satellite_node",
    "satellite_profile",
    "single_pass_scenario",
    "two_satellite_constellation",
    "orbiting_constellation",
]
