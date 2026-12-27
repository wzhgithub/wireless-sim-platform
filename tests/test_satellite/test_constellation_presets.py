"""The four constellations the platform ships, as code under ``presets_examples``.

They are the four the owner chose (Q33, ADR-0015): the first generation of Starlink as it was
authorised, a low orbit at 1,200 km, a medium orbit at 10,000 km and the geostationary orbit. Each
is a ``Constellation`` the contracts validate, each built twice has one digest, and each is a
document the exported schema of a constellation accepts.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from presets_examples.constellations import (
    BUILTIN_CONSTELLATION_IDS,
    build_builtin_constellations,
    build_geo_constellation,
    build_leo_1200_constellation,
    build_meo_10000_constellation,
    build_starlink_gen1_constellation,
    build_starlink_gen1_regenerative_constellation,
)
from wsim.contracts import sha256_canonical
from wsim.contracts.constellation import (
    PARK_FEEDER_STATION,
    PARK_LATITUDE_DEG,
    PARK_LONGITUDE_DEG,
    Constellation,
)
from wsim.engine_ref.orbits import is_visible, satellite_state, to_local_frame

SCHEMAS_DIR = Path(__file__).resolve().parents[2] / "schemas"


def schema_of(filename: str) -> dict[str, Any]:
    """One exported JSON Schema, as the console and an external tool read it."""
    schema: dict[str, Any] = json.loads((SCHEMAS_DIR / filename).read_text(encoding="utf-8"))
    return schema


STARLINK_GEN1_SHELLS: list[tuple[float, float, int, int, int]] = [
    # altitude km, inclination, planes, satellites to a plane, satellites in all
    (550.0, 53.0, 72, 22, 1584),
    (540.0, 53.2, 72, 22, 1584),
    (570.0, 70.0, 36, 20, 720),
    (560.0, 97.6, 6, 58, 348),
    (560.0, 97.6, 4, 43, 172),
]

#: How the five ``Orbital Shell`` s of the preset are named: for the altitude and the inclination
#: each is, and the two of one altitude and one inclination apart. The glossary sets ``layer``
#: aside for an ``Orbital Shell``, so no id carries it.
STARLINK_GEN1_SHELL_IDS = (
    "shell-550-53",
    "shell-540-53.2",
    "shell-570-70",
    "shell-560-97.6-a",
    "shell-560-97.6-b",
)


def shells_of(constellation: Constellation) -> list[tuple[float, float, int, int, int]]:
    return [
        (
            shell.altitude_km,
            shell.inclination_deg,
            shell.plane_count,
            shell.satellites_per_plane,
            shell.satellite_count,
        )
        for shell in constellation.shells
    ]


def test_starlinks_first_generation_is_the_four_orbital_shells_it_was_authorised_as() -> None:
    starlink = build_starlink_gen1_constellation()

    assert shells_of(starlink) == STARLINK_GEN1_SHELLS
    assert tuple(shell.shell_id for shell in starlink.shells) == STARLINK_GEN1_SHELL_IDS
    assert sum(shell[4] for shell in STARLINK_GEN1_SHELLS) == starlink.satellite_count == 4408
    # The four orbital shells the owner named: the fourth carries two counts of satellites to a
    # plane, and so is two shells here.
    assert len({(shell[0], shell[1]) for shell in shells_of(starlink)}) == 4
    assert (starlink.constellation_id, starlink.version) == ("starlink-gen1", "1.0.0")
    assert starlink.name


def test_starlinks_first_generation_serves_ku_through_a_transparent_payload_and_feeds_in_ka() -> (
    None
):
    starlink = build_starlink_gen1_constellation()

    assert (starlink.payload, starlink.service_band, starlink.feeder_band) == (
        "transparent",
        "Ku",
        "Ka",
    )
    assert starlink.feeder_stations == (PARK_FEEDER_STATION,)


def test_the_two_groups_of_the_polar_shell_do_not_share_a_plane() -> None:
    """The orbital shell at 97.6° is six planes of 58 satellites and four of 43. The filing gives
    the counts; where the four stand among the six is an assumption of the preset, and it keeps
    all ten planes apart."""
    starlink = build_starlink_gen1_constellation()
    ascensions = [
        round(shell.raan_offset_deg + 360.0 * plane / shell.plane_count, 6)
        for shell in starlink.shells[-2:]
        for plane in range(shell.plane_count)
    ]

    assert len(ascensions) == len(set(ascensions)) == 10


@pytest.mark.parametrize(
    "build",
    [
        build_starlink_gen1_constellation,
        build_leo_1200_constellation,
        build_meo_10000_constellation,
        build_geo_constellation,
    ],
    ids=lambda build: build.__name__,
)
def test_a_preset_is_a_constellation_that_validates_and_builds_to_one_digest(
    build: Callable[[], Constellation],
) -> None:
    first = build()
    second = build()

    assert first == Constellation.model_validate_json(first.model_dump_json())
    assert first == second
    assert sha256_canonical(first) == sha256_canonical(second)
    assert first.name and first.constellation_id and first.version
    assert first.ref == f"{first.constellation_id}@{first.version}"
    assert first.satellite_count >= 1


@pytest.mark.parametrize(
    "build",
    [
        build_starlink_gen1_constellation,
        build_leo_1200_constellation,
        build_meo_10000_constellation,
        build_geo_constellation,
    ],
    ids=lambda build: build.__name__,
)
def test_a_preset_validates_against_the_exported_schema_of_a_constellation(
    build: Callable[[], Constellation],
) -> None:
    """``schemas/constellation.schema.json`` is the contract a tool outside Python reads a
    constellation by, as the console reads a ``Twin Venue`` by its schema. Each of the four presets,
    written as the platform writes it, is a document that file accepts — and it is the preset: what
    the file accepted reads back as the constellation that was written."""
    document = build().model_dump(mode="json")

    jsonschema.validate(instance=document, schema=schema_of("constellation.schema.json"))
    assert Constellation.model_validate(document) == build()


def test_the_four_presets_are_the_four_altitudes_3gpp_publishes_figures_for() -> None:
    leo, meo, geo = (
        build_leo_1200_constellation(),
        build_meo_10000_constellation(),
        build_geo_constellation(),
    )

    assert [shell.altitude_km for shell in leo.shells] == [1200.0]
    assert [shell.altitude_km for shell in meo.shells] == [10000.0]
    assert [shell.altitude_km for shell in geo.shells] == [35786.0]
    assert BUILTIN_CONSTELLATION_IDS == (
        "starlink-gen1",
        "leo-1200",
        "meo-10000",
        "geo",
        "starlink-gen1-regenerative",
    )
    assert [item.constellation_id for item in build_builtin_constellations()] == list(
        BUILTIN_CONSTELLATION_IDS
    )
    assert len({item.ref for item in build_builtin_constellations()}) == 5


def test_the_geostationary_satellite_hangs_over_the_park_and_is_seen_from_it() -> None:
    """One satellite, in the equatorial plane, started over the meridian of the park: from the
    park it stands high in the south, well above any mask, at every instant of a run."""
    geo = build_geo_constellation()
    [shell] = geo.shells

    assert (shell.inclination_deg, shell.plane_count, shell.satellites_per_plane) == (0.0, 1, 1)
    state = satellite_state(shell, 0, 0, 0.0)
    assert to_local_frame(state.position_m, 0.0, PARK_LONGITUDE_DEG)[2] == pytest.approx(
        35786e3, rel=1e-9
    )
    assert is_visible(state, PARK_LATITUDE_DEG, PARK_LONGITUDE_DEG, min_elevation_deg=10.0)
    assert is_visible(
        satellite_state(shell, 0, 0, 3600.0),
        PARK_LATITUDE_DEG,
        PARK_LONGITUDE_DEG,
        min_elevation_deg=10.0,
    )


def test_every_preset_reaches_the_park_from_one_of_its_satellites_at_some_time() -> None:
    """A preset is of no use to the park if none of its satellites ever rises over it. Within a
    quarter of an hour one of the satellites of each preset's first shell, looked at a dozen of
    its planes and a handful of satellites to a plane, stands above 10° over the park."""
    for constellation in build_builtin_constellations():
        shell = constellation.shells[0]
        planes = range(0, shell.plane_count, max(1, shell.plane_count // 12))
        places = range(0, shell.satellites_per_plane, max(1, shell.satellites_per_plane // 8))
        seen = any(
            is_visible(
                satellite_state(shell, plane, index, float(second)),
                PARK_LATITUDE_DEG,
                PARK_LONGITUDE_DEG,
                min_elevation_deg=10.0,
            )
            for second in range(0, 900, 10)
            for plane in planes
            for index in places
        )

        assert seen, constellation.constellation_id


def test_the_regenerative_preset_is_starlink_with_its_links_at_the_defaults_of_the_contract() -> (
    None
):
    """The fifth preset is the first generation of Starlink under the same sky, with a
    ``Regenerative Payload`` and the grid of links the owner chose (Q44): in Ka band, within
    5,000 km, between antennas of 40 dBi — the contract's defaults, each an assumption the preset
    makes. The four other presets stay transparent and declare no links."""
    regenerative = build_starlink_gen1_regenerative_constellation()
    transparent = build_starlink_gen1_constellation()

    assert regenerative.ref == "starlink-gen1-regenerative@1.0.0"
    assert regenerative.is_regenerative and not transparent.is_regenerative
    assert regenerative.shells == transparent.shells
    assert regenerative.feeder_stations == transparent.feeder_stations
    assert regenerative.service_band == transparent.service_band
    links = regenerative.inter_satellite_links
    assert links is not None
    assert (links.pattern, links.band, links.range_limit_km, links.antenna_gain_db) == (
        "grid",
        "Ka",
        5000.0,
        40.0,
    )
    for constellation in build_builtin_constellations():
        if constellation.constellation_id != regenerative.constellation_id:
            assert constellation.payload == "transparent"
            assert constellation.inter_satellite_links is None
            assert "inter_satellite_links" not in constellation.model_dump(mode="json")
