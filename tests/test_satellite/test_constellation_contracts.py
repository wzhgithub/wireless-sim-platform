"""The contracts the satellite line adds (ADR-0015), at the public seams.

Three things are added to the frozen contracts, and nothing already in them changes: a
``Satellite Node`` is a node role of its own; a ``Service Link``, a ``Feeder Link`` and an
``Inter-Satellite Link`` are link roles of their own; an ``Ephemeris`` is a kind of ``Collected
Data Asset``. A ``Constellation`` is a document apart from the ``ScenarioSpec``, as a ``Twin
Venue`` is, and a run names the one it was made with on its manifest. Everything here is read as
the platform reads it — JSON in, JSON out, a canonical digest, an exported JSON Schema — and
nothing reaches into a private helper.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from pydantic import BaseModel, ValidationError

from wsim.contracts import (
    CollectedDataAsset,
    DataAssetKind,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    RadioInterfaceSpec,
    RunManifest,
    ScenarioSpec,
    sha256_canonical,
)
from wsim.contracts.constellation import (
    PARK_FEEDER_STATION,
    PARK_LATITUDE_DEG,
    PARK_LONGITUDE_DEG,
    Constellation,
    OrbitalShell,
)

SCHEMAS_DIR = Path(__file__).resolve().parents[2] / "schemas"
HEX = "0123456789abcdef"
SHA = HEX * 4


def schema_of(filename: str) -> dict[str, Any]:
    schema: dict[str, Any] = json.loads((SCHEMAS_DIR / filename).read_text(encoding="utf-8"))
    return schema


def refusals(model: type[BaseModel], payload: dict[str, Any]) -> list[tuple[str | int, ...]]:
    """Where ``model`` refused ``payload``: one location for each thing it refused."""
    with pytest.raises(ValidationError) as refused:
        model.model_validate(payload)
    return [tuple(item["loc"]) for item in refused.value.errors()]


def shell(**changes: Any) -> dict[str, Any]:
    """One ``Orbital Shell`` as a document: the first shell of Starlink unless ``changes`` says."""
    return {
        "shell_id": "shell-1",
        "altitude_km": 550.0,
        "inclination_deg": 53.0,
        "plane_count": 72,
        "satellites_per_plane": 22,
        **changes,
    }


def constellation(**changes: Any) -> dict[str, Any]:
    """One ``Constellation`` as a document: one shell, unless ``changes`` says."""
    return {
        "constellation_id": "leo-550",
        "version": "1.0.0",
        "name": "低轨 550 公里",
        "service_band": "Ku",
        "feeder_band": "Ka",
        "shells": [shell()],
        **changes,
    }


def interface() -> RadioInterfaceSpec:
    return RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=ModelSpecRef(type="ant.isotropic.v1", version="1.0.0"),
        protocol_stack=ModelSpecRef(type="mac.tdma.v1", version="1.0.0"),
    )


# ---------------------------------------------------------------------------
# A satellite is a node role of its own, and its links have roles of their own
# ---------------------------------------------------------------------------


def test_a_satellite_is_a_node_role_the_wire_names_once() -> None:
    profile = NodeProfile(
        profile_id="sat",
        role=NodeRole.SATELLITE,
        mobility=ModelSpecRef(type="mob.static.v1", version="1.0.0"),
        interfaces=(interface(),),
    )

    assert NodeRole.SATELLITE.value == "satellite"
    assert NodeRole("satellite") is NodeRole.SATELLITE
    assert NodeProfile.model_validate_json(profile.model_dump_json()) == profile


def test_the_scenario_schema_the_console_reads_accepts_a_satellite_node() -> None:
    document = {
        "scenario_id": "sat-1",
        "duration_s": 10.0,
        "environment": {
            "propagation": {"type": "prop.log_distance.v1", "version": "1.0.0", "params": {}}
        },
        "node_profiles": {
            "sat": {
                "profile_id": "sat",
                "role": "satellite",
                "mobility": {"type": "mob.static.v1", "version": "1.0.0", "params": {}},
                "interfaces": [interface().model_dump(mode="json")],
            }
        },
        "nodes": {"sat-0": {"node_id": "sat-0", "profile_id": "sat"}},
        "logical_links": {
            "feeder-0": {
                "link_id": "feeder-0",
                "src_node_id": "sat-0",
                "src_interface_id": "rf0",
                "dst_node_id": "feeder-0",
                "dst_interface_id": "rf0",
                "link_role": "feeder",
            }
        },
    }

    jsonschema.validate(instance=document, schema=schema_of("scenario_spec.schema.json"))
    scenario = ScenarioSpec.model_validate(document)
    assert scenario.node_profiles["sat"].role is NodeRole.SATELLITE
    assert scenario.logical_links["feeder-0"].link_role is LinkRole.FEEDER


def test_a_service_link_a_feeder_link_and_an_inter_satellite_link_are_roles_of_their_own() -> None:
    assert [
        role.value for role in (LinkRole.SERVICE, LinkRole.FEEDER, LinkRole.INTER_SATELLITE)
    ] == [
        "service",
        "feeder",
        "inter_satellite",
    ]

    def link(role: LinkRole) -> LogicalLinkSpec:
        return LogicalLinkSpec(
            link_id="link",
            src_node_id="a",
            src_interface_id="rf0",
            dst_node_id="b",
            dst_interface_id="rf0",
            link_role=role,
        )

    for role in (LinkRole.SERVICE, LinkRole.FEEDER, LinkRole.INTER_SATELLITE):
        assert LogicalLinkSpec.model_validate_json(link(role).model_dump_json()) == link(role)


def test_the_links_the_platform_knew_keep_their_roles() -> None:
    """A link role the platform began with still reads as it did, and still defaults to access."""
    assert [role.value for role in LinkRole][:4] == ["access", "relay", "backup", "backbone"]
    assert LinkRole("backbone") is LinkRole.BACKBONE
    assert (
        LogicalLinkSpec(
            link_id="link",
            src_node_id="a",
            src_interface_id="rf0",
            dst_node_id="b",
            dst_interface_id="rf0",
        ).link_role
        is LinkRole.ACCESS
    )


def test_an_ephemeris_is_a_kind_of_collected_data_the_exported_schema_accepts() -> None:
    asset = {
        "asset_id": "ephemeris-1",
        "version": "1.0.0",
        "kind": "ephemeris",
        "uri": "objects/assets/ephemeris-1.parquet",
        "sha256": SHA,
    }

    jsonschema.validate(instance=asset, schema=schema_of("collected_data_asset.schema.json"))
    assert CollectedDataAsset.model_validate(asset).kind is DataAssetKind.EPHEMERIS


# ---------------------------------------------------------------------------
# A run names its constellation; a run that names none is written as it was
# ---------------------------------------------------------------------------


#: A ``RunManifest`` as the platform wrote it before satellites: no constellation.
RUN_MANIFEST_BEFORE_SATELLITES: dict[str, Any] = {
    "run_id": "run-1",
    "scenario_id": "smoke-64",
    "engine_image_digest": f"sha256:{SHA}",
    "ns3_baseline_id": "wsim-reference-python-1.0.0",
    "engine_capability_api": "1.0.0",
    "sdk_version": "1.0.0",
    "cpu_arch": "darwin/arm64",
    "scenario_canonical_digest": "a" * 64,
    "build_plan_digest": "b" * 64,
}


def test_a_run_may_name_the_constellation_it_was_made_with() -> None:
    manifest = RunManifest.model_validate(
        {**RUN_MANIFEST_BEFORE_SATELLITES, "constellation_ref": "starlink-gen1@1.0.0"}
    )

    restored = RunManifest.model_validate_json(manifest.model_dump_json())
    assert restored.constellation_ref == "starlink-gen1@1.0.0"
    assert restored.model_dump(mode="json")["constellation_ref"] == "starlink-gen1@1.0.0"


def test_a_run_that_names_no_constellation_is_written_as_it_was_before_satellites() -> None:
    """``None`` is left out of what the manifest writes, so a manifest recorded before satellites
    is written back byte for byte as it was, and a consumer of today sees nothing new."""
    restored = RunManifest.model_validate(RUN_MANIFEST_BEFORE_SATELLITES)

    assert restored.constellation_ref is None
    assert "constellation_ref" not in restored.model_dump(mode="json")
    assert "constellation_ref" not in restored.model_dump_json()


def test_a_run_that_measures_no_terminal_is_written_as_it_was_before_the_measures() -> None:
    """A run on the ground has no measures of any terminal's service, and its record leaves the
    field out altogether, as it leaves out a constellation the run does not name."""
    restored = RunManifest.model_validate(RUN_MANIFEST_BEFORE_SATELLITES)

    assert restored.terminal_service == ()
    assert "terminal_service" not in restored.model_dump(mode="json")
    assert "terminal_service" not in restored.model_dump_json()


def test_a_run_manifest_is_refused_a_blank_constellation_name() -> None:
    assert refusals(RunManifest, {**RUN_MANIFEST_BEFORE_SATELLITES, "constellation_ref": "  "}) == [
        ("constellation_ref",)
    ]


# ---------------------------------------------------------------------------
# The Constellation: a document apart from the scenario
# ---------------------------------------------------------------------------


def test_a_constellation_is_a_document_apart_from_a_scenario() -> None:
    document = constellation()

    built = Constellation.model_validate(document)

    assert sha256_canonical(built) == sha256_canonical(Constellation.model_validate(document))
    assert "constellation" not in ScenarioSpec.model_fields
    with pytest.raises(ValidationError):
        built.name = "another"
    with pytest.raises(ValidationError):
        Constellation.model_validate({**document, "scenario_id": "smoke-64"})


def test_a_constellation_is_exported_as_a_json_schema_that_refuses_what_the_model_refuses() -> None:
    """``schemas/constellation.schema.json`` is the constellation as a tool outside Python reads
    it, made from the model. It refuses what the model refuses of one field: no orbital shell, a
    satellite at no altitude or inclined past the zenith, a payload or a band the platform does not
    have, or a station that stands nowhere. That the file refuses these is what makes its accepting
    the four presets (``test_constellation_presets``) say something."""
    schema = schema_of("constellation.schema.json")
    assert schema["title"] == "Constellation"

    refused_of_one_field: tuple[dict[str, Any], ...] = (
        {"shells": []},
        {"shells": [shell(altitude_km=0)]},
        {"shells": [shell(inclination_deg=180.5)]},
        {"payload": "bent pipe"},
        {"service_band": "X"},
        {"feeder_stations": [{"station_id": "f", "latitude_deg": 90.5, "longitude_deg": 0.0}]},
    )
    for changes in refused_of_one_field:
        document = constellation(**changes)
        with pytest.raises(ValidationError):
            Constellation.model_validate(document)
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(instance=document, schema=schema)


def test_a_constellation_reads_back_from_its_json_text() -> None:
    built = Constellation.model_validate(
        constellation(
            shells=[shell(), shell(shell_id="shell-2", altitude_km=540.0, inclination_deg=53.2)],
            payload="regenerative",
            feeder_stations=[
                {
                    "station_id": "feeder-1",
                    "name": "一号信关站",
                    "latitude_deg": 30.0,
                    "longitude_deg": 120.0,
                },
                {
                    "station_id": "feeder-2",
                    "name": "二号信关站",
                    "latitude_deg": 45.0,
                    "longitude_deg": 100.0,
                },
            ],
        )
    )

    restored = Constellation.model_validate_json(built.model_dump_json())

    assert restored == built
    assert restored.payload == "regenerative"
    assert [station.station_id for station in restored.feeder_stations] == ["feeder-1", "feeder-2"]


def test_a_constellation_by_default_is_transparent_and_has_one_station_in_the_parks_city() -> None:
    built = Constellation.model_validate(constellation())

    assert built.payload == "transparent"
    [station] = built.feeder_stations
    assert (station.latitude_deg, station.longitude_deg) == (PARK_LATITUDE_DEG, PARK_LONGITUDE_DEG)
    assert (PARK_LATITUDE_DEG, PARK_LONGITUDE_DEG) == (30.0, 120.0)
    assert station.name


def test_a_constellation_counts_its_satellites_shell_by_shell() -> None:
    built = Constellation.model_validate(
        constellation(
            shells=[
                shell(),
                shell(shell_id="shell-2", plane_count=6, satellites_per_plane=58),
                shell(shell_id="shell-3", plane_count=4, satellites_per_plane=43),
            ]
        )
    )

    assert [orbital_shell.satellite_count for orbital_shell in built.shells] == [1584, 348, 172]
    assert built.satellite_count == 2104


def test_a_shell_carries_what_fixes_the_orbits_of_its_satellites() -> None:
    built = OrbitalShell.model_validate(shell())

    assert (built.altitude_km, built.inclination_deg) == (550.0, 53.0)
    assert (built.plane_count, built.satellites_per_plane) == (72, 22)
    assert (built.phasing_factor_f, built.raan_offset_deg, built.phase_offset_deg) == (0, 0.0, 0.0)
    turned = OrbitalShell.model_validate(
        shell(phasing_factor_f=71, raan_offset_deg=30.0, phase_offset_deg=7.5)
    )
    assert (turned.phasing_factor_f, turned.raan_offset_deg, turned.phase_offset_deg) == (
        71,
        30.0,
        7.5,
    )


@pytest.mark.parametrize(
    ("changes", "where"),
    [
        ({"shells": []}, ("shells",)),
        (
            {"shells": [shell(), shell()]},
            (),
        ),
        ({"shells": [shell(plane_count=0)]}, ("shells", 0, "plane_count")),
        ({"shells": [shell(satellites_per_plane=0)]}, ("shells", 0, "satellites_per_plane")),
        ({"shells": [shell(altitude_km=0)]}, ("shells", 0, "altitude_km")),
        ({"shells": [shell(inclination_deg=180.5)]}, ("shells", 0, "inclination_deg")),
        ({"shells": [shell(inclination_deg=-1)]}, ("shells", 0, "inclination_deg")),
        ({"shells": [shell(phasing_factor_f=72)]}, ("shells", 0)),
        ({"payload": "bent pipe"}, ("payload",)),
        ({"service_band": "X"}, ("service_band",)),
        ({"feeder_band": "V"}, ("feeder_band",)),
        (
            {"feeder_stations": [{"station_id": "f", "latitude_deg": 90.5, "longitude_deg": 0.0}]},
            ("feeder_stations", 0, "latitude_deg"),
        ),
        (
            {"feeder_stations": [{"station_id": "f", "latitude_deg": 0.0, "longitude_deg": 181.0}]},
            ("feeder_stations", 0, "longitude_deg"),
        ),
        (
            {
                "feeder_stations": [
                    {"station_id": "f", "latitude_deg": math.nan, "longitude_deg": 0.0}
                ]
            },
            ("feeder_stations", 0, "latitude_deg"),
        ),
        ({"name": ""}, ("name",)),
        ({"version": ""}, ("version",)),
    ],
    ids=lambda value: getattr(value, "__name__", None) or str(value),
)
def test_a_constellation_is_refused_what_does_not_describe_one(
    changes: dict[str, Any], where: tuple[Any, ...]
) -> None:
    """Each of these describes no constellation: no shell, two shells under one name, a plane
    count of zero, an orbit that is not a number or is outside its range, a phasing factor that
    names no plane of a Walker pattern, a payload or a band the platform does not have, or a
    station that stands nowhere."""
    assert where in refusals(Constellation, constellation(**changes))


def test_a_constellation_with_no_station_feeds_nothing_and_may_say_so() -> None:
    """A regenerative constellation that reaches the network over ``Inter-Satellite Link`` s names
    its stations elsewhere, or none here; a constellation with no station is one the platform can
    describe, not one it refuses to read."""
    built = Constellation.model_validate(constellation(feeder_stations=[], payload="regenerative"))

    assert built.feeder_stations == ()


def test_two_feeder_stations_are_refused_under_one_id() -> None:
    stations = [{"station_id": "f", "latitude_deg": 30.0, "longitude_deg": 120.0}] * 2

    assert refusals(Constellation, constellation(feeder_stations=stations)) == [()]


def test_a_constellation_that_names_its_own_stations_no_longer_names_the_parks() -> None:
    """The station in the city of the park is a default and not a fixture. A constellation that
    says where its ``Feeder Station`` s stand is written with those alone, in the order it named
    them, and the park's is not added to them — neither in the document nor in what it writes."""
    qingdao = {"station_id": "feeder-qingdao", "latitude_deg": 36.07, "longitude_deg": 120.38}
    xi_an = {"station_id": "feeder-xian", "latitude_deg": 34.34, "longitude_deg": 108.94}

    built = Constellation.model_validate(constellation(feeder_stations=[qingdao, xi_an]))
    written = json.loads(built.model_dump_json())

    assert [station.station_id for station in built.feeder_stations] == [
        "feeder-qingdao",
        "feeder-xian",
    ]
    assert PARK_FEEDER_STATION not in built.feeder_stations
    assert [station["station_id"] for station in written["feeder_stations"]] == [
        "feeder-qingdao",
        "feeder-xian",
    ]
    assert Constellation.model_validate_json(built.model_dump_json()) == built
