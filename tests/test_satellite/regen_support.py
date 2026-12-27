"""Builders for the tests of the ``Regenerative Payload`` and its ``Inter-Satellite Link`` s.

The constellations here are small and placed by hand, as :mod:`tests.test_satellite.support` places
its one satellite over the park: nothing reads a clock or draws a number. A constellation is made
regenerative by :func:`regenerative`, which gives it the ``Inter-Satellite Link`` s of the grid the
owner chose (Q44) and the defaults of the contract.

The grid of :func:`grid_constellation` is laid out like the first shell of Starlink — 72 planes
five degrees apart, 22 satellites to a plane — with satellite 0 of plane 0 over the park at the
start. Its neighbours are then a few hundred kilometres from it across the planes and some two
thousand along its own plane, and every pair of neighbours sees the other.
"""

from __future__ import annotations

from typing import Any

from test_engine_and_golden_phy.support import ScenarioBuilder, interface, profile

from wsim.contracts import LinkRole, LogicalLinkSpec, NodeRole, ScenarioSpec
from wsim.contracts.constellation import Constellation, InterSatelliteLinks
from wsim.contracts.models import HeterogeneousNodeSpec, OrbitSlot

from .support import (
    KA_BAND,
    NARROW_SERVICE_BAND,
    NTN_PROPAGATION,
    TEST_CONSTELLATION_REF,
    orbiting_constellation,
)

#: The band of the ``Inter-Satellite Link`` s the tests declare: Ka band, as the presets feed in.
ISL_BAND = (20e9, 100e6)
#: The links of a regenerative test constellation when none are named: the grid, in Ka band,
#: within the range limit of the contract.
LINKS = InterSatelliteLinks()

#: The radio a satellite of these tests carries on each kind of link. Its ``Feeder Link`` is a
#: radio of its own — a wide dish of 40 dBi pointed west and down, at the park from wherever the
#: grid puts the satellite — for a ``Regenerative Payload`` hands a packet on over it, where a
#: ``Transparent Payload`` radiates the transponder's output through the beams that serve the
#: ground.
SATELLITE_DISH = {
    "max_gain_db": 40.0,
    "beamwidth_3db_deg": 120.0,
    "pointing_az_deg": 180.0,
    "pointing_el_deg": -45.0,
}
SATELLITE_FEEDER_POWER_DBM = 40.0
SATELLITE_ISL_POWER_DBM = 30.0
#: The antenna of a station on the ground: a dish of 40 dBi wide enough to hold the satellites
#: that feed it, pointed halfway up the eastern sky, where the grid of the tests puts them.
STATION_DISH = {
    "max_gain_db": 40.0,
    "beamwidth_3db_deg": 120.0,
    "pointing_az_deg": 0.0,
    "pointing_el_deg": 45.0,
}
SLOT = {"frame_duration_s": 0.01, "slots_per_frame": 10, "max_tx_attempts": 1}


def regenerative(constellation: Constellation, **links: Any) -> Constellation:
    """``constellation`` with a ``Regenerative Payload`` and its ``Inter-Satellite Link`` s.

    The document is read again as a whole, so every rule of the contract holds of the copy —
    among them that a transparent payload declares no links."""
    written = constellation.model_dump(mode="json")
    written["payload"] = "regenerative"
    written["inter_satellite_links"] = {
        **InterSatelliteLinks().model_dump(mode="json"),
        **links,
    }
    return Constellation.model_validate(written)


def grid_constellation(
    *,
    satellites_per_plane: int = 22,
    plane_count: int = 72,
    phase_offset_deg: float = 30.0,
    raan_offset_deg: float = 120.0,
    inclination_deg: float = 90.0,
    with_a_regenerative_payload: bool = True,
    **links: Any,
) -> Constellation:
    """A constellation of one shell at 550 km over the park's meridian: regenerative, with the
    links of the grid in ``links``, unless ``with_a_regenerative_payload`` is false.

    With ``phase_offset_deg`` at 30°, satellite 0 of plane 0 stands over the park at the start and
    the others follow it along their planes, a full turn apart in as many equal steps.
    """
    sky = orbiting_constellation(
        phase_offset_deg,
        satellites_per_plane=satellites_per_plane,
        plane_count=plane_count,
        raan_offset_deg=raan_offset_deg,
        inclination_deg=inclination_deg,
    )
    return regenerative(sky, **links) if with_a_regenerative_payload else sky


