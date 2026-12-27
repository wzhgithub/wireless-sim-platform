"""Seam S5 — the ``Scenario Preset`` ``wsim.campus-walk`` and the two example scenarios made with
it, which are the scene of the reference page 课题四 as the platform ships it.

The bundle holds the station and the two terminals under the two turns of the uplink; each
example supplies the place, the links, the traffic and the environment; and what the two make
together is the scene of the venue 步行园区. The examples are run through the ``wsim`` command
line by ``test_examples.py``, which pins what each delivers; here the bundle and the examples are
held to the scene they are made from, the turn each example takes is read from what the command
line compiles, and what each leaves undelivered is read from the engine's view of its queues when
the run is over.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_engine_and_golden_phy.support import interface_target
from typer.testing import CliRunner

from plugins_examples import official_manifests
from presets_examples.venues import build_campus_walk_scenario
from presets_examples.venues.campus_walk import campus_walk_profiles
from wsim.cli.common import load_scenario
from wsim.compiler import compile_scenario, load_preset_file
from wsim.compiler.presets import expand_presets
from wsim.contracts import PluginKind, ScenarioPreset, ScenarioSpec
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest

EXAMPLES = Path(__file__).resolve().parents[2] / "scenarios_examples"
PRESET_FILE = Path(__file__).resolve().parents[2] / "presets_examples" / "campus_walk.yaml"
PRESET = load_preset_file(PRESET_FILE)

#: Each example with the turn its two terminals take.
EXAMPLES_BY_TURN = {
    "campus_walk.yaml": "alike",
    "campus_walk_pedestrian_first.yaml": "pedestrian_first",
}
#: The packets waiting in each node's queue when its minute is over. The packets an example does
#: not deliver are these and one more: Pedestrian A's oldest unsent packet, which is on the
#: air when the run ends.
WAITING_AT_THE_END = {
    "campus_walk.yaml": {"gnb-01": 0, "pedestrian-a": 2999, "terminal-b": 0},
    "campus_walk_pedestrian_first.yaml": {"gnb-01": 0, "pedestrian-a": 0, "terminal-b": 3000},
}
#: How long before the end every packet has been created and every slot but the last has opened:
#: after it no packet is delivered, and one leaves Pedestrian A's queue.
BEFORE_THE_END_S = 0.001


def composed(example: str) -> ScenarioSpec:
    """The example as the command line composes it with the bundle: the bundle's profiles and
    default analyzer under the example's own sections."""
    return expand_presets(
        load_scenario(EXAMPLES / example),
        {(PRESET.preset_id, PRESET.version): PRESET},
    )


def queue_depths(adapter: ReferenceDiscreteEventAdapter, example: str) -> dict[str, int]:
    """How many packets wait in the queue of each node's Radio Interface in the engine's view."""
    return {
        node_id: adapter.snapshot_views([interface_target(node_id)])[
            f"iface:{node_id}:rf0"
        ].queue_depth
        for node_id in WAITING_AT_THE_END[example]
    }


def test_the_bundle_is_the_page_s_network_under_its_two_turns() -> None:
    assert PRESET.preset_id == "wsim.campus-walk"
    assert PRESET.version == "1.0.0"
    assert PRESET.node_profiles == campus_walk_profiles()
    assert PRESET.plugin_bindings == {}
    assert PRESET.remove_ids == {}
    [report] = PRESET.default_analyzers.values()
    assert (report.plugin_id, report.plugin_version) == ("analyzer.delivery_stats", "1.0.0")

    # The two turns share one frame and never a slot: the station sends between the uplink slots,
    # and the two terminals never transmit at once.
    slots = {
        profile_id: profile.interfaces[0].protocol_stack.params["tx_slots"]
        for profile_id, profile in PRESET.node_profiles.items()
    }
    frames = {
        profile.interfaces[0].protocol_stack.params["frame_duration_s"]
        for profile in PRESET.node_profiles.values()
    }
    assert frames == {0.02}
    station = set(slots["cw-base-station"])
    alike = set(slots["cw-pedestrian"]) | set(slots["cw-fixed-terminal"])
    favoured = set(slots["cw-pedestrian-first"]) | set(slots["cw-fixed-second"])
    assert station == set(range(1, 20, 2))
    assert alike == favoured == set(range(0, 20, 2))
    assert not set(slots["cw-pedestrian"]) & set(slots["cw-fixed-terminal"])
    assert len(slots["cw-pedestrian"]) == len(slots["cw-fixed-terminal"]) == 5
    assert len(slots["cw-pedestrian-first"]) == 6 and len(slots["cw-fixed-second"]) == 4

    # Every plugin the bundle names is one the platform's default registry serves, and the bundle
    # binds no control policy: its turns are fixed in its slot tables.
    manifests = official_manifests()
    for binding in (*PRESET.plugin_bindings.values(), *PRESET.default_analyzers.values()):
        assert manifests[binding.plugin_id, binding.plugin_version].kind is PluginKind.ANALYZER


