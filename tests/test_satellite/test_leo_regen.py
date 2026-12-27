"""The fourth validation experiment of the satellite line (ADR-0015, "Three milestones and four
experiments"; Q28, Q29, Q44, Q45): the park's terminals by satellite alone over the two payloads.

The documents are under ``scenarios_examples/leo_regen/``, written by the module beside them. Each
runs for minutes, so the quality gate does not run them whole: these tests write the documents
again and hold them to their builder, check what each case declares against the second experiment
whose main case they share, run each kind of case with one terminal as far as the passages of the
park's satellites and read the path its packets took — among them what stops the transparent relay
case, which is what the case declares and not the satellite's side of its path, and that over the
Regenerative Payload the second passage reaches the station as the first does — hold the command
of the measures to what a run records, and tie the figures recorded to the runs the documents make.
"""

from __future__ import annotations

import csv
import json
import math
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from presets_examples.venues import campus_binjiang as park_builder
from scenarios_examples.leo_park import build as park_build
from scenarios_examples.leo_regen import build, measures
from wsim.cli.main import app
from wsim.compiler import compile_scenario
from wsim.contracts import (
    FailureReasonCode,
    LinkRole,
    NodeRole,
    PacketEventRecord,
    ReplayMode,
    RunManifest,
    ScenarioSpec,
)
from wsim.contracts.models import BuildPlan
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.runtime import (
    packet_trace_uri,
    read_event_trace_parquet,
    read_packet_trace_parquet,
    trace_uri,
)
from wsim.runtime.runner import derive_run_id
from wsim.scheduler import official_plugins
from wsim.store import SqliteArtifactStore

EXAMPLES = Path(__file__).resolve().parents[2] / "scenarios_examples"
RESULTS = EXAMPLES / "results" / "leo_regen_measures.csv"
README = EXAMPLES / "leo_regen" / "README.md"
DESIGN_NOTE = Path(__file__).resolve().parents[2] / "docs" / "design" / "ntn-link-tier.md"
ADR = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "adr"
    / "0015-satellite-communication-is-simulated-in-the-python-engine.md"
)
#: The two cases that came nearest the budget of a run's time, in the order the README sets them
#: out.
DEAREST_CASES = ("regenerative_direct.yaml", "regenerative_relay.yaml")
#: The instants by which a short cut has lived through the passage of the park's first satellite,
#: and through that of its second.
PASSAGE_S = 1412.0
SECOND_PASSAGE_S = 2252.0


def compiled(spec: ScenarioSpec) -> BuildPlan:
    return compile_scenario(
        spec, reference_capability_manifest(), plugins=dict(official_plugins().manifests)
    )


