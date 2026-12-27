"""Frozen contracts of a ``Constellation``: the satellites a Non-Terrestrial Network is made of.

A ``Constellation`` is a document of its own, as a ``TwinVenue`` is. It says which satellites
there are — in which ``Orbital Shell`` s, carrying which payload, in which bands — and where
their ``Feeder Station`` s stand. It is versioned on its own and never widens a ``ScenarioSpec``:
a constellation says what is in the sky, a scenario says what communicates. A run names the
constellation it was made with in ``RunManifest.constellation_ref``, written as
``constellation_id@version``.

An ``OrbitalShell`` is one altitude and one inclination: the planes of that orbit and the
satellites each plane carries, all alike. How the satellites of a shell are spread over it at the
start of the simulation follows from the shell's own parameters — the counts of its planes and of
its satellites to a plane, its phasing factor and its two offsets — and from nothing else; the
rule itself is mathematics, and is in :mod:`wsim.engine_ref.orbits`. One authorised orbital shell
whose planes carry different numbers of satellites — the fourth of the first Starlink generation
does — is written as two ``OrbitalShell`` s of the same altitude and inclination.

Every model is frozen, refuses a field it does not declare, and refuses a number that is NaN or
infinite. A rule that needs more than one field is a validator on its model, so that it holds
wherever the model is read — from a request, from the store, or from an imported file — and not
only where a caller remembers to check.
"""

from __future__ import annotations

import math
from typing import Any, Literal, Self

