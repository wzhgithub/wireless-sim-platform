"""The constellations the platform ships: four the owner chose, and one of them with a
``Regenerative Payload``.

They are the four the owner chose for the satellite line (ADR-0015): the first generation of
Starlink as it was authorised, a low orbit at 1,200 km, a medium orbit at 10,000 km and the
geostationary orbit at 35,786 km. The last three sit at the altitudes 3GPP publishes figures for
(TR 38.811, TR 38.821), so that what the model makes of them can be set against a published number.

Every builder here is plain deterministic code: it reads no clock, no file and no unseeded random
generator, so the platform ships the same documents on every host, and a constellation built twice
has one digest. To change one — more ``Feeder Station`` s, another band, a ``Regenerative
Payload`` — make a copy of it with ``model_copy`` and change the copy; the preset itself is the
reference.

What is assumed, because it is not public, is marked so on the preset that assumes it:

- Starlink's `Service Link` is in Ku band; the band of its `Feeder Link`, the payload of its
  satellites and the right ascensions of the planes of its fourth orbital shell are not public.
  The preset takes its `Feeder Link` to be in Ka band, its payload to be transparent, and the
  four planes of 43 satellites of the fourth orbital shell to stand between the six planes of 58.
- The three constellations at the altitudes of 3GPP serve in S band, the band of the report's
  Doppler figures, and feed in Ka band. The reports tabulate Ka band as well: a copy of a preset
  with ``service_band="Ka"`` is the Ka-band case.

The numbers a ``Service Link`` of a preset uses in a band — its frequencies, its antenna, its
terminal and its count of beams — are had from :func:`service_link_parameters`, with the source of
every figure and every assumption, so that a result can say what it used. The models and the
figures come from :mod:`wsim.engine_ref.ntn_channel`. What the constellation itself says of its
antenna — the set of TR 38.821 and the orbit it is read at, and the count of its beams — is on the
``Constellation``, so that the engine lays the beams of a preset's satellites out as the preset
does (ADR-0015, "Beams").
"""

from __future__ import annotations

from collections.abc import Callable

from wsim.contracts.constellation import (
    Constellation,
    FrequencyBand,
    InterSatelliteLinks,
    OrbitalShell,
)
from wsim.engine_ref.beams import nearest_tabulated_orbit
from wsim.engine_ref.ntn_channel import (
    BAND_FREQUENCIES,
    CALIBRATION_ORBIT_ALTITUDES_KM,
    NtnLinkParameters,
    SatelliteParameterSet,
    TerminalKind,
    band_provenance,
    payload_parameters,
    terminal_parameters,
)

#: The ids of the five presets, in the order the platform lists them: the four the owner chose,
#: and the first of them again with a ``Regenerative Payload`` and its ``Inter-Satellite Link`` s.
BUILTIN_CONSTELLATION_IDS = (
    "starlink-gen1",
    "leo-1200",
    "meo-10000",
    "geo",
    "starlink-gen1-regenerative",
)

ConstellationBuilder = Callable[[], Constellation]

_VERSION = "1.0.0"


def _shell(
    shell_id: str,
    altitude_km: float,
    inclination_deg: float,
    planes: int,
    satellites_to_a_plane: int,
    **changes: float,
) -> OrbitalShell:
    return OrbitalShell.model_validate(
        {
            "shell_id": shell_id,
            "altitude_km": altitude_km,
            "inclination_deg": inclination_deg,
            "plane_count": planes,
            "satellites_per_plane": satellites_to_a_plane,
            **changes,
        }
    )


def build_starlink_gen1_constellation() -> Constellation:
    """The first generation of Starlink as it was authorised: 4,408 satellites in four orbital
    shells.

    Three of the orbital shells are each one ``Orbital Shell``. The fourth, at 560 km and 97.6°,
    carries 58 satellites in six of its planes and 43 in the other four, so it is two shells of
    one altitude and one inclination: the planes of the second group stand at 45° from those of
    the first, an assumption, which keeps all ten planes apart.
    """
    return Constellation(
        constellation_id="starlink-gen1",
        version=_VERSION,
        name="星链第一代（授权轨道）",
        description="星链第一代星座，按公开授权的四个轨道壳层建成，共 4,408 颗卫星。",
        payload="transparent",
        service_band="Ku",
        feeder_band="Ka",
        antenna_orbit="LEO-600",
        shells=(
            _shell("shell-550-53", 550.0, 53.0, 72, 22),
            _shell("shell-540-53.2", 540.0, 53.2, 72, 22),
            _shell("shell-570-70", 570.0, 70.0, 36, 20),
            _shell("shell-560-97.6-a", 560.0, 97.6, 6, 58),
            _shell("shell-560-97.6-b", 560.0, 97.6, 4, 43, raan_offset_deg=45.0),
        ),
    )