def document(path: Path) -> dict[str, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def terminals_of(spec: ScenarioSpec) -> dict[str, Any]:
    return {
        node_id: node
        for node_id, node in spec.nodes.items()
        if spec.node_profiles[node.profile_id].role is NodeRole.TERMINAL
    }


def run_through_the_command_line(spec: ScenarioSpec, store_root: Path) -> RunManifest:
    cut = store_root.parent / f"{spec.scenario_id}.yaml"
    cut.write_text(yaml.safe_dump(spec.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    result = CliRunner().invoke(app, ["run", str(cut), "--store-root", str(store_root), "--json"])
    assert result.exit_code == 0, result.output
    return RunManifest.model_validate_json(result.stdout)


def packet_records_of(store_root: Path, manifest: RunManifest) -> tuple[PacketEventRecord, ...]:
    """The packet records of a run, as the store holds them, verified against its checksum."""
    with SqliteArtifactStore(store_root) as store:
        digest = manifest.artifact_checksums["packet_trace"]
        path = store.verify_file_sha256(packet_trace_uri(digest), digest)
    return read_packet_trace_parquet(path)


def route_readings_of(
    store_root: Path, manifest: RunManifest, satellite: str, until_s: float
) -> Any:
    """The last reading of the rule of routing for ``satellite`` that a run traced by ``until_s``;
    its payload, as the event carried it."""
    with SqliteArtifactStore(store_root) as store:
        digest = manifest.artifact_checksums["event_trace"]
        path = store.verify_file_sha256(trace_uri("event_trace", digest), digest)
        events = read_event_trace_parquet(path)
    readings = [
        event
        for event in events
        if event.event_kind == "satellite_route"
        and event.target_id == f"node:{satellite}"
        and event.sim_time_s <= until_s
    ]
    assert readings, f"the run traced no reading of the rule for {satellite} by {until_s} s"
    return readings[-1].payload


def one_terminal_to_the_passage(spec: ScenarioSpec, until_s: float = PASSAGE_S) -> ScenarioSpec:
    """A case cut down to one pedestrian and as far as ``until_s``: by default past the passage of
    the park's first satellite, and with ``SECOND_PASSAGE_S`` past both passages — the same sky,
    the same station and the same traffic."""
    kept = {"ped-000"}

    def names(node_id: str) -> bool:
        return not node_id.startswith(("ped-", "veh-", "cam-")) or node_id in kept

    return spec.model_copy(
        update={
            "duration_s": until_s,
            "nodes": {key: node for key, node in spec.nodes.items() if names(key)},
            "logical_links": {
                key: link
                for key, link in spec.logical_links.items()
                if names(link.src_node_id) and names(link.dst_node_id)
            },
            "traffic_flows": {
                key: flow.model_copy(update={"stop_s": until_s})
                for key, flow in spec.traffic_flows.items()
                if names(flow.src_node_id) and names(flow.dst_node_id)
            },
        }
    )


#: A short cut of a case: six seconds, before any satellite passes over the park, with the first
#: pedestrians, the first vehicle and the first camera the case keeps.
SHORT_CUT_TERMINALS = ("cam-00", "ped-000", "ped-010", "ped-020", "veh-00")
SHORT_CUT_DURATION_S = 6.0


def short_cut(spec: ScenarioSpec) -> ScenarioSpec:
    """A case cut down to a few terminals and a few seconds: the same stations, the same sky, the
    same traffic, and the policy bound as the case binds it."""
    kept = set(SHORT_CUT_TERMINALS)

    def names(node_id: str) -> bool:
        return not node_id.startswith(("ped-", "veh-", "cam-")) or node_id in kept

    return spec.model_copy(
        update={
            "duration_s": SHORT_CUT_DURATION_S,
            "nodes": {key: node for key, node in spec.nodes.items() if names(key)},
            "logical_links": {
                key: link
                for key, link in spec.logical_links.items()
                if names(link.src_node_id) and names(link.dst_node_id)
            },
            "traffic_flows": {
                key: flow.model_copy(update={"stop_s": SHORT_CUT_DURATION_S})
                for key, flow in spec.traffic_flows.items()
                if names(flow.src_node_id) and names(flow.dst_node_id)
            },
        }
    )


def adapter_of(spec: ScenarioSpec) -> ReferenceDiscreteEventAdapter:
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(compiled(spec), {}, spec.base_seed)
    return adapter


def hops_of(adapter: ReferenceDiscreteEventAdapter) -> dict[str, list[tuple[str, str]]]:
    by_packet: dict[str, list[tuple[str, str]]] = {}
    for record in adapter.collect_results().packet_records:
        by_packet.setdefault(record.lineage.flow_packet_id, []).append(
            (record.src_node_id, record.dst_node_id)
        )
    return by_packet


# ---------------------------------------------------------------------------
# The documents
# ---------------------------------------------------------------------------


def test_the_documents_are_what_the_builder_writes(tmp_path: Path) -> None:
    for (payload, fed_by), name in build.DOCUMENTS.items():
        written = EXAMPLES / "leo_regen" / name
        assert ScenarioSpec.model_validate(document(written)) == build.case(payload, fed_by)
    again = build.write_documents(tmp_path)
    for path, name in zip(again, build.DOCUMENTS.values(), strict=True):
        assert path.read_text(encoding="utf-8") == (EXAMPLES / "leo_regen" / name).read_text(
            encoding="utf-8"
        )


def test_the_cases_are_the_second_experiment_s_main_case_under_two_payloads() -> None:
    """Every case keeps what the second experiment's main case keeps, on the park as it was
    rebuilt: its 22 terminals — one in ten of each kind of the park's — with the ``Node Profile``
    the park gives each, so that they walk and drive on their routes; its traffic, which ends at
    the park's core gateway; its policy of handover; and its Feeder Station, with the backhaul by
    which the station hands a packet on to the core. All declare the same eight satellites: the two
    whose beams pass over the park, and three more next to each of them towards the lower planes,
    the last of which feeds the station in the relay cases. The direct cases feed the station from
    the two over the park, as the second experiment does, and the relay cases from the two three
    planes away, one in each passage. A transparent case declares no ``Inter-Satellite Link``; a
    regenerative one declares a chain of three from each satellite over the park to the satellite
    that feeds the station."""
    reference = park_build.satellite_only_case()
    their_station = reference.node_profiles[park_build.FEEDER_STATION_PROFILE_ID]
    their_backhaul = reference.logical_links[park_build.feeder_backhaul().link_id]
    for payload, fed_by in build.DOCUMENTS:
        case = build.case(payload, fed_by)
        assert terminals_of(case) == terminals_of(reference)
        assert len(terminals_of(case)) == 22
        assert case.traffic_flows == reference.traffic_flows
        assert {flow.dst_node_id for flow in case.traffic_flows.values()} == {park_builder.CORE_ID}
        assert case.plugin_bindings == reference.plugin_bindings
        assert case.duration_s == reference.duration_s == park_build.DURATION_S
        assert case.environment == reference.environment
        assert case.ground_origin == reference.ground_origin
        station = case.node_profiles[park_build.FEEDER_STATION_PROFILE_ID]
        if fed_by == "direct":
            assert station == their_station
        else:
            # Aimed elsewhere, the station keeps the second experiment's backhaul to the core.
            assert station.interfaces[1:] == their_station.interfaces[1:]
        backbone = [
            link for link in case.logical_links.values() if link.link_role is LinkRole.BACKBONE
        ]
        assert backbone == [their_backhaul]
        orbits = {node.orbit for node in case.nodes.values() if node.orbit is not None}
        assert {(orbit.shell_id, orbit.plane_index, orbit.satellite_index) for orbit in orbits} == {
            (park_build.SHELL_ID, 20, 19),
            (park_build.SHELL_ID, 67, 0),
            (park_build.SHELL_ID, 19, 19),
            (park_build.SHELL_ID, 18, 19),
            (park_build.SHELL_ID, 17, 19),
            (park_build.SHELL_ID, 66, 0),
            (park_build.SHELL_ID, 65, 0),
            (park_build.SHELL_ID, 64, 0),
        }
        service = [
            link for link in case.logical_links.values() if link.link_role is LinkRole.SERVICE
        ]
        assert {(link.src_node_id, link.dst_node_id) for link in service} == {
            (node_id, satellite)
            for node_id in terminals_of(case)
            for satellite in ("sat-1", "sat-2")
        }
        feeder = [link for link in case.logical_links.values() if link.link_role is LinkRole.FEEDER]
        fed_by_satellites = {"direct": {"sat-1", "sat-2"}, "relay": {"sat-5", "sat-8"}}[fed_by]
        assert {link.src_node_id for link in feeder} == fed_by_satellites
        assert {link.dst_node_id for link in feeder} == {park_build.FEEDER_STATION_ID}
        assert {link.dst_interface_id for link in feeder} == {"rf0"}
        links = [
            link
            for link in case.logical_links.values()
            if link.link_role is LinkRole.INTER_SATELLITE
        ]
        expected = (
            set()
            if payload == "transparent"
            else {
                (source, target)
                for chain in build.CHAINS.values()
                for first, second in zip(chain, chain[1:], strict=False)
                for source, target in ((first, second), (second, first))
            }
        )
        assert {(link.src_node_id, link.dst_node_id) for link in links} == expected
        assert {chain[-1] for chain in build.CHAINS.values()} == {"sat-5", "sat-8"}
        plan = compiled(case)
        assert plan.constellation is not None
        assert plan.constellation.payload == payload
        assert (plan.constellation.inter_satellite_links is not None) == (payload == "regenerative")
        assert plan.constellation.ref == (
            build.REGENERATIVE_REF if payload == "regenerative" else build.TRANSPARENT_REF
        )


def test_the_station_in_the_relay_cases_is_aimed_at_the_satellites_that_feed_it() -> None:
    """The dish of the station in the relay cases is aimed where the satellite three planes away
    stands from the park in the middle of the first passage, by the mathematics of orbits; the
    satellite that feeds the station in the second passage stands in the same quarter of the sky,
    within the dish's width of the aim, so that the one dish serves both."""
    azimuth_deg, elevation_deg = build.feeder_satellite_direction("sat-5", at_s=1398.5)
    assert azimuth_deg == pytest.approx(build.FEEDER_SATELLITE_AZIMUTH_DEG, abs=0.01)
    assert elevation_deg == pytest.approx(build.FEEDER_SATELLITE_ELEVATION_DEG, abs=0.01)
    assert elevation_deg >= 10.0  # above the constellation's minimum elevation
    second_azimuth_deg, second_elevation_deg = build.feeder_satellite_direction(
        "sat-8", at_s=2249.8
    )
    assert second_elevation_deg >= 10.0
    off_axis = math.degrees(
        math.acos(
            math.sin(math.radians(elevation_deg)) * math.sin(math.radians(second_elevation_deg))
            + math.cos(math.radians(elevation_deg))
            * math.cos(math.radians(second_elevation_deg))
            * math.cos(math.radians(azimuth_deg - second_azimuth_deg))
        )
    )

    profile = build.station_profile(fed_from_afar=True)
    dish, backhaul = profile.interfaces
    assert (dish.interface_id, backhaul.interface_id) == ("rf0", "rf1")
    assert dish.antenna.params["pointing_az_deg"] == build.FEEDER_SATELLITE_AZIMUTH_DEG
    assert dish.antenna.params["pointing_el_deg"] == build.FEEDER_SATELLITE_ELEVATION_DEG
    assert off_axis < dish.antenna.params["beamwidth_3db_deg"] / 2.0
    (zenith,) = build.station_profile(fed_from_afar=False).interfaces[:1]
    assert zenith.antenna.params["pointing_el_deg"] == 90.0


@pytest.mark.parametrize("name", list(build.DOCUMENTS.values()))
def test_each_case_validates_through_the_command_line(
    runner: CliRunner, tmp_path: Path, name: str
) -> None:
    result = runner.invoke(
        app,
        ["validate", str(EXAMPLES / "leo_regen" / name), "--store-root", str(tmp_path / "store")],
    )

    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("valid: build plan ")


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


# ---------------------------------------------------------------------------
# What each kind of case does with a packet
# ---------------------------------------------------------------------------


#: How a packet of a passage is carried to the core in the relay cases over the Regenerative
#: Payload, by the satellite that serves the park then: up to it, over three ``Inter-Satellite
#: Link`` s, down to the station and on over its backhaul — the last leg of the second experiment.
RELAY_PATHS = {
    "sat-1": (
        ("ped-000", "sat-1"),
        ("sat-1", "sat-3"),
        ("sat-3", "sat-4"),
        ("sat-4", "sat-5"),
        ("sat-5", park_build.FEEDER_STATION_ID),
        (park_build.FEEDER_STATION_ID, park_builder.CORE_ID),
    ),
    "sat-2": (
        ("ped-000", "sat-2"),
        ("sat-2", "sat-6"),
        ("sat-6", "sat-7"),
        ("sat-7", "sat-8"),
        ("sat-8", park_build.FEEDER_STATION_ID),
        (park_build.FEEDER_STATION_ID, park_builder.CORE_ID),
    ),
}


def legs_of(hops: list[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    """The path a packet took, from the records of its hops in order: a leg the engine sent again
    because its first transmission failed stands once in the path, as it stands once on the way."""
    legs: list[tuple[str, str]] = []
    for hop in hops:
        if not legs or legs[-1] != hop:
            legs.append(hop)
    return tuple(legs)


def test_over_the_regenerative_payload_each_passage_reaches_a_station_fed_from_afar(
    tmp_path: Path,
) -> None:
    """One pedestrian until the end of the second passage, run through the command line: the
    handover between satellites is the policy's decision, and a run made by the adapter alone makes
    none, so the terminal would stay with the satellite of the first passage. In each passage the
    satellite serving it has no ``Feeder Link`` of its own, and the rule sends its packets over
    three ``Inter-Satellite Link`` s and then down to the station — by one chain in the first
    passage and by the other in the second — judged on each of the six legs, the station's backhaul
    among them, some of them sent again when a transmission failed; the station hands each on to
    the core. Some of the packets offered in each passage are delivered end to end, and the others
    are refused before the air with ``LINK_OUTAGE``. The earlier fourth experiment declared the
    first chain alone, and its second passage reached no station; this holds the repair. The README
    says of this path what the run shows: six legs, judged on each."""
    store_root = tmp_path / "store"
    manifest = run_through_the_command_line(
        one_terminal_to_the_passage(build.case("regenerative", "relay"), SECOND_PASSAGE_S),
        store_root,
    )
    records = packet_records_of(store_root, manifest)
    hops: dict[str, list[tuple[str, str]]] = {}
    for record in records:
        hops.setdefault(record.lineage.flow_packet_id, []).append(
            (record.src_node_id, record.dst_node_id)
        )
    delivered = {record.lineage.flow_packet_id for record in records if record.delivered_e2e}
    paths: dict[str, set[tuple[tuple[str, str], ...]]] = {}
    for packet_id in delivered:
        serving = hops[packet_id][0][1]
        paths.setdefault(serving, set()).add(legs_of(hops[packet_id]))
    assert set(paths) == {"sat-1", "sat-2"}
    for serving, path in RELAY_PATHS.items():
        assert paths[serving] == {path}, serving
    # The engine judges the backhaul as it judges the five legs before it: every record of a
    # delivered packet, the station's to the core among them, carries what its transmission was
    # received at and what it was judged by.
    for packet_id in delivered:
        judged = [record for record in records if record.lineage.flow_packet_id == packet_id]
        assert len(judged) >= len(RELAY_PATHS[hops[packet_id][0][1]])
        assert all(
            record.rx_power_dbm is not None
            and record.effective_sinr_db is not None
            and record.per is not None
            for record in judged
        ), packet_id
    assert "judged on each of the six radio legs" in README.read_text(encoding="utf-8")
    # Nothing that goes on the air is lost: every packet not delivered was refused before the air,
    # while no beam held the terminal.
    lost = {record.lineage.flow_packet_id for record in records} - delivered
    assert lost
    assert {
        record.failure_reason for record in records if record.lineage.flow_packet_id in lost
    } == {FailureReasonCode.LINK_OUTAGE}

    # The rule of routing, read in the middle of each passage for the satellite that serves the
    # park then: three hops over the chain towards the station, by the first satellite of it.
    for serving, next_hop, at_s in (("sat-1", "sat-3", 1398.5), ("sat-2", "sat-6", 2249.8)):
        reading = route_readings_of(store_root, manifest, serving, at_s)
        assert reading["hops"] == 3 and reading["next_hop_node_id"] == next_hop
        # Three links of about 523 km: 5.2 ms of travel and the rest a wait for a satellite's slot.
        assert reading["delay_s"] == pytest.approx(0.01034, rel=0.05)


def test_over_the_transparent_payload_the_same_station_gives_the_terminal_nothing() -> None:
    """The same station fed from afar, over a ``Transparent Payload``: the satellite serving the
    terminal must go straight down and has no link down, so every packet is ``NO_ROUTE`` at the
    terminal and nothing goes on the air."""
    adapter = adapter_of(one_terminal_to_the_passage(build.case("transparent", "relay")))
    adapter.step_until(PASSAGE_S)

    records = adapter.collect_results().packet_records
    assert records
    assert not [record for record in records if record.delivered_e2e]
    assert {record.failure_reason for record in records} == {FailureReasonCode.NO_ROUTE}
    assert all(record.rx_power_dbm is None for record in records)


def delivered_of(records: Sequence[PacketEventRecord]) -> set[str]:
    """The packets a run delivered end to end, over its records."""
    return {record.lineage.flow_packet_id for record in records if record.delivered_e2e}


def test_the_transparent_relay_is_stopped_by_what_the_case_declares() -> None:
    """The transparent relay case delivers nothing because the station declares no ``Feeder Link``
    from the satellites over the park, and not because the satellite's side of the radio path
    fails. With those two links declared and the station's dish left aimed where the relay case
    aims it — at ``sat-5``, so that a satellite over the park gets 30 dB less than in the direct
    case, where the dish is at the zenith — the packets of the passage go on the air and are
    delivered, weakly: received on the satellite path at least 25 dB below the direct case, with
    the less effective SINR. The direct case delivers every packet it puts on the air. What the
    aim costs besides power is a matter of the channel's draw, which the README sets out."""
    relay = one_terminal_to_the_passage(build.case("transparent", "relay"))
    declared = relay.model_copy(
        update={"logical_links": {**relay.logical_links, **build.feeder_links(("sat-1", "sat-2"))}}
    )

    def through_the_satellite_path(
        spec: ScenarioSpec,
    ) -> tuple[set[str], set[str], list[float], list[float]]:
        """Of a run to the passage: the packets it delivered end to end; the packets it put on the
        air on the satellite path — from the terminal to the station, the one radio path of a
        ``Transparent Payload``; and the power and the effective SINR each transmission on that path
        was received at."""
        adapter = adapter_of(spec)
        adapter.step_until(PASSAGE_S)
        every = adapter.collect_results().packet_records
        on_the_path: set[str] = set()
        powers: list[float] = []
        sinrs: list[float] = []
        for record in every:
            if (
                record.src_node_id != "ped-000"
                or record.rx_power_dbm is None
                or record.effective_sinr_db is None
            ):
                continue
            on_the_path.add(record.lineage.flow_packet_id)
            powers.append(record.rx_power_dbm)
            sinrs.append(record.effective_sinr_db)
        return delivered_of(every), on_the_path, powers, sinrs

    weak_delivered, weak_on_the_path, weak_power, weak_sinr = through_the_satellite_path(declared)
    direct_delivered, direct_on_the_path, direct_power, direct_sinr = through_the_satellite_path(
        one_terminal_to_the_passage(build.case("transparent", "direct"))
    )
    assert weak_on_the_path and direct_on_the_path
    # The radio path carries the packets: some of those put on the air reach the core in the weak
    # case, and every one does in the direct case.
    assert weak_on_the_path & weak_delivered
    assert direct_on_the_path == direct_delivered
    # The dish's front-to-back ratio: the same satellite, the same path, 30 dB less at the station.
    assert max(weak_power) < min(direct_power) - 25.0
    assert max(weak_sinr) < max(direct_sinr)


def test_with_the_station_over_the_park_both_payloads_deliver_the_packets_of_the_passage() -> None:
    """One pedestrian until the passage with the station fed from the satellites over the park:
    both payloads deliver the packets offered while the beams hold the terminal — the transparent
    one with one record of the radio path, from the terminal to the station; the regenerative one
    with one a leg of it, at the satellite and at the station — and the station hands each on to
    the core over its backhaul alike; both refuse the others before the air."""
    paths = {}
    for payload in ("transparent", "regenerative"):
        adapter = adapter_of(one_terminal_to_the_passage(build.case(payload, "direct")))
        adapter.step_until(PASSAGE_S)
        records = adapter.collect_results().packet_records
        delivered = {record.lineage.flow_packet_id for record in records if record.delivered_e2e}
        assert delivered
        paths[payload] = {packet_id: hops_of(adapter)[packet_id] for packet_id in delivered}
        assert {record.failure_reason for record in records if record.failure_reason} == {
            FailureReasonCode.LINK_OUTAGE
        }

    # A path is the list of a packet's records, each a pair. Over a transparent path the engine
    # judges a packet once, at the station, and writes one record from the terminal to it; over a
    # regenerative one it writes one a leg. The last leg is the park's in both.
    station, core = park_build.FEEDER_STATION_ID, park_builder.CORE_ID
    assert set(map(tuple, paths["transparent"].values())) == {
        (("ped-000", station), (station, core))
    }
    assert set(map(tuple, paths["regenerative"].values())) == {
        (("ped-000", "sat-1"), ("sat-1", station), (station, core))
    }


# ---------------------------------------------------------------------------
# The measures
# ---------------------------------------------------------------------------


def test_a_run_s_manifest_names_the_payload_it_ran_and_two_runs_with_one_seed_agree(
    tmp_path: Path,
) -> None:
    for payload, fed_by in build.DOCUMENTS:
        first = run_through_the_command_line(
            short_cut(build.case(payload, fed_by)), tmp_path / f"{payload}-a"
        )
        again = run_through_the_command_line(
            short_cut(build.case(payload, fed_by)), tmp_path / f"{payload}-b"
        )

        assert first.satellite_payload == payload
        assert again.satellite_payload == payload
        assert again.run_id == first.run_id
        assert again.artifact_checksums == first.artifact_checksums
        assert measures.measures_of_run(tmp_path / f"{payload}-b", again.run_id) == (
            measures.measures_of_run(tmp_path / f"{payload}-a", first.run_id)
        )


def test_the_command_of_the_measures_gives_the_same_figures_as_a_table_as_csv_and_as_json(
    tmp_path: Path,
) -> None:
    manifest = run_through_the_command_line(
        short_cut(build.case("regenerative", "relay")), tmp_path / "store"
    )
    arguments = ("--store-root", str(tmp_path / "store"), manifest.run_id)

    completed = subprocess.run(
        [sys.executable, str(EXAMPLES / "leo_regen" / "measures.py"), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    table = completed.stdout
    (row,) = list(csv.DictReader(the_command("--csv", *arguments).splitlines()))
    (record,) = json.loads(the_command("--json", *arguments))

    assert "| Payload | regenerative |" in table
    assert "| Mean share of time with service | 0.0000 |" in table
    # A figure the run has none of — no packet was delivered, so there is no delay and no count
    # of hops — is an empty cell in the CSV and null in the JSON, and never the word "None".
    assert row == {key: ("" if value is None else str(value)) for key, value in record.items()}
    assert record["mean_delay_ms"] is None and record["mean_hops_per_delivered_packet"] is None
    assert row["satellite_payload"] == "regenerative"
    assert row["inter_satellite_links"] == "True"
    assert row["mean_hops_per_delivered_packet"] == ""


def the_command(*arguments: str) -> str:
    completed = subprocess.run(
        [sys.executable, str(EXAMPLES / "leo_regen" / "measures.py"), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


# ---------------------------------------------------------------------------
# The figures recorded
# ---------------------------------------------------------------------------


def test_the_figures_recorded_are_those_of_the_runs_the_documents_make() -> None:
    """The results document names the run of each case by the id the platform gives it from its
    document alone, so the figures beside the ids are the figures of these documents; the README
    and the design note name the same runs."""
    rows = {
        (row["scenario_id"]): row
        for row in csv.DictReader(RESULTS.read_text(encoding="utf-8").splitlines())
    }
    run_ids = {}
    for payload, fed_by in build.DOCUMENTS:
        spec = build.case(payload, fed_by)
        run_ids[spec.scenario_id] = derive_run_id(
            compiled(spec),
            ReferenceDiscreteEventAdapter(),
            replay_mode=ReplayMode.LIVE_REEXEC,
            parent_run_id=None,
            experiment_id=None,
        )
        row = rows[spec.scenario_id]
        assert row["run_id"] == run_ids[spec.scenario_id]
        assert int(row["base_seed"]) == spec.base_seed
        assert float(row["duration_s"]) == park_build.DURATION_S
        assert int(row["terminals"]) == 22
        assert row["satellite_payload"] == payload
        assert row["inter_satellite_links"] == str(payload == "regenerative")

    text = README.read_text(encoding="utf-8") + DESIGN_NOTE.read_text(encoding="utf-8")
    for run_id in run_ids.values():
        assert run_id in text


def test_the_margin_of_the_budget_is_stated_alike_in_the_three_documents() -> None:
    """The README records the wall time of each full run beside the budget. The margin by which the
    two regenerative cases kept within it is read from those wall times, to a tenth of a percent of
    the budget each, and the README, the design note and ADR-0015 all state it in that form. The
    design note and the ADR said the cases passed "by a seventieth of the time", 1.4 percent, where
    the runs recorded passed by 0.6 and 1.2 percent; this holds the three documents to the figures
    the README records."""
    text = README.read_text(encoding="utf-8")
    budget = re.search(r"yes \(([\d,]+) s, [\d.]+ GB\)", text)
    assert budget is not None
    budget_s = float(budget.group(1).replace(",", ""))
    margins = []
    for name in DEAREST_CASES:
        # The table of the full runs has the wall time first in a row; the table of the probes has
        # the seconds of the run first, and matches no figure with a decimal point.
        wall_time = re.search(r"\| `" + re.escape(name) + r"` \| ([\d,]+\.\d) s \|", text)
        assert wall_time is not None, name
        wall_time_s = float(wall_time.group(1).replace(",", ""))
        assert wall_time_s < budget_s, name
        margins.append(100.0 * (budget_s - wall_time_s) / budget_s)
    stated = "by {:.1f} and {:.1f} percent of its time".format(*margins)
    for document in (README, DESIGN_NOTE, ADR):
        assert stated in document.read_text(encoding="utf-8"), document
