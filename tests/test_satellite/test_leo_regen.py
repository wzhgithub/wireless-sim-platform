"""The fourth validation experiment of the satellite line (ADR-0015, "Three milestones and four
experiments"; Q28, Q29, Q44, Q45): the park's terminals by satellite alone over the two payloads.

The documents are under ``scenarios_examples/leo_regen/``, written by the module beside them. Each
runs for minutes, so the quality gate does not run them whole: these tests write the documents
again and hold them to their builder, check what each case declares against the second experiment
whose main case they share, run each kind of case as far as the passage of the park's satellite
with one terminal and read the path its packets took — among them what stops the transparent relay
case, which is what the case declares and not the satellite's side of its path — hold the command
of the measures to what a run records, and tie the figures recorded to the runs the documents make.
"""

from __future__ import annotations

import csv
import json
import subprocess
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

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
from wsim.runtime.runner import derive_run_id
from wsim.scheduler import official_plugins

EXAMPLES = Path(__file__).resolve().parents[2] / "scenarios_examples"
RESULTS = EXAMPLES / "results" / "leo_regen_measures.csv"
README = EXAMPLES / "leo_regen" / "README.md"
DESIGN_NOTE = Path(__file__).resolve().parents[2] / "docs" / "design" / "ntn-link-tier.md"
#: The instant by which a short cut has lived through the passage of the park's satellite.
PASSAGE_S = 1412.0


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


def one_terminal_to_the_passage(spec: ScenarioSpec) -> ScenarioSpec:
    """A case cut down to one pedestrian and as far as the passage of the park's satellite: the
    same sky, the same station and the same traffic."""
    kept = {"ped-000"}

    def names(node_id: str) -> bool:
        return not node_id.startswith(("ped-", "veh-", "cam-")) or node_id in kept

    return spec.model_copy(
        update={
            "duration_s": PASSAGE_S,
            "nodes": {key: node for key, node in spec.nodes.items() if names(key)},
            "logical_links": {
                key: link
                for key, link in spec.logical_links.items()
                if names(link.src_node_id) and names(link.dst_node_id)
            },
            "traffic_flows": {
                key: flow.model_copy(update={"stop_s": PASSAGE_S})
                for key, flow in spec.traffic_flows.items()
                if names(flow.src_node_id) and names(flow.dst_node_id)
            },
        }
    )


#: A short cut of a case: six seconds, before any satellite passes over the park, with four
#: pedestrians, a vehicle and a camera — the first of each kind the case keeps.
SHORT_CUT_TERMINALS = ("cam-00", "ped-000", "ped-008", "ped-016", "veh-00")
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
    """Every case keeps the second experiment's 25 terminals, standing where it places them, its
    traffic to the Feeder Station and its policy of handover. All declare the same five
    satellites; the direct cases feed the station from the two over the park, as the second
    experiment does, and the relay cases from the satellite three planes away. A transparent case
    declares no ``Inter-Satellite Link``; a regenerative one declares the chain of three."""
    reference = park_build.satellite_only_case()
    for payload, fed_by in build.DOCUMENTS:
        case = build.case(payload, fed_by)
        assert terminals_of(case) == terminals_of(reference)
        assert len(terminals_of(case)) == 25
        assert case.traffic_flows == reference.traffic_flows
        assert case.plugin_bindings == reference.plugin_bindings
        assert case.duration_s == reference.duration_s == park_build.DURATION_S
        assert case.environment == reference.environment
        orbits = {node.orbit for node in case.nodes.values() if node.orbit is not None}
        assert {(orbit.shell_id, orbit.plane_index, orbit.satellite_index) for orbit in orbits} == {
            (park_build.SHELL_ID, 20, 19),
            (park_build.SHELL_ID, 67, 0),
            (park_build.SHELL_ID, 19, 19),
            (park_build.SHELL_ID, 18, 19),
            (park_build.SHELL_ID, 17, 19),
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
        fed_by_satellites = {"direct": {"sat-1", "sat-2"}, "relay": {"sat-5"}}[fed_by]
        assert {link.src_node_id for link in feeder} == fed_by_satellites
        assert {link.dst_node_id for link in feeder} == {park_build.FEEDER_STATION_ID}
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
                for first, second in zip(build.CHAIN, build.CHAIN[1:], strict=False)
                for source, target in ((first, second), (second, first))
            }
        )
        assert {(link.src_node_id, link.dst_node_id) for link in links} == expected
        plan = compiled(case)
        assert plan.constellation is not None
        assert plan.constellation.payload == payload
        assert (plan.constellation.inter_satellite_links is not None) == (payload == "regenerative")
        assert plan.constellation.ref == (
            build.REGENERATIVE_REF if payload == "regenerative" else build.TRANSPARENT_REF
        )