def build_leo_1200_constellation() -> Constellation:
    """A low orbit at 1,200 km: one shell of six planes of twelve satellites, inclined at 60°.

    The altitude is one 3GPP evaluates; the number of planes, the satellites to a plane and the
    inclination are an assumption of the preset, chosen small enough to draw and to follow.
    """
    return Constellation(
        constellation_id="leo-1200",
        version=_VERSION,
        name="低轨 1200 公里",
        description="低轨星座，单一轨道壳层，高度 1200 公里；轨道面数和每颗卫星数是预设的假设值。",
        payload="transparent",
        service_band="S",
        feeder_band="Ka",
        antenna_orbit="LEO-1200",
        shells=(_shell("shell-1", 1200.0, 60.0, 6, 12),),
    )


def build_meo_10000_constellation() -> Constellation:
    """A medium orbit at 10,000 km: one shell of two planes of five satellites, inclined at 55°.

    The altitude is one TR 38.811 tabulates; the rest is an assumption of the preset. The antenna
    is that of TR 38.821 Set 1 for the geostationary orbit, no set being tabulated at 10,000 km:
    from that altitude its aperture makes a cell of 70 km in S band, where the aperture of the low
    orbit would make one of 770 km.
    """
    return Constellation(
        constellation_id="meo-10000",
        version=_VERSION,
        name="中轨 10000 公里",
        description="中轨星座，单一轨道壳层，高度 10000 公里；轨道面数和每颗卫星数是预设的假设值。",
        payload="transparent",
        service_band="S",
        feeder_band="Ka",
        antenna_orbit="GEO",
        shells=(_shell("shell-1", 10000.0, 55.0, 2, 5),),
    )


def build_geo_constellation() -> Constellation:
    """The geostationary orbit at 35,786 km: one satellite, in the equatorial plane, started over
    the meridian of the park.

    Over the spherical Earth of the model a circular orbit at this altitude goes round in
    86,142 s, a little quicker than the Earth's turning, so the satellite drifts east along the
    equator by about a tenth of a degree a day: over the minutes of an experiment it stands where
    it was put, and over days it does not.
    """
    return Constellation(
        constellation_id="geo",
        version=_VERSION,
        name="同步轨道 35786 公里",
        description="同步轨道星座，一颗卫星，位于园区所在经度的赤道上空。",
        payload="transparent",
        service_band="S",
        feeder_band="Ka",
        antenna_orbit="GEO",
        shells=(_shell("equatorial", 35786.0, 0.0, 1, 1, phase_offset_deg=120.0),),
    )


#: The count of beams each satellite of a preset has: 19, as in the evaluation of TR 38.821 and
#: by the decision of ADR-0015 ("A satellite has several Beams — 19 by default"). It is the
#: ``Constellation``'s own default.
BEAM_COUNT = 19


def build_starlink_gen1_regenerative_constellation() -> Constellation:
    """The first generation of Starlink again, with a ``Regenerative Payload`` and its ``Inter-
    Satellite Link`` s in the grid the owner chose (ADR-0015; Q28, Q29, Q44).

    The orbital shells are those of :func:`build_starlink_gen1_constellation`. Every satellite
    carries its ``Base Station`` on board and may hand a packet on over an ``Inter-Satellite Link``
    to a neighbour in its own plane or in an adjacent plane. What is assumed, because it is not
    public, is marked so: the links are taken to be radio links in Ka band at 20 GHz, within
    5,000 km, between antennas of 40 dBi at each end — the defaults of the contract — where the
    links in service are believed to be optical. A scenario declares which of the links it uses;
    the compiler checks that each joins two neighbours of the grid.
    """
    transparent = build_starlink_gen1_constellation()
    return Constellation.model_validate(
        {
            **transparent.model_dump(mode="json"),
            "constellation_id": "starlink-gen1-regenerative",
            "name": "星链第一代（星上再生，星间链路）",
            "description": (
                "星链第一代星座，按公开授权的四个轨道壳层建成，共 4,408 颗卫星；"
                "卫星携带星上再生载荷，"
                "星间按网格拓扑以星间链路相连。星间链路的频段、距离上限和天线增益是预设的假设值。"
            ),
            "payload": "regenerative",
            "inter_satellite_links": InterSatelliteLinks().model_dump(mode="json"),
        }
    )


#: The builders of the four presets, in the order ``BUILTIN_CONSTELLATION_IDS`` names them.
BUILTIN_CONSTELLATION_BUILDERS: tuple[ConstellationBuilder, ...] = (
    build_starlink_gen1_constellation,
    build_leo_1200_constellation,
    build_meo_10000_constellation,
    build_geo_constellation,
    build_starlink_gen1_regenerative_constellation,
)


def build_builtin_constellations() -> tuple[Constellation, ...]:
    """The presets, in the order ``BUILTIN_CONSTELLATION_IDS`` names them."""
    return tuple(builder() for builder in BUILTIN_CONSTELLATION_BUILDERS)