def satellite_node(
    node_id: str, plane_index: int, satellite_index: int, *, profile_id: str = "satellite"
) -> HeterogeneousNodeSpec:
    """A ``Satellite Node`` that claims one satellite of the shell by its plane and its place in
    it."""
    return HeterogeneousNodeSpec(
        node_id=node_id,
        profile_id=profile_id,
        orbit=OrbitSlot(shell_id="polar", plane_index=plane_index, satellite_index=satellite_index),
    )


def satellite_profile(
    *, service_band: tuple[float, float] = NARROW_SERVICE_BAND, with_isl: bool = True
) -> Any:
    """A ``Satellite Node`` with a Radio Interface on each of its links — ``service``, ``feeder``
    and, with ``with_isl``, ``isl`` — each transmitting in a slot of its own, on the mobility of
    an orbit."""
    mounted = [
        interface("service", service_band, tx_power_dbm=30.0),
        interface(
            "feeder",
            KA_BAND,
            tx_power_dbm=SATELLITE_FEEDER_POWER_DBM,
            antenna="ant.directional.v1",
            antenna_params=dict(SATELLITE_DISH),
        ),
    ]
    if with_isl:
        mounted.append(interface("isl", ISL_BAND, tx_power_dbm=SATELLITE_ISL_POWER_DBM))
    return profile("satellite", NodeRole.SATELLITE, *mounted, mobility="mob.orbit.v1")


def station_profile(profile_id: str = "station") -> Any:
    """A ``Feeder Station`` on the ground that hears a satellite's feeder link on
    :data:`STATION_DISH`."""
    return profile(
        profile_id,
        NodeRole.GATEWAY,
        interface("rf0", KA_BAND, antenna="ant.directional.v1", antenna_params=dict(STATION_DISH)),
    )


def terminal_profile(tx_power_dbm: float = 30.0, slot: int = 0) -> Any:
    """A terminal that speaks to a satellite in the narrow service band, sending in ``slot`` of a
    frame of ten."""
    return profile(
        "terminal",
        NodeRole.TERMINAL,
        interface(
            "rf0",
            NARROW_SERVICE_BAND,
            tx_power_dbm=tx_power_dbm,
            stack_params={**SLOT, "tx_slots": [slot]},
        ),
    )


def isl_links(first: str, second: str) -> list[LogicalLinkSpec]:
    """The ``Inter-Satellite Link`` between two satellites, declared in both directions: the grid
    is one of two-way links, and the platform's ``Logical Link`` s are directed."""
    return [
        LogicalLinkSpec(
            link_id=f"isl:{source}>{target}",
            src_node_id=source,
            src_interface_id="isl",
            dst_node_id=target,
            dst_interface_id="isl",
            link_role=LinkRole.INTER_SATELLITE,
        )
        for source, target in ((first, second), (second, first))
    ]


