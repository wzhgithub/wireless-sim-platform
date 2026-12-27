"""The second scenario of the satellite line: ``leo_bent_pipe.yaml``.

A terminal and a gateway at the park, joined through one satellite of the Starlink constellation by
its ``Service Link`` and its ``Feeder Link``: a ``Transparent Payload``, under the channel of
TR 38.811. The packets that go on the air while the satellite serves the park are judged once, at
the ground, with the delay of both legs; the others are refused before the air, because the park
stands outside the pattern of the satellite's beams.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
from typer.testing import CliRunner

from presets_examples.constellations import build_starlink_gen1_constellation
from wsim.cli.common import load_scenario
from wsim.compiler import compile_scenario
from wsim.contracts import FailureReasonCode, RunManifest
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.orbits import satellite_state, to_local_frame

ROOT = Path(__file__).resolve().parents[2]
SCENARIO = ROOT / "scenarios_examples" / "leo_bent_pipe.yaml"
SPEED_OF_LIGHT_MPS = 299_792_458.0
SIGNAL_ARRIVED = "signal_arrived"


@pytest.fixture(scope="module")
def run(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ReferenceDiscreteEventAdapter]:
    """The scenario run once to its end on the reference engine."""
    spec = load_scenario(SCENARIO)
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(compile_scenario(spec, reference_capability_manifest()), {}, spec.base_seed)
    adapter.step_until(spec.duration_s)
    yield adapter


def test_the_scenario_names_the_channel_of_the_report_and_a_transparent_path() -> None:
    spec = load_scenario(SCENARIO)

    assert spec.constellation_ref == "starlink-gen1@1.0.0"
    assert spec.environment.propagation.type == "prop.ntn_38_811.v1"
    assert {link.link_role.value for link in spec.logical_links.values()} == {"service", "feeder"}
    assert {node.profile_id for node in spec.nodes.values()} == {"terminal", "gateway", "satellite"}
    orbit = spec.nodes["sat-1"].orbit
    assert orbit is not None and (orbit.shell_id, orbit.plane_index, orbit.satellite_index) == (
        "shell-570-70",
        11,
        0,
    )


def test_packets_sent_while_the_satellite_serves_the_park_are_judged_once_with_both_delays(
    run: ReferenceDiscreteEventAdapter,
) -> None:
    records = run.collect_results().packet_records
    delivered = [record for record in records if record.delivered_hop]
    refused = [
        record for record in records if record.failure_reason is FailureReasonCode.LINK_OUTAGE
    ]

    assert 500 < len(delivered) < 2000
    # The park is served for a few seconds around the closest approach of the pass, about 513 s.
    assert 505.0 < delivered[0].sim_time_s < 513.0
    assert 513.0 < delivered[-1].sim_time_s < 525.0
    assert all(record.rx_power_dbm is None for record in refused)
    assert {record.dst_node_id for record in delivered} == {"gw", "ue"}

    arrivals = [event for event in run.collect_trace_events() if event.event_kind == SIGNAL_ARRIVED]
    delays = [event.payload["delay_s"] for event in arrivals]
    assert delays
    # The two legs at the altitude of the shell: twice the range over the speed of light.
    shell = next(
        item
        for item in build_starlink_gen1_constellation().shells
        if item.shell_id == "shell-570-70"
    )
    satellite = to_local_frame(satellite_state(shell, 11, 0, 513.0).position_m, 30.0, 120.0)
    range_m = float(np.linalg.norm(satellite - np.array([0.0, 0.0, 3.0])))
    assert min(delays) == pytest.approx(2.0 * range_m / SPEED_OF_LIGHT_MPS, rel=0.01)


def test_the_scenario_runs_from_the_command_line(tmp_path: Path) -> None:
    from wsim.cli.main import app

    result = CliRunner().invoke(
        app, ["run", str(SCENARIO), "--store-root", str(tmp_path / "authority"), "--json"]
    )

    assert result.exit_code == 0, result.output
    manifest = RunManifest.model_validate(json.loads(result.stdout))
    assert manifest.constellation_ref == "starlink-gen1@1.0.0"
    assert manifest.metrics_summary.total_e2e_packets_delivered > 500
    assert manifest.metrics_summary.failure_reason_counts["LINK_OUTAGE"] > 5000
