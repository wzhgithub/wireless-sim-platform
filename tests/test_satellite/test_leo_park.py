"""The second validation experiment of the satellite line (ADR-0015, "Three milestones and four
experiments"; Q35): the park's terminals under the first shell of Starlink, by satellite alone and
by the park's own stations, on the park as it was rebuilt — its terminals walking and driving on
their routes, its stations granting its uplink and handing what they receive on to a core gateway.

The two documents are under ``scenarios_examples/leo_park/``, written by the module beside them.
Each runs for minutes, so the quality gate does not run them whole: these tests compile both and
check what each binds, run a short cut of each through the command line as the README tells a
newcomer to and read the six measures back, hold the command of the measures to the run's own
record, and hold the design of the experiment — which satellites, and how long a run — to the
mathematics of orbits. The figures of the two full runs are in ``scenarios_examples/results/
leo_park_measures.csv`` and are tied here to the runs the documents make.
"""

from __future__ import annotations

import csv
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import pytest
import yaml
from typer.testing import CliRunner

from presets_examples.constellations import build_starlink_gen1_constellation
from presets_examples.venues import campus_binjiang as park_builder
from scenarios_examples.leo_park import build, measures
from wsim.cli.main import app
from wsim.compiler import compile_scenario
from wsim.contracts import LinkRole, NodeRole, OrbitalShell, ReplayMode, RunManifest, ScenarioSpec
from wsim.contracts.models import BuildPlan
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.beams import layout_of, satellite_axes, uv_coordinates
from wsim.engine_ref.orbits import (
    EARTH_ANGULAR_VELOCITY_RADPS,
    EARTH_RADIUS_M,
    ground_position_m,
    initial_phase_deg,
    mean_motion_radps,
    plane_raan_deg,
    satellite_state,
)
from wsim.runtime.runner import derive_run_id
from wsim.scheduler import official_plugins

EXAMPLES = Path(__file__).resolve().parents[2] / "scenarios_examples"
SATELLITE_ONLY = EXAMPLES / "leo_park" / build.SATELLITE_ONLY_DOCUMENT
STATIONS_ON = EXAMPLES / "leo_park" / build.STATIONS_ON_DOCUMENT
RESULTS = EXAMPLES / "results" / "leo_park_measures.csv"
README = EXAMPLES / "README.md"
DESIGN_NOTE = Path(__file__).resolve().parents[2] / "docs" / "design" / "ntn-link-tier.md"

#: The terminals a short cut of a case keeps: four pedestrians, a vehicle and a camera, the first
#: of each kind the document keeps.
SHORT_CUT_TERMINALS = ("cam-00", "ped-000", "ped-010", "ped-020", "ped-030", "veh-00")
SHORT_CUT_DURATION_S = 6.0