def test_the_station_in_the_relay_cases_is_aimed_at_the_satellite_that_feeds_it() -> None:
    """The dish of the station in the relay cases is aimed where the satellite three planes away
    stands from the park in the middle of the passage, by the mathematics of orbits."""
    azimuth_deg, elevation_deg = build.feeder_satellite_direction()
    assert azimuth_deg == pytest.approx(build.FEEDER_SATELLITE_AZIMUTH_DEG, abs=0.01)
    assert elevation_deg == pytest.approx(build.FEEDER_SATELLITE_ELEVATION_DEG, abs=0.01)
    assert elevation_deg >= 10.0  # above the constellation's minimum elevation

    profile = build.station_profile(fed_from_afar=True)
    (dish,) = profile.interfaces
    assert dish.antenna.params["pointing_az_deg"] == build.FEEDER_SATELLITE_AZIMUTH_DEG
    assert dish.antenna.params["pointing_el_deg"] == build.FEEDER_SATELLITE_ELEVATION_DEG
    (zenith,) = build.station_profile(fed_from_afar=False).interfaces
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


def test_over_the_regenerative_payload_a_packet_reaches_a_station_fed_from_afar() -> None:
    """One pedestrian until the passage: its satellite has no ``Feeder Link`` of its own, and the
    rule sends its packets over three ``Inter-Satellite Link`` s and then down to the station,
    judged on each of the five legs; some of those offered in the passage are delivered end to
    end, and the rest are refused before the air with ``LINK_OUTAGE``."""
    adapter = adapter_of(one_terminal_to_the_passage(build.case("regenerative", "relay")))
    adapter.step_until(PASSAGE_S)

    hops = hops_of(adapter)
    delivered = {
        record.lineage.flow_packet_id
        for record in adapter.collect_results().packet_records
        if record.delivered_e2e
    }
    assert delivered
    for packet_id in delivered:
        assert hops[packet_id] == [
            ("ped-000", "sat-1"),
            ("sat-1", "sat-3"),
            ("sat-3", "sat-4"),
            ("sat-4", "sat-5"),
            ("sat-5", park_build.FEEDER_STATION_ID),
        ], packet_id
    refused = Counter(
        record.failure_reason
        for record in adapter.collect_results().packet_records
        if record.failure_reason is not None
    )
    assert set(refused) == {FailureReasonCode.LINK_OUTAGE}
    routes = [
        event.payload
        for event in adapter.collect_trace_events()
        if event.event_kind == "satellite_route" and event.target_id == "node:sat-1"
    ]
    assert routes[-1]["hops"] == 3 and routes[-1]["next_hop_node_id"] == "sat-3"
    assert routes[-1]["delay_s"] == pytest.approx(0.01034, rel=1e-3)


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
    aims it — at ``sat-5``, so that a satellite at the zenith gets 30 dB less than in the direct
    case, where the dish is at the zenith — the packets of the passage go on the air and reach the
    station, weakly: fewer are delivered than in the direct case, which delivers every packet it
    puts on the air. The README sets the figures out."""
    relay = one_terminal_to_the_passage(build.case("transparent", "relay"))
    declared = relay.model_copy(
        update={"logical_links": {**relay.logical_links, **build.feeder_links(("sat-1", "sat-2"))}}
    )

    def on_the_air(spec: ScenarioSpec) -> tuple[list[PacketEventRecord], list[float]]:
        """The records of the run that went on the air, and the power each of them received."""
        adapter = adapter_of(spec)
        adapter.step_until(PASSAGE_S)
        records: list[PacketEventRecord] = []
        powers: list[float] = []
        for record in adapter.collect_results().packet_records:
            if record.rx_power_dbm is not None:
                records.append(record)
                powers.append(record.rx_power_dbm)
        return records, powers

    weak, weak_power = on_the_air(declared)
    direct, direct_power = on_the_air(
        one_terminal_to_the_passage(build.case("transparent", "direct"))
    )
    assert weak and direct
    assert 0 < len(delivered_of(weak)) < len(delivered_of(direct))
    assert delivered_of(direct) == {record.lineage.flow_packet_id for record in direct}
    # The dish's front-to-back ratio: the same satellite, the same leg, 30 dB less at the station.
    assert max(weak_power) < min(direct_power) - 25.0


def test_with_the_station_over_the_park_both_payloads_deliver_the_packets_of_the_passage() -> None:
    """One pedestrian until the passage with the station fed from the satellites over the park:
    both payloads deliver the packets offered while the beams hold the terminal — the transparent
    one with one record, at the station; the regenerative one with one at the satellite and one at
    the station — and refuse the others alike, before the air."""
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

    # A path is the list of a packet's records, each a pair: a transparent packet has one record,
    # from the terminal to the station; a regenerative one has one a leg.
    assert set(tuple(hops) for hops in paths["transparent"].values()) == {
        (("ped-000", park_build.FEEDER_STATION_ID),)
    }
    assert set(tuple(hops) for hops in paths["regenerative"].values()) == {
        (("ped-000", "sat-1"), ("sat-1", park_build.FEEDER_STATION_ID))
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
        assert int(row["terminals"]) == 25
        assert row["satellite_payload"] == payload
        assert row["inter_satellite_links"] == str(payload == "regenerative")

    text = README.read_text(encoding="utf-8") + DESIGN_NOTE.read_text(encoding="utf-8")
    for run_id in run_ids.values():
        assert run_id in text
