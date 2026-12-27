"""The four constellations the platform ships.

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
figures come from :mod:`wsim.engine_ref.ntn_channel`; the ``Constellation`` itself is unchanged.
"""

from __future__ import annotations

from collections.abc import Callable

from wsim.contracts.constellation import Constellation, FrequencyBand, OrbitalShell
from wsim.engine_ref.ntn_channel import (
    BAND_FREQUENCIES,
    NtnLinkParameters,
    SatelliteParameterSet,
    TerminalKind,
    band_provenance,
    payload_parameters,
    terminal_parameters,
)

#: The ids of the four presets, in the order the platform lists them.
BUILTIN_CONSTELLATION_IDS = ("starlink-gen1", "leo-1200", "meo-10000", "geo")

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
        shells=(_shell("shell-1", 1200.0, 60.0, 6, 12),),
    )


def build_meo_10000_constellation() -> Constellation:
    """A medium orbit at 10,000 km: one shell of two planes of five satellites, inclined at 55°.

    The altitude is one TR 38.811 tabulates; the rest is an assumption of the preset.
    """
    return Constellation(
        constellation_id="meo-10000",
        version=_VERSION,
        name="中轨 10000 公里",
        description="中轨星座，单一轨道壳层，高度 10000 公里；轨道面数和每颗卫星数是预设的假设值。",
        payload="transparent",
        service_band="S",
        feeder_band="Ka",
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
        shells=(_shell("equatorial", 35786.0, 0.0, 1, 1, phase_offset_deg=120.0),),
    )


#: The builders of the four presets, in the order ``BUILTIN_CONSTELLATION_IDS`` names them.
BUILTIN_CONSTELLATION_BUILDERS: tuple[ConstellationBuilder, ...] = (
    build_starlink_gen1_constellation,
    build_leo_1200_constellation,
    build_meo_10000_constellation,
    build_geo_constellation,
)


def build_builtin_constellations() -> tuple[Constellation, ...]:
    """The four presets, in the order ``BUILTIN_CONSTELLATION_IDS`` names them."""
    return tuple(builder() for builder in BUILTIN_CONSTELLATION_BUILDERS)


#: The count of beams each satellite of a preset has: 19, as in the evaluation of TR 38.821 and
#: by the decision of ADR-0015 ("A satellite has several Beams — 19 by default").
BEAM_COUNT = 19

#: The set of satellite parameters of TR 38.821 that each preset takes its antenna from, and
#: whether the report tabulates it for the preset's altitude. 3GPP tabulates the geostationary
#: orbit and the low orbits at 600 km and 1,200 km only (Tables 6.1.1.1-1 and 6.1.1.1-2).
_PAYLOAD_SOURCES: dict[str, tuple[SatelliteParameterSet, str, str]] = {
    # Starlink's shells stand at 540 to 570 km: the nearest tabulated orbit is the one at 600 km,
    # an assumption of the preset (ADR-0015 sets the Starlink preset against the 600 km cases).
    "starlink-gen1": (
        SatelliteParameterSet.SET_1,
        "LEO-600",
        "assumption: the antenna of TR 38.821 Set 1 for the orbit at 600 km, the nearest tabulated"
        " altitude to the preset's",
    ),
    "leo-1200": (
        SatelliteParameterSet.SET_1,
        "LEO-1200",
        "TR 38.821 Table 6.1.1.1-1: Set 1, tabulated for the orbit at 1,200 km",
    ),
    # No set is tabulated at 10,000 km. The geostationary aperture makes a cell of 70 km in S band
    # from that altitude, where the aperture of the low orbit would make one of 770 km.
    "meo-10000": (
        SatelliteParameterSet.SET_1,
        "GEO",
        "assumption: the antenna of TR 38.821 Set 1 for the geostationary orbit, no set being"
        " tabulated at 10,000 km",
    ),
    "geo": (
        SatelliteParameterSet.SET_1,
        "GEO",
        "TR 38.821 Table 6.1.1.1-1: Set 1, tabulated for the geostationary orbit",
    ),
}

#: The terminal a link uses in each band (TR 38.821 Table 6.1.1.1-3): the handheld in S
#: band, the VSAT in Ka band. In L band the handheld is taken, as in S band; in Ku band the VSAT,
#: as in Ka band and as Starlink's terminals are — two assumptions of the presets, the report's
#: third kind of terminal being left to be determined.
_TERMINALS: dict[FrequencyBand, tuple[TerminalKind, str]] = {
    "S": (TerminalKind.HANDHELD, "TR 38.821 Table 6.1.1.1-3: the handheld serves in S band"),
    "Ka": (TerminalKind.VSAT, "TR 38.821 Table 6.1.1.1-3: the VSAT serves in Ka band"),
    "L": (
        TerminalKind.HANDHELD,
        "assumption: the handheld of S band serves in L band, the report naming no terminal for L",
    ),
    "Ku": (
        TerminalKind.VSAT,
        "assumption: the VSAT of Ka band serves in Ku band, the report leaving its third kind of"
        " terminal to be determined",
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
    parameter_set, orbit, payload_source = _PAYLOAD_SOURCES[constellation.constellation_id]
    payload = payload_parameters(parameter_set, orbit, band)
    terminal_kind, terminal_source = _TERMINALS[band]
    frequencies = BAND_FREQUENCIES[band]
    return NtnLinkParameters(
        constellation_ref=constellation.ref,
        band=band,
        downlink_hz=frequencies.downlink_hz,
        uplink_hz=frequencies.uplink_hz,
        band_source=frequencies.source,
        altitudes_km=altitudes_km,
        payload=payload,
        payload_source=payload_source,
        terminal=terminal_parameters(terminal_kind),
        beam_count=BEAM_COUNT,
        channel_provenance=band_provenance(band),
        sources=(
            frequencies.source,
            payload_source + f" ({payload.source})",
            terminal_source,
            "ADR-0015: 19 beams to a satellite",
            "TR 38.811 Tables 6.6.1-1 and 6.6.2-1 to 6.6.2-3, "
            + band_provenance(band).value
            + " for "
            + band
            + " band",
        ),
    )