from pydantic import (
    Field,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

from wsim.contracts.twin import TwinFrozenModel

#: Where the park of the twin is assumed to stand on Earth: near 30° north and 120° east. It is an
#: assumption — the venues of the twin give positions in metres within the park, not its place on
#: Earth — and every satellite result for the park says that it was used.
PARK_LATITUDE_DEG = 30.0
PARK_LONGITUDE_DEG = 120.0

#: What a satellite does with what it receives: a `Transparent Payload` only amplifies and
#: forwards it, so that its `Service Link` and `Feeder Link` are one radio path and the `Base
#: Station` stands on the ground; a `Regenerative Payload` carries the `Base Station` on board.
PayloadKind = Literal["transparent", "regenerative"]

#: The bands a link of a constellation may use. 3GPP gives channel parameters for S and Ka only:
#: Ku is interpolated between them and L is extrapolated, and a result in either of the two says so.
FrequencyBand = Literal["L", "S", "Ku", "Ka"]

#: The two sets of satellite parameters of TR 38.821 (Tables 6.1.1.1-1 and 6.1.1.1-2), by the
#: aperture, the greatest gain and the width of the beam each gives a satellite.
AntennaParameterSet = Literal["set_1", "set_2"]

#: The three orbits TR 38.821 tabulates the satellite parameters for, and so the width of a beam
#: at each: the antenna a constellation takes is read at one of them.
AntennaOrbit = Literal["GEO", "LEO-1200", "LEO-600"]

#: The two terminals of TR 38.821 Table 6.1.1.1-3: the handheld, with one omni-directional
#: element, and the very small aperture terminal (VSAT) with an antenna of 60 cm.
TerminalKind = Literal["handheld", "vsat"]

#: The terminal a ``Service Link`` uses in each band when the constellation names none: the
#: handheld in S band and the VSAT in Ka band, as Table 6.1.1.1-3 serves them; in L band the
#: handheld and in Ku band the VSAT, the report naming a terminal for S band and Ka band only.
DEFAULT_TERMINAL_BY_BAND: dict[str, TerminalKind] = {
    "L": "handheld",
    "S": "handheld",
    "Ku": "vsat",
    "Ka": "vsat",
}

#: The count of beams a satellite has when the constellation names none: 19, as in the evaluation
#: of TR 38.821 and by the decision of ADR-0015 ("Beams").
DEFAULT_BEAM_COUNT = 19

#: The pattern the ``Inter-Satellite Link`` s of a constellation form: the grid the owner chose
#: (Q44) — a link to each of a satellite's two neighbours in its own orbital plane and to one in
#: each adjacent plane.
InterSatellitePattern = Literal["grid"]

#: How far apart two satellites may stand for an ``Inter-Satellite Link`` to join them, in
#: kilometres, when the constellation names no limit: the range from horizon to horizon of a low
#: orbit, about 5,400 km at 550 km. An assumption — the range of the links of a constellation in
#: service is not public — and a parameter of the constellation (the convention of the record's
#: fourth round).
DEFAULT_INTER_SATELLITE_RANGE_LIMIT_KM = 5000.0

#: The gain of the antenna at each end of an ``Inter-Satellite Link``, in dBi, when the
#: constellation names none. An assumption: a steerable aperture that closes the link over the
#: ranges of the grid, as the links are ideal — no fading — by the same convention.
DEFAULT_INTER_SATELLITE_ANTENNA_GAIN_DB = 40.0


def _is_a_hexagonal_count(count: int) -> bool:
    """Whether ``count`` beams make whole tiers about a central beam: ``1 + 3·t·(t + 1)``."""
    tiers = round((math.sqrt(12.0 * count - 3.0) - 3.0) / 6.0) if count >= 1 else 0
    return count >= 1 and count == 1 + 3 * tiers * (tiers + 1)


class ConstellationFrozenModel(TwinFrozenModel):
    """A frozen model of the constellation contracts, which also refuses a number that is not
    finite."""


class OrbitalShell(ConstellationFrozenModel):
    """One ring of a ``Constellation``: the ``Orbit`` s of one altitude and one inclination.

    ``altitude_km`` is the height above the Earth, which is a sphere of 6,371 km, and
    ``inclination_deg`` the angle between the orbital plane and the equator, from 0 (an equatorial
    orbit) to 180 (a retrograde one). The shell has ``plane_count`` orbital planes, spaced evenly
    in right ascension from ``raan_offset_deg``, and each carries ``satellites_per_plane``
    satellites, spaced evenly along the plane.

    Where each satellite is at the start of the simulation follows from these fields alone. The
    first satellite of the first plane starts at ``phase_offset_deg`` along its orbit; the
    satellites of one plane are a full turn apart in ``satellites_per_plane`` equal steps; and the
    pattern turns by ``phasing_factor_f`` steps of that size from each plane to the next — the
    phasing factor of a Walker delta pattern, from zero to one less than the number of planes. A
    phasing factor of zero starts every plane at the same place along the orbit.
    """

    shell_id: str = Field(min_length=1)
    altitude_km: PositiveFloat
    inclination_deg: float = Field(ge=0.0, le=180.0)
    plane_count: PositiveInt
    satellites_per_plane: PositiveInt
    phasing_factor_f: NonNegativeInt = 0
    raan_offset_deg: float = 0.0
    """Right ascension of the first plane, in degrees, at the start of the simulation."""
    phase_offset_deg: float = 0.0
    """Where along its orbit the first satellite of the first plane is at the start, in degrees."""

    @property
    def satellite_count(self) -> int:
        """How many ``Satellite Node`` s the shell carries."""
        return self.plane_count * self.satellites_per_plane

    @model_validator(mode="after")
    def _its_phasing_factor_names_a_step_of_the_pattern(self) -> Self:
        if self.phasing_factor_f >= self.plane_count:
            raise ValueError(
                "phasing_factor_f turns the pattern by whole steps from each plane to the next, so"
                f" it is less than plane_count: {self.phasing_factor_f} is not below"
                f" {self.plane_count}"
            )
        return self


class FeederStation(ConstellationFrozenModel):
    """A ``Feeder Station``: the station on the ground whose antenna a satellite reaches over a
    ``Feeder Link``. It stands at ``latitude_deg`` north and ``longitude_deg`` east, on the
    surface of the Earth."""

    station_id: str = Field(min_length=1)
    name: str = ""
    latitude_deg: float = Field(ge=-90.0, le=90.0)
    longitude_deg: float = Field(ge=-180.0, le=180.0)


#: The ``Feeder Station`` a constellation has when it names none: one, in the city of the park.
PARK_FEEDER_STATION = FeederStation(
    station_id="feeder-park",
    name="园区城市信关站",
    latitude_deg=PARK_LATITUDE_DEG,
    longitude_deg=PARK_LONGITUDE_DEG,
)


class InterSatelliteLinks(ConstellationFrozenModel):
    """The ``Inter-Satellite Link`` s of a ``Constellation`` whose payload is regenerative: the
    pattern they form and what each link is (ADR-0015, "Inter-satellite links and their routing";
    Q44; the convention of the record's fourth round).

    A ``Regenerative Payload`` uses the links and a ``Transparent Payload`` does not, so a
    constellation declares them only with the former. In the ``grid`` pattern a satellite is
    joined to its two neighbours in its own orbital plane and to one in each adjacent plane, and a
    link stands only while the two satellites can see each other — the Earth is not between them
    — and lie within ``range_limit_km``. The links are ideal: no fading, the delay of their range,
    and the free space loss of TR 38.811 in ``band``; ``antenna_gain_db`` is the gain of the
    antenna at each end, pointed at the other. The capacity of a link is the bandwidth of the
    Radio Interface that carries it, as for any link of the platform.
    """

    pattern: InterSatellitePattern = "grid"
    band: FrequencyBand = "Ka"
    range_limit_km: PositiveFloat = DEFAULT_INTER_SATELLITE_RANGE_LIMIT_KM
    antenna_gain_db: float = Field(
        default=DEFAULT_INTER_SATELLITE_ANTENNA_GAIN_DB, ge=0.0, allow_inf_nan=False
    )


class Constellation(ConstellationFrozenModel):
    """A named set of ``Satellite Node`` s in one or more ``Orbital Shell`` s, defined apart from
    the ``ScenarioSpec`` that says what communicates through it.

    Every satellite of the constellation carries the same ``payload``. Its `Service Link` s to the
    terminals use ``service_band`` and its `Feeder Link` s to the ground use ``feeder_band``. The
    stations those links reach are ``feeder_stations``; a constellation that names none has one,
    in the city of the park — the default the owner chose, which a preset may replace by any
    number of stations anywhere.

    A station on the ground sees a satellite of the constellation while it stands at least
    ``min_elevation_deg`` above the station's horizon: 10°, the lowest elevation TR 38.811
    evaluates a terminal at.

    A satellite has ``beam_count`` ``Beam`` s — 19 by default, in whole tiers about a central beam
    as TR 38.821 lays them out — and each beam is a cell with its own ``Physical Resource Block``
    s. The antenna they come from is the set of TR 38.821 ``antenna_parameter_set`` names, read at
    the orbit ``antenna_orbit`` names; when the constellation names no orbit, it is the one the
    report tabulates nearest to each ``Orbital Shell``'s altitude. The beams move with the
    satellite (ADR-0015, "Beams"; Q51). The terminals its ``Service Link`` s serve are of the kind
    ``terminal_kind``; when the constellation names none, each band has the terminal the report
    serves it with — the handheld in S and L band, the VSAT in Ku and Ka band.

    ``inter_satellite_links`` declares the ``Inter-Satellite Link`` s of a ``Regenerative
    Payload``; ``None`` declares none, and is then left out of what the constellation writes, so
    that a constellation written before the links keeps the digest it had.
    """

    constellation_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    name: str = Field(min_length=1, pattern=r"\S")
    description: str = ""
    payload: PayloadKind = "transparent"
    service_band: FrequencyBand
    feeder_band: FrequencyBand
    shells: tuple[OrbitalShell, ...] = Field(min_length=1)
    feeder_stations: tuple[FeederStation, ...] = (PARK_FEEDER_STATION,)
    min_elevation_deg: float = Field(default=10.0, ge=0.0, lt=90.0)
    beam_count: int = Field(default=DEFAULT_BEAM_COUNT, ge=1)
    antenna_parameter_set: AntennaParameterSet = "set_1"
    antenna_orbit: AntennaOrbit | None = None
    terminal_kind: TerminalKind | None = None
    inter_satellite_links: InterSatelliteLinks | None = None

    @model_serializer(mode="wrap")
    def _leave_out_the_links_it_does_not_declare(
        self, handler: SerializerFunctionWrapHandler
    ) -> Any:
        written = handler(self)
        if self.inter_satellite_links is None and isinstance(written, dict):
            written.pop("inter_satellite_links", None)
        return written

    def terminal_in(self, band: FrequencyBand) -> TerminalKind:
        """The kind of terminal a ``Service Link`` of the constellation uses in ``band``."""
        if self.terminal_kind is not None:
            return self.terminal_kind
        return DEFAULT_TERMINAL_BY_BAND[band]

    @model_validator(mode="after")
    def _its_beams_make_whole_tiers_about_a_centre(self) -> Self:
        if not _is_a_hexagonal_count(self.beam_count):
            raise ValueError(
                f"{self.beam_count} beams do not make whole tiers about a centre: a satellite's"
                " beams are laid out as TR 38.821 Table 6.1.1.1-4 lays them, 1 + 3·t·(t + 1) of"
                " them — 1, 7, 19, 37 and so on"
            )
        return self

    @property
    def satellite_count(self) -> int:
        """How many ``Satellite Node`` s the whole constellation carries."""
        return sum(shell.satellite_count for shell in self.shells)

    @property
    def is_regenerative(self) -> bool:
        """Whether the constellation's satellites carry a ``Regenerative Payload``."""
        return self.payload == "regenerative"

    @model_validator(mode="after")
    def _its_inter_satellite_links_need_a_regenerative_payload(self) -> Self:
        if self.inter_satellite_links is not None and not self.is_regenerative:
            raise ValueError(
                "a Constellation declares inter_satellite_links only with a Regenerative Payload:"
                " a Transparent Payload only amplifies and forwards what it receives, to the"
                " ground, and uses no Inter-Satellite Link"
            )
        return self

    @property
    def ref(self) -> str:
        """The constellation as a run names it: ``constellation_id@version``."""
        return f"{self.constellation_id}@{self.version}"

    @model_validator(mode="after")
    def _its_shells_and_its_stations_do_not_share_a_name(self) -> Self:
        for section, names in (
            ("shells", [shell.shell_id for shell in self.shells]),
            ("feeder_stations", [station.station_id for station in self.feeder_stations]),
        ):
            duplicated = sorted({name for name in names if names.count(name) > 1})
            if duplicated:
                raise ValueError(
                    f"the constellation's {section} hold duplicate ids, and an id names one thing:"
                    f" {', '.join(duplicated)}"
                )
        return self


# A ``BuildPlan`` carries the ``Constellation`` a scenario named, and a ``RunManifest`` names the
# payload of its satellites, and both name them as strings: the models of the twin import those of
# the platform, and this module theirs, so neither could name the class when it was defined. They
# are bound here, once the classes exist.
from wsim.contracts.models import BuildPlan, RunManifest  # noqa: E402

BuildPlan.model_rebuild(_types_namespace={"Constellation": Constellation})
RunManifest.model_rebuild(_types_namespace={"PayloadKind": PayloadKind})