@pytest.mark.parametrize("example", sorted(EXAMPLES_BY_TURN))
def test_each_example_with_the_bundle_is_the_scene_of_the_walking_campus(example: str) -> None:
    """The example and the bundle make the scene the venue's module builds for that turn, with the
    bundle's delivery report beside it."""
    scene = build_campus_walk_scenario(EXAMPLES_BY_TURN[example])
    expanded = composed(example)

    assert expanded.model_copy(update={"plugin_bindings": {}}) == scene
    assert set(expanded.plugin_bindings) == {"delivery-report"}


def test_the_command_line_compiles_each_example_with_its_turn(
    runner: CliRunner, tmp_path: Path
) -> None:
    from wsim.cli.main import app

    for example, turn in EXAMPLES_BY_TURN.items():
        validated = runner.invoke(
            app,
            [
                "validate",
                str(EXAMPLES / example),
                "--preset",
                str(PRESET_FILE),
                "--store-root",
                str(tmp_path / "store"),
                "--json",
            ],
        )

        assert validated.exit_code == 0, validated.output
        plan = validated.stdout
        pedestrian_profile = (
            "cw-pedestrian-first" if turn == "pedestrian_first" else "cw-pedestrian"
        )
        assert f'"profile_id": "{pedestrian_profile}"' in plan
        assert '"valid": true' in plan


@pytest.mark.parametrize("example", sorted(WAITING_AT_THE_END))
def test_what_each_example_leaves_undelivered_when_its_minute_is_over(example: str) -> None:
    """No packet fails in either run, and every packet a flow creates but the run does not deliver
    is accounted for at the end. Under the alike turn Pedestrian A asks for a fifth more than its
    turn carries, so 3,000 of its uplink packets are not delivered; under the turn that favours it
    A's turn carries all it asks for, and it is Terminal B that asks for more than its smaller
    turn carries: its last 3,000 wait in its queue. All of these wait in a queue but one of A's,
    which is on the air when the run ends: the run ends at 60.000 s, the instant at which the
    engine opens A's first slot of a new frame, so the packet leaves A's queue there and its
    reception falls after the run."""
    spec = composed(example)
    plan = compile_scenario(spec, reference_capability_manifest(), plugins=official_manifests())
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, spec.base_seed)
    adapter.step_until(spec.duration_s - BEFORE_THE_END_S)
    before = queue_depths(adapter, example)
    delivered_before = adapter.collect_results().metrics_summary.total_e2e_packets_delivered
    adapter.step_until(spec.duration_s)
    summary = adapter.collect_results().metrics_summary
    waiting = queue_depths(adapter, example)

    assert summary.failure_reason_counts == {}
    assert summary.total_e2e_packets_sent - summary.total_e2e_packets_delivered == sum(
        before.values()
    )
    assert summary.total_e2e_packets_delivered == delivered_before
    assert waiting == WAITING_AT_THE_END[example]
    assert before["pedestrian-a"] == waiting["pedestrian-a"] + 1
    assert {node_id for node_id in waiting if before[node_id] != waiting[node_id]} == {
        "pedestrian-a"
    }


def test_the_bundle_conforms_as_a_scenario_preset() -> None:
    assert isinstance(PRESET, ScenarioPreset)
    assert set(PRESET.node_profiles) == {
        "cw-base-station",
        "cw-pedestrian",
        "cw-fixed-terminal",
        "cw-pedestrian-first",
        "cw-fixed-second",
    }