def regen_bent_pipe_scenario(
    *,
    duration_s: float = 0.1,
    uplink_pps: float = 10.0,
    station_position_m: tuple[float, float, float] = (0.0, 0.0, 20.0),
) -> ScenarioSpec:
    """A terminal and a station on the ground, joined through one satellite over the park by its
    ``Service Link`` and its ``Feeder Link``.

    The terminal sends ``uplink_pps`` packets a second to the station, in slot 0 of a frame of
    ten. The satellite carries a radio on each link; the station hears the feeder link on its
    dish, pointed at the zenith. Under a ``Regenerative Payload`` the packet is judged at the
    satellite and again at the station; under a ``Transparent Payload`` once, at the station, and
    then only while the station stands in one of the satellite's beams."""
    builder = ScenarioBuilder("regen-bent-pipe", duration_s=duration_s)
    builder.with_propagation(NTN_PROPAGATION)
    builder.with_profiles(
        terminal_profile(),
        profile(
            "station",
            NodeRole.GATEWAY,
            interface(
                "rf0",
                KA_BAND,
                antenna="ant.directional.v1",
                antenna_params={
                    "max_gain_db": 40.0,
                    "beamwidth_3db_deg": 90.0,
                    "pointing_el_deg": 90.0,
                },
            ),
        ),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            interface("service", NARROW_SERVICE_BAND, tx_power_dbm=30.0),
            interface(
                "feeder",
                KA_BAND,
                tx_power_dbm=SATELLITE_FEEDER_POWER_DBM,
                antenna="ant.directional.v1",
                antenna_params=dict(SATELLITE_DISH),
            ),
            mobility="mob.orbit.v1",
        ),
    )
    builder.with_node("ue", "terminal", position=(0.0, 0.0, 1.5))
    builder.with_node("gw", "station", position=station_position_m)
    builder.nodes["sat-1"] = satellite_node("sat-1", 0, 0)
    builder.with_link("ue", "rf0", "sat-1", "service", link_id="service-up", role=LinkRole.SERVICE)
    builder.with_link("sat-1", "feeder", "gw", "rf0", link_id="feeder-down", role=LinkRole.FEEDER)
    builder.with_flow("uplink", "ue", "gw", rate_pps=uplink_pps, packet_size_bytes=64, mcs=0)
    return builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})


def grid_scenario(
    constellation: Constellation,
    *,
    satellites: dict[str, tuple[int, int]],
    isl: tuple[tuple[str, str], ...],
    fed_by: tuple[str, ...],
    serving: str,
    duration_s: float = 0.3,
    routing_interval_s: float | None = None,
    flow_to: str = "gw",
) -> ScenarioSpec:
    """A terminal at the park, served by the satellite ``serving`` over its ``Service Link``, that
    sends a packet to ``flow_to`` a hundred times a second; the satellites of the grid the test
    names; the ``Inter-Satellite Link`` s between the pairs it names, in both directions; and the
    ``Feeder Link`` s down to the station ``gw`` at the park from the satellites ``fed_by`` alone.

    The station is fed only by the satellites named, as a station with a few antennas serves the
    satellites it tracks and no other: a serving satellite not among them reaches the station over
    the grid or not at all.
    """
    builder = ScenarioBuilder("grid", duration_s=duration_s)
    builder.with_propagation(NTN_PROPAGATION)
    builder.with_profiles(terminal_profile(), station_profile(), satellite_profile())
    builder.with_node("ue", "terminal", position=(0.0, 0.0, 1.5))
    builder.with_node("gw", "station", position=(0.0, 0.0, 20.0))
    for node_id, (plane_index, satellite_index) in satellites.items():
        builder.nodes[node_id] = satellite_node(node_id, plane_index, satellite_index)
    builder.with_link("ue", "rf0", serving, "service", link_id="service-up", role=LinkRole.SERVICE)
    for first, second in isl:
        for link in isl_links(first, second):
            builder.links[link.link_id] = link
    for node_id in fed_by:
        builder.with_link(
            node_id, "feeder", "gw", "rf0", link_id=f"feeder:{node_id}>gw", role=LinkRole.FEEDER
        )
    builder.with_flow("uplink", "ue", flow_to, rate_pps=100.0, packet_size_bytes=64, mcs=0)
    spec = builder.build()
    return spec.model_copy(
        update={
            "constellation_ref": constellation.ref,
            "satellite_routing_interval_s": routing_interval_s,
        }
    )


__all__ = [
    "ISL_BAND",
    "LINKS",
    "grid_constellation",
    "grid_scenario",
    "isl_links",
    "regen_bent_pipe_scenario",
    "regenerative",
    "satellite_node",
]