def payload_source(constellation: Constellation) -> str:
    """Where the antenna of ``constellation`` comes from, and whether TR 38.821 tabulates it for
    the constellation's altitudes or the preset assumes it.

    The constellation names the set of the report its antenna is and the orbit that set is read at.
    When that orbit's altitude is one of the constellation's own, the report tabulates the antenna
    for it; otherwise the antenna is an assumption of the preset — Starlink's shells stand at 540
    to 570 km and take the antenna of the orbit at 600 km, the nearest tabulated, and no set is
    tabulated at 10,000 km, where the geostationary antenna is taken. A constellation that names no
    orbit is read at the tabulated orbit nearest each altitude.
    """
    table = "6.1.1.1-1" if constellation.antenna_parameter_set == "set_1" else "6.1.1.1-2"
    name = "Set 1" if constellation.antenna_parameter_set == "set_1" else "Set 2"
    altitudes = ", ".join(
        f"{altitude_km:g}"
        for altitude_km in sorted({shell.altitude_km for shell in constellation.shells})
    )
    orbit = constellation.antenna_orbit
    if orbit is None:
        orbit = nearest_tabulated_orbit(min(shell.altitude_km for shell in constellation.shells))
    tabulated_km = CALIBRATION_ORBIT_ALTITUDES_KM[orbit]
    if all(abs(shell.altitude_km - tabulated_km) < 1e-9 for shell in constellation.shells):
        return f"TR 38.821 Table {table}: {name}, tabulated for the orbit at {tabulated_km:g} km"
    return (
        f"assumption: the antenna of TR 38.821 {name} for the orbit at {tabulated_km:g} km, no set"
        f" being tabulated at {altitudes} km"
    )


#: The source of the terminal a link uses in each band (TR 38.821 Table 6.1.1.1-3): the handheld
#: in S band, the VSAT in Ka band. In L band the handheld is taken, as in S band; in Ku band the
#: VSAT, as in Ka band and as Starlink's terminals are — two assumptions of the presets, the
#: report's third kind of terminal being left to be determined. Which one a constellation uses is
#: the ``Constellation``'s own ``terminal_in``.
_TERMINAL_SOURCES: dict[str, str] = {
    "handheld": "TR 38.821 Table 6.1.1.1-3: the handheld serves in S band",
    "vsat": "TR 38.821 Table 6.1.1.1-3: the VSAT serves in Ka band",
}
_TERMINAL_SOURCES_BY_BAND: dict[FrequencyBand, str] = {
    "S": _TERMINAL_SOURCES["handheld"],
    "Ka": _TERMINAL_SOURCES["vsat"],
    "L": "assumption: the handheld of S band serves in L band, the report naming no terminal for L",
    "Ku": (
        "assumption: the VSAT of Ka band serves in Ku band, the report leaving its third kind of"
        " terminal to be determined"
    ),
}


def service_link_parameters(
    constellation: Constellation, *, band: FrequencyBand
) -> NtnLinkParameters:
    """The numbers the `Service Link` s of ``constellation`` use in ``band``, each with its source,
    so that a result can say what it used.

    The frequencies are those of ``BAND_FREQUENCIES`` of :mod:`wsim.engine_ref.ntn_channel`.
    ``payload`` is the set of TR 38.821 the preset takes its antenna from, which holds for every
    shell of the constellation; ``altitudes_km`` lists the altitudes of its shells, each of which
    makes its own footprint with that antenna.
    """
    altitudes_km = tuple(sorted({shell.altitude_km for shell in constellation.shells}))
    parameter_set = SatelliteParameterSet(constellation.antenna_parameter_set)
    orbit = constellation.antenna_orbit or nearest_tabulated_orbit(altitudes_km[0])
    payload = payload_parameters(parameter_set, orbit, band)
    source = payload_source(constellation)
    terminal_kind = TerminalKind(constellation.terminal_in(band))
    terminal_source = (
        _TERMINAL_SOURCES[terminal_kind.value]
        if constellation.terminal_kind is not None
        else _TERMINAL_SOURCES_BY_BAND[band]
    )
    frequencies = BAND_FREQUENCIES[band]
    return NtnLinkParameters(
        constellation_ref=constellation.ref,
        band=band,
        downlink_hz=frequencies.downlink_hz,
        uplink_hz=frequencies.uplink_hz,
        band_source=frequencies.source,
        altitudes_km=altitudes_km,
        payload=payload,
        payload_source=source,
        terminal=terminal_parameters(terminal_kind),
        beam_count=constellation.beam_count,
        channel_provenance=band_provenance(band),
        sources=(
            frequencies.source,
            source + f" ({payload.source})",
            terminal_source,
            "ADR-0015: 19 beams to a satellite"
            if constellation.beam_count == BEAM_COUNT
            else f"the constellation's {constellation.beam_count} beams to a satellite",
            "TR 38.811 Tables 6.6.1-1 and 6.6.2-1 to 6.6.2-3, "
            + band_provenance(band).value
            + " for "
            + band
            + " band",
        ),
    )