def document(path: Path) -> dict[str, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def compiled(spec: ScenarioSpec) -> BuildPlan:
    return compile_scenario(
        spec, reference_capability_manifest(), plugins=dict(official_plugins().manifests)
    )


def short_cut(spec: ScenarioSpec) -> ScenarioSpec:
    """A case cut down to a few terminals and a few seconds: the same stations, the same sky, the
    same traffic, and the policy bound where the case binds it."""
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


def run_through_the_command_line(spec: ScenarioSpec, store_root: Path) -> RunManifest:
    """Run ``spec`` as the README runs a case: ``wsim run <document> --store-root <store>``."""
    cut = store_root.parent / f"{spec.scenario_id}.yaml"
    cut.write_text(yaml.safe_dump(spec.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    result = CliRunner().invoke(app, ["run", str(cut), "--store-root", str(store_root), "--json"])
    assert result.exit_code == 0, result.output
    return RunManifest.model_validate_json(result.stdout)


# ---------------------------------------------------------------------------
# The documents
# ---------------------------------------------------------------------------


def test_the_documents_are_what_the_builder_writes_and_read_as_one_family_with_the_first_experiment(
    tmp_path: Path,
) -> None:
    """The two documents are the builder's cases, byte for byte: written again they are the same
    text. They sit beside the first experiment's document and share its name's beginning."""
    cases = {
        build.SATELLITE_ONLY_DOCUMENT: build.satellite_only_case(),
        build.STATIONS_ON_DOCUMENT: build.stations_case(),
    }
    for name, case in cases.items():
        assert ScenarioSpec.model_validate(document(EXAMPLES / "leo_park" / name)) == case
    (satellite_only, stations_on) = build.write_documents(tmp_path)
    assert satellite_only.read_text(encoding="utf-8") == SATELLITE_ONLY.read_text(encoding="utf-8")
    assert stations_on.read_text(encoding="utf-8") == STATIONS_ON.read_text(encoding="utf-8")

    assert (EXAMPLES / "leo_single_pass.yaml").exists()
    assert {path.name.split("_")[0] for path in (SATELLITE_ONLY, STATIONS_ON)} == {"leo"}


def terminals_of(spec: ScenarioSpec) -> dict[str, Any]:
    """The terminals of a case, by node id."""
    return {
        node_id: node
        for node_id, node in spec.nodes.items()
        if spec.node_profiles[node.profile_id].role is NodeRole.TERMINAL
    }


def test_both_cases_keep_the_parks_terminals_moving_and_differ_in_the_access_alone() -> None:
    """Both keep the same terminals — one in ten of each kind of the park's — where the page
    starts them and with the ``Node Profile`` the park gives each: nothing is held still, so every
    pedestrian and every vehicle goes round its closed loop in both cases, and a camera stands
    still. Both carry the same traffic to the same end, the park's core gateway, which stays in
    both; both declare the two satellites and the Feeder Station under the first shell. The main
    case has no station, sends every terminal over a Service Link to each satellite with the first
    experiment's VSAT, and joins the Feeder Station to the core; the control keeps the park's five
    stations, which grant its uplink, and links no terminal to a satellite."""
    by_satellite = build.satellite_only_case()
    by_stations = build.stations_case()
    shipped = park_builder.build_campus_binjiang_scenario()

    assert set(terminals_of(by_satellite)) == set(terminals_of(by_stations))
    assert len(terminals_of(by_satellite)) == 22
    assert terminals_of(by_satellite) == terminals_of(by_stations)
    kinds = [node_id.split("-")[0] for node_id in terminals_of(by_satellite)]
    assert (kinds.count("ped"), kinds.count("veh"), kinds.count("cam")) == (15, 4, 3)
    for node_id, node in terminals_of(by_satellite).items():
        assert node == shipped.nodes[node_id]
        mover = node.metadata["terminal_type"] in ("pedestrian", "vehicle")
        for case in (by_satellite, by_stations):
            mobility = case.node_profiles[node.profile_id].mobility
            assert mobility == shipped.node_profiles[node.profile_id].mobility
            assert (mobility.type == "mob.waypoints.v1") == mover
            if mover:
                assert mobility.params["closed_loop"] is True
                assert mobility.params["speed_mps"] == float(node.metadata["speed_mps"])

    traffic = [
        {
            flow_id: flow.model_dump(mode="json", exclude={"dst_node_id"})
            for flow_id, flow in case.traffic_flows.items()
        }
        for case in (by_satellite, by_stations)
    ]
    assert traffic[0] == traffic[1]
    for case in (by_satellite, by_stations):
        flows = case.traffic_flows.values()
        assert {flow.stop_s for flow in flows} == {build.DURATION_S}
        assert {flow.dst_node_id for flow in flows} == {park_builder.CORE_ID}
        # The park's traffic within capacity: twice a packet a second for a pedestrian, six for a
        # vehicle and eight for a camera.
        rates = {
            case.nodes[flow.src_node_id].metadata["terminal_type"]: flow.model.params["rate_pps"]
            for flow in flows
        }
        assert rates == {"pedestrian": 2.0, "vehicle": 6.0, "fixed_camera": 8.0}
        assert case.constellation_ref == "starlink-gen1@1.0.0"
        assert case.ground_origin is not None
        assert (case.ground_origin.latitude_deg, case.ground_origin.longitude_deg) == (30.0, 120.0)
        orbits = {node.orbit for node in case.nodes.values() if node.orbit is not None}
        assert {(orbit.shell_id, orbit.plane_index, orbit.satellite_index) for orbit in orbits} == {
            (build.SHELL_ID, 20, 19),
            (build.SHELL_ID, 67, 0),
        }
        feeder = [link for link in case.logical_links.values() if link.link_role is LinkRole.FEEDER]
        assert {(link.src_node_id, link.dst_node_id) for link in feeder} == {
            ("sat-1", build.FEEDER_STATION_ID),
            ("sat-2", build.FEEDER_STATION_ID),
        }
        assert park_builder.CORE_ID in case.nodes
    stations = {node_id for node_id in by_stations.nodes if node_id.startswith("bs-")}
    assert stations == {f"bs-{index}" for index in range(5)}
    assert not [node_id for node_id in by_satellite.nodes if node_id.startswith("bs-")]
    backbone = [
        [link for link in case.logical_links.values() if link.link_role is LinkRole.BACKBONE]
        for case in (by_satellite, by_stations)
    ]
    assert {(link.src_node_id, link.dst_node_id) for link in backbone[0]} == {
        (build.FEEDER_STATION_ID, park_builder.CORE_ID)
    }
    assert {(link.src_node_id, link.dst_node_id) for link in backbone[1]} == {
        (f"bs-{index}", park_builder.CORE_ID) for index in range(5)
    }
    service = [
        link for link in by_satellite.logical_links.values() if link.link_role is LinkRole.SERVICE
    ]
    assert {(link.src_node_id, link.dst_node_id) for link in service} == {
        (node_id, satellite)
        for node_id in terminals_of(by_satellite)
        for satellite in ("sat-1", "sat-2")
    }
    assert not [
        link for link in by_stations.logical_links.values() if link.link_role is LinkRole.SERVICE
    ]
    # The park's granted uplink stays in the control, on the park's access radio in band n78; a
    # terminal that speaks to a satellite speaks in its band, with the first experiment's VSAT,
    # which sends in a transmit slot of its own.
    for profile_id, profile in by_stations.node_profiles.items():
        if profile.role is NodeRole.TERMINAL:
            assert profile.interfaces[0].band_center_hz == 3.5e9
            assert profile.interfaces[0].protocol_stack.type == park_builder.GRANTED_UPLINK
        if profile_id.startswith("bj-base-station"):
            assert profile.interfaces[0].protocol_stack.type == park_builder.GRANTED_UPLINK
    for profile in by_satellite.node_profiles.values():
        if profile.role is NodeRole.TERMINAL:
            assert profile.interfaces[0].band_center_hz == 12e9
            assert profile.interfaces[0].protocol_stack.type == "mac.tdma.v1"


def test_both_cases_compile_and_each_binds_its_own_policy_of_handover() -> None:
    """Both documents compile against the platform's default catalogue. In the main case the
    policy of handover between satellites owns the next hop of every terminal, in its own stage,
    and is polled every 100 ms; the park's own policy of handover between stations is not bound
    there, for it has no station left. In the control the park's policy owns the next hop of every
    terminal, as the park ships, and the policy of the satellites is bound nowhere: it links no
    terminal to a satellite and would have nothing to decide."""
    by_satellite = compiled(build.satellite_only_case())
    by_stations = compiled(build.stations_case())

    binding = by_satellite.expanded_scenario.plugin_bindings[build.HANDOVER_INSTANCE_ID]
    assert binding.plugin_id == build.HANDOVER_PLUGIN_ID
    assert binding.trigger is not None and binding.trigger.interval_ms == build.DECISION_MS
    terminals = list(terminals_of(by_satellite.expanded_scenario))
    assert len(terminals) == 22
    for node_id in terminals:
        assert by_satellite.scoped_knob_owners[f"node:{node_id}::routing.next_hop"] == (
            build.HANDOVER_INSTANCE_ID
        )
    assert "satellite_handover" in [slot.stage_name for slot in by_satellite.control_dag]
    assert by_satellite.constellation is not None
    assert by_satellite.constellation.ref == "starlink-gen1@1.0.0"
    assert set(by_satellite.expanded_scenario.plugin_bindings) == {build.HANDOVER_INSTANCE_ID}

    assert set(by_stations.expanded_scenario.plugin_bindings) == {park_builder.HANDOVER_INSTANCE_ID}
    ground = by_stations.expanded_scenario.plugin_bindings[park_builder.HANDOVER_INSTANCE_ID]
    assert ground.plugin_id == park_builder.HANDOVER_PLUGIN_ID
    for node_id in terminals:
        assert by_stations.scoped_knob_owners[f"node:{node_id}::routing.next_hop"] == (
            park_builder.HANDOVER_INSTANCE_ID
        )
    assert by_stations.constellation is not None and by_stations.constellation.ref == (
        "starlink-gen1@1.0.0"
    )


@pytest.mark.parametrize("path", [SATELLITE_ONLY, STATIONS_ON], ids=lambda path: path.name)
def test_each_case_validates_through_the_command_line_as_the_readme_says(
    runner: CliRunner, tmp_path: Path, path: Path
) -> None:
    result = runner.invoke(app, ["validate", str(path), "--store-root", str(tmp_path / "store")])

    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("valid: build plan ")


# ---------------------------------------------------------------------------
# A short run of each case, and its measures
# ---------------------------------------------------------------------------


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def measured(
    tmp_path: Path, spec: ScenarioSpec, store: str
) -> tuple[RunManifest, measures.ParkMeasures]:
    store_root = tmp_path / store
    manifest = run_through_the_command_line(short_cut(spec), store_root)
    return manifest, measures.measures_of_run(store_root, manifest.run_id)


def test_a_short_run_of_the_main_case_ends_and_measures_every_terminal(tmp_path: Path) -> None:
    """Six terminals for six seconds: the run ends, its record carries the measures of each of
    the six, and the command of the measures reads them, from the manifest, with the traffic the
    manifest's own record gives. No satellite passes over the park in six seconds, so no terminal
    has service and nothing is delivered; the figures say so."""
    manifest, park = measured(tmp_path, build.satellite_only_case(), "satellite")

    assert manifest.runner_state.value == "succeeded"
    assert len(manifest.terminal_service) == len(SHORT_CUT_TERMINALS)
    assert {record.node_id for record in manifest.terminal_service} == set(SHORT_CUT_TERMINALS)
    assert park.terminals == len(SHORT_CUT_TERMINALS)
    assert park.service_from == measures.FROM_THE_MANIFEST
    assert park.mean_service_share == pytest.approx(0.0)
    assert park.mean_no_service_s == pytest.approx(SHORT_CUT_DURATION_S)
    assert park.worst_no_service_s == pytest.approx(SHORT_CUT_DURATION_S)
    assert park.satellite_handovers_per_terminal == 0.0
    assert park.beam_handovers_per_terminal == 0.0
    assert park.packets_sent == manifest.metrics_summary.total_e2e_packets_sent > 0
    assert park.packets_delivered == 0
    assert park.loss_share == 1.0
    assert park.mean_delay_ms is None
    recorded = {record.node_id: record for record in manifest.terminal_service}
    for terminal in park.per_terminal:
        record = recorded[terminal.node_id]
        assert terminal.service_share == pytest.approx(record.service_share)
        assert terminal.no_service_s == pytest.approx(record.no_service_s)
        assert terminal.satellite_handovers == record.satellite_handover_count
        assert terminal.beam_handovers == record.beam_handover_count
        assert terminal.packets_sent == record.packets_sent
        assert terminal.packets_delivered == record.packets_delivered
        assert terminal.loss_share == pytest.approx(record.loss_ratio)
        assert terminal.throughput_bps == pytest.approx(record.throughput_bps)


def test_a_short_run_of_the_control_ends_and_measures_every_terminal(tmp_path: Path) -> None:
    """The control's terminals are linked to no satellite, so the engine measures no service of
    theirs and the manifest carries no record of them; the command reads their six measures from
    the run's traces. The stations grant every packet an uplink and refuse none before the air, so
    each terminal has service over the whole run; nearly everything offered is delivered to the
    core, with the delay of the park's granted uplink — a slot of 5 ms — and of its backhaul, and
    not the 200 ms of the access frame the park had before it was rebuilt; the figures agree with
    the run's own summary."""
    manifest, park = measured(tmp_path, build.stations_case(), "stations")

    assert manifest.runner_state.value == "succeeded"
    assert not manifest.terminal_service
    assert park.terminals == len(SHORT_CUT_TERMINALS)
    assert {terminal.node_id for terminal in park.per_terminal} == set(SHORT_CUT_TERMINALS)
    assert park.service_from == measures.FROM_THE_PACKET_RECORDS
    assert park.mean_service_share == pytest.approx(1.0)
    assert park.mean_no_service_s == park.worst_no_service_s == 0.0
    assert park.satellite_handovers_per_terminal == park.beam_handovers_per_terminal == 0.0
    summary = manifest.metrics_summary
    assert park.packets_sent == summary.total_e2e_packets_sent > 0
    assert park.packets_delivered == summary.total_e2e_packets_delivered
    assert park.packets_delivered >= park.packets_sent - 2
    assert park.loss_share == pytest.approx(1.0 - summary.e2e_delivery_ratio)
    assert park.mean_delay_ms == pytest.approx(summary.mean_e2e_delay_ms)
    assert park.mean_delay_ms is not None
    # Within two slots of the access and two of the backhaul: the park's stations grant the uplink.
    assert (
        0.0
        < park.mean_delay_ms
        < 1000.0 * 2 * (park_builder.ACCESS_SLOT_S + park_builder.BACKHAUL_SLOT_S)
    )
    assert park.throughput_bps == pytest.approx(
        sum(terminal.throughput_bps for terminal in park.per_terminal)
    )


def test_the_command_of_the_measures_gives_the_same_figures_twice_on_one_run(
    tmp_path: Path,
) -> None:
    manifest = run_through_the_command_line(
        short_cut(build.satellite_only_case()), tmp_path / "store"
    )

    first = measures.measures_of_run(tmp_path / "store", manifest.run_id)
    again = measures.measures_of_run(tmp_path / "store", manifest.run_id)

    assert again == first
    assert measures.runs_csv([first]) == measures.runs_csv([again])


def test_two_runs_with_one_seed_give_the_same_measures(tmp_path: Path) -> None:
    """The same document and the same seed, run twice into two stores: the same run id, the same
    traces and the same measures, in either case."""
    for name, case in (("satellite", build.satellite_only_case), ("stations", build.stations_case)):
        first = run_through_the_command_line(short_cut(case()), tmp_path / f"{name}-a")
        again = run_through_the_command_line(short_cut(case()), tmp_path / f"{name}-b")

        assert again.run_id == first.run_id
        assert again.artifact_checksums == first.artifact_checksums
        assert again.terminal_service == first.terminal_service
        assert measures.measures_of_run(tmp_path / f"{name}-b", again.run_id) == (
            measures.measures_of_run(tmp_path / f"{name}-a", first.run_id)
        )


def the_command(*arguments: str) -> str:
    """What ``measures.py`` prints for ``arguments``, run as the README runs it."""
    completed = subprocess.run(
        [sys.executable, str(EXAMPLES / "leo_park" / "measures.py"), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


def test_the_command_lays_out_the_same_figures_as_a_table_as_csv_and_as_json(
    tmp_path: Path,
) -> None:
    """Run as a script, the command prints its measures as a table, as CSV and as JSON, and the
    three carry the same figures."""
    manifest = run_through_the_command_line(short_cut(build.stations_case()), tmp_path / "store")
    arguments = ("--store-root", str(tmp_path / "store"), manifest.run_id)

    table = the_command(*arguments)
    (row,) = list(csv.DictReader(the_command("--csv", *arguments).splitlines()))
    (record,) = json.loads(the_command("--json", *arguments))

    assert "| Measure | leo-park-by-stations (" in table
    assert "| Mean share of time with service | 1.0000 |" in table
    assert row == {key: str(value) for key, value in record.items()}
    assert int(row["terminals"]) == len(SHORT_CUT_TERMINALS)
    assert row["run_id"] == manifest.run_id
    assert (
        float(row["packets_delivered"])
        == record["packets_delivered"]
        == (manifest.metrics_summary.total_e2e_packets_delivered)
    )


# ---------------------------------------------------------------------------
# The design of the experiment, by the mathematics of orbits
# ---------------------------------------------------------------------------


def _positions_of_the_shell(shell: OrbitalShell, at_s: float) -> npt.NDArray[np.float64]:
    """Where every satellite of ``shell`` stands at ``at_s`` in the frame fixed to the Earth, one
    row a satellite in the order ``(plane, satellite)``, as :func:`satellite_state` places them
    one at a time: the same closed form, computed for all of them at once."""
    radius = EARTH_RADIUS_M + shell.altitude_km * 1000.0
    plane = np.repeat(np.arange(shell.plane_count), shell.satellites_per_plane)
    index = np.tile(np.arange(shell.satellites_per_plane), shell.plane_count)
    argument = (
        np.radians(
            [initial_phase_deg(shell, int(p), int(i)) for p, i in zip(plane, index, strict=True)]
        )
        + mean_motion_radps(shell.altitude_km * 1000.0) * at_s
    )
    node = np.radians([plane_raan_deg(shell, int(p)) for p in plane])
    inclination = math.radians(shell.inclination_deg)
    cosine, sine = np.cos(argument), np.sin(argument)
    cosine_node, sine_node = np.cos(node), np.sin(node)
    position = radius * np.stack(
        (
            cosine_node * cosine - sine_node * sine * math.cos(inclination),
            sine_node * cosine + cosine_node * sine * math.cos(inclination),
            sine * math.sin(inclination),
        ),
        axis=1,
    )
    turned = EARTH_ANGULAR_VELOCITY_RADPS * at_s
    return np.stack(
        (
            math.cos(turned) * position[:, 0] + math.sin(turned) * position[:, 1],
            math.cos(turned) * position[:, 1] - math.sin(turned) * position[:, 0],
            position[:, 2],
        ),
        axis=1,
    )


def test_the_run_is_long_enough_for_a_terminal_to_live_through_a_change_of_satellite() -> None:
    """With the phases the preset gives the first shell at the start of the simulation, the beams
    of exactly two of its 1,584 satellites pass over the park during the run: the one the
    experiment names ``sat-1`` at about 1,397 s and the one it names ``sat-2`` at about 2,249 s,
    in that order. No other satellite's beams reach the park before the run ends, so the two the
    documents declare are the two a terminal can be served by, and a terminal that lives through
    both passages has changed satellite once. The figures come from the orbits and the layout of
    the beams, and not from the engine."""
    constellation = build_starlink_gen1_constellation()
    shell = next(shell for shell in constellation.shells if shell.shell_id == build.SHELL_ID)
    assert shell.satellite_count == 1584
    layout = layout_of(constellation, shell.altitude_km, band=constellation.service_band)
    park = ground_position_m(30.0, 120.0)

    # The computation for the whole shell at once places a satellite where the engine's own
    # closed form places it.
    for plane_index, satellite_index in ((20, 19), (67, 0)):
        row = plane_index * shell.satellites_per_plane + satellite_index
        for at_s in (0.0, 1397.0, build.DURATION_S - 1.0):
            state = satellite_state(shell, plane_index, satellite_index, at_s)
            assert np.allclose(_positions_of_the_shell(shell, at_s)[row], state.position_m)

    step_s = 1.0
    held: dict[int, list[float]] = {}
    for at_s in np.arange(0.0, build.DURATION_S, step_s):
        positions = _positions_of_the_shell(shell, float(at_s))
        directions = park - positions
        directions /= np.linalg.norm(directions, axis=1, keepdims=True)
        zenith = positions / np.linalg.norm(positions, axis=1, keepdims=True)
        # Only a satellite over the park's side of the Earth, and within about 8° of its zenith,
        # can hold the park in a beam: the rest are left out before the beams are read.
        over = np.einsum("sd,d->s", positions, park) > 0.0
        high = np.einsum("sd,sd->s", directions, -zenith) > math.cos(math.radians(8.0))
        for index in np.flatnonzero(over & high):
            state = satellite_state(
                shell,
                int(index) // shell.satellites_per_plane,
                int(index) % shell.satellites_per_plane,
                float(at_s),
            )
            u, v = uv_coordinates(state.position_m, satellite_axes(state), park)
            if layout.beam_at(float(u), float(v)) is not None:
                held.setdefault(int(index), []).append(float(at_s))
    passages = sorted((times[0], times[-1] + step_s, row) for row, times in held.items())
    claims = [
        (row // shell.satellites_per_plane, row % shell.satellites_per_plane)
        for _, _, row in passages
    ]

    assert claims == [(20, 19), (67, 0)]
    (first, second) = [(start, end) for start, end, _row in passages]
    assert first[0] == pytest.approx(1397.0, abs=1.5) and 3.0 < first[1] - first[0] < 6.0
    assert second[0] == pytest.approx(2249.0, abs=1.5) and 1.5 < second[1] - second[0] < 5.0
    assert second[1] < build.DURATION_S


# ---------------------------------------------------------------------------
# The figures recorded
# ---------------------------------------------------------------------------


def test_the_figures_recorded_are_those_of_the_runs_the_documents_make() -> None:
    """The results document names the run of each case by the id the platform gives it from its
    document alone, so the figures beside the ids are the figures of these documents; the README
    and the design note name the same runs."""
    rows = {
        row["scenario_id"]: row
        for row in csv.DictReader(RESULTS.read_text(encoding="utf-8").splitlines())
    }
    run_ids = {}
    for case, scenario_id in (
        (build.satellite_only_case, build.SATELLITE_ONLY_ID),
        (build.stations_case, build.STATIONS_ON_ID),
    ):
        spec = case()
        run_ids[scenario_id] = derive_run_id(
            compiled(spec),
            ReferenceDiscreteEventAdapter(),
            replay_mode=ReplayMode.LIVE_REEXEC,
            parent_run_id=None,
            experiment_id=None,
        )
        row = rows[scenario_id]
        assert row["run_id"] == run_ids[scenario_id]
        assert int(row["base_seed"]) == spec.base_seed
        assert float(row["duration_s"]) == build.DURATION_S
        assert int(row["terminals"]) == 22
        assert row["constellation_ref"] == build.CONSTELLATION_REF

    text = README.read_text(encoding="utf-8") + DESIGN_NOTE.read_text(encoding="utf-8")
    for run_id in run_ids.values():
        assert run_id in text


#: The columns of the record whose figures the tables of the README and of the design note set out
#: in the second experiment's own section, written as the command of the measures writes them.
TABULAR_COLUMNS: tuple[str, ...] = ("throughput_bps", "mean_delay_ms", "loss_share")


def _section(text: str, heading: str) -> str:
    """The part of ``text`` from the line after ``heading`` to the next heading of its level or
    above."""
    start = text.index(heading + "\n") + len(heading) + 1
    level = len(heading) - len(heading.lstrip("#"))
    following = re.search(rf"^#{{1,{level}}} ", text[start:], flags=re.MULTILINE)
    return text[start : start + following.start()] if following else text[start:]


def test_the_figures_the_documents_set_out_are_those_of_the_record() -> None:
    """The README and the design note set the two runs out in a table, in the second experiment's
    own section, each figure written as the command of the measures writes it. Every figure there
    is the record's. The record carries the figures of the runs the engine of this branch makes of
    the two documents, and it was first written on the rebuilt park from runs of the engine before
    the timing of the radio interface joined the satellite line, which put 514 packets on the air
    where this engine puts 479: a table that kept the figures of those runs would describe runs
    of another engine. This failed on both documents while they carried the other engine's figures,
    and passes when they carry the record's."""
    rows = list(csv.DictReader(RESULTS.read_text(encoding="utf-8").splitlines()))
    assert {row["scenario_id"] for row in rows} == {
        build.SATELLITE_ONLY_ID,
        build.STATIONS_ON_ID,
    }
    sections = (
        _section(
            README.read_text(encoding="utf-8"),
            "## Satellites: the park by satellite alone and by its stations",
        ),
        _section(
            DESIGN_NOTE.read_text(encoding="utf-8"),
            "### The second experiment, as run: the park by satellite alone and by its stations",
        ),
    )
    formats = {name: format_ for name, _title, format_ in measures.MEASURES}
    for row in rows:
        figures = [formats[name].format(float(row[name])) for name in TABULAR_COLUMNS]
        figures.append(f"{int(row['packets_sent']):,} / {int(row['packets_delivered']):,}")
        for section in sections:
            for figure in figures:
                assert figure in section, (row["scenario_id"], figure)
