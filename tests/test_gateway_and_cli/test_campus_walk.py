"""Seam S5 — the ``Scenario Preset`` ``wsim.campus-walk`` and the two example scenarios made with
it, which are the scene of the reference page 课题四 as the platform ships it.

The bundle holds the station and the two terminals under the two turns of the uplink; each
example supplies the place, the links, the traffic and the environment; and what the two make
together is the scene of the venue 步行园区, with the central building's blockage carried by a
channel trace that the built-in ray caster casts along the walk. The examples are run through the
``wsim`` command line by ``test_examples.py``, which pins what each delivers; here the bundle and
the examples are held to the scene they are made from — the scene the venue's module builds, with
its Radio Interfaces traced, its environment passthrough and the ray caster bound — the turn each
example takes is read from what the command line compiles, and what each leaves undelivered is
read from the engine's view of its queues and of its packets when the run is over.
"""

from __future__ import annotations

import json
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
from wsim.contracts import (
    ChannelAuthorityMode,
    PluginKind,
    PluginManifest,
    ScenarioPreset,
    ScenarioSpec,
    sha256_canonical,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.materializer import MaterializationRunner
from wsim.scheduler.official import official_plugins
from wsim.store import SqliteArtifactStore

from .support import write_yaml

EXAMPLES = Path(__file__).resolve().parents[2] / "scenarios_examples"
PRESET_FILE = Path(__file__).resolve().parents[2] / "presets_examples" / "campus_walk.yaml"
PRESET = load_preset_file(PRESET_FILE)

#: The built-in ray caster, by the id the platform registers it under.
RAY_CASTER = "plugins_examples.geometry_propagation"

#: Each example with the turn its two terminals take.
EXAMPLES_BY_TURN = {
    "campus_walk.yaml": "alike",
    "campus_walk_pedestrian_first.yaml": "pedestrian_first",
}
#: The packets waiting in each node's queue when its minute is over.
WAITING_AT_THE_END = {
    "campus_walk.yaml": {"gnb-01": 0, "pedestrian-a": 5550, "terminal-b": 0},
    "campus_walk_pedestrian_first.yaml": {"gnb-01": 0, "pedestrian-a": 3009, "terminal-b": 3000},
}
#: The packets an example loses: each fails behind the central building on its last attempt. In
#: the alike run they are 7 of Pedestrian A's uplink and 68 of the station's downlink to A; in
#: the other, 78 and 68.
LOST_AFTER_THE_LAST_ATTEMPT = {"campus_walk.yaml": 75, "campus_walk_pedestrian_first.yaml": 146}
#: What a traced example changes in the scene the venue's module builds: the coupling the
#: passthrough environment keeps for the pair of terminals no trace covers, the page's law.
COUPLING = {
    "interference_coupling_exponent": 3.0,
    "interference_coupling_reference_distance_m": 1.0,
    "interference_coupling_reference_loss_db": 43.0,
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
    """The example and the bundle make the scene the venue's module builds for that turn, with
    three things changed so that the trace is the only loss authority of the run: every Radio
    Interface takes its loss from the trace, the environment is passthrough, and the built-in ray
    caster is bound beside the bundle's delivery report."""
    scene = build_campus_walk_scenario(EXAMPLES_BY_TURN[example])
    # The example gives the three profiles its nodes mount, traced; the two of the other turn
    # stay the bundle's.
    mounted = {node.profile_id for node in scene.nodes.values()}
    profiles = {
        profile_id: profile.model_copy(
            update={
                "interfaces": tuple(
                    interface.model_copy(
                        update={"channel_mode": ChannelAuthorityMode.MEASURED_LOSS_TRACE}
                    )
                    for interface in profile.interfaces
                )
            }
        )
        if profile_id in mounted
        else profile
        for profile_id, profile in scene.node_profiles.items()
    }
    passthrough = scene.environment.propagation.model_copy(
        update={"type": "prop.passthrough.v1", "params": COUPLING}
    )
    traced = scene.model_copy(
        update={
            "node_profiles": profiles,
            "environment": scene.environment.model_copy(update={"propagation": passthrough}),
        }
    )
    expanded = composed(example)
    geometry = expanded.plugin_bindings["geometry"]
    # The ray caster is bound at the version the registry serves it under: 1.1.0, the one whose
    # links follow an end that walks.
    ray_caster = official_manifests()[RAY_CASTER, "1.1.0"]

    assert expanded.model_copy(update={"plugin_bindings": {}}) == traced
    assert set(expanded.plugin_bindings) == {"geometry", "delivery-report"}
    assert (geometry.plugin_id, geometry.plugin_version) == (
        ray_caster.plugin_id,
        ray_caster.version,
    )
    assert expanded.data_bindings == ()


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
def test_what_each_example_leaves_undelivered_when_its_minute_is_over(
    example: str, store: SqliteArtifactStore
) -> None:
    """Every packet a flow creates is delivered, lost after its last attempt, waiting in a queue
    at the end or on the air as the run ends. Behind the central building about half of
    Pedestrian A's transmissions fail and are sent again, and every attempt takes a slot of
    its turn; a few packets are lost after their last attempt, and the rest of what is not
    delivered waits. Under the alike turn A asks for a fifth more than its turn carries, and the
    sending again behind the building holds back more: 5,550 wait in its queue at the end. Under
    the turn that favours A its turn carries exactly its load, so a backlog made behind the
    building is never worked off: 3,009 wait in A's queue, and 3,000 in Terminal B's, which asks
    for more than its smaller turn carries. One packet of A's leaves its queue at 60.000 s, the
    instant at which the engine opens A's first slot of a new frame, and is on the air when the
    run ends."""
    spec = composed(example)
    plugins = official_plugins()
    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        plugins=plugins.manifests,
        materialized_plugins=plugins.materialized_plugins,
        materializer=MaterializationRunner(store),
    )
    [artifact] = plan.materialized_irs
    trace = store.verify_file_sha256(artifact.uri, artifact.artifact_sha256)
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {artifact.ir_id: trace}, spec.base_seed)
    adapter.step_until(spec.duration_s - BEFORE_THE_END_S)
    before = queue_depths(adapter, example)
    delivered_before = adapter.collect_results().metrics_summary.total_e2e_packets_delivered
    adapter.step_until(spec.duration_s)
    output = adapter.collect_results()
    summary = output.metrics_summary
    waiting = queue_depths(adapter, example)
    delivered = {
        (record.lineage.flow_id, record.lineage.flow_packet_id)
        for record in output.packet_records
        if record.delivered_e2e
    }
    lost = {
        (record.lineage.flow_id, record.lineage.flow_packet_id)
        for record in output.packet_records
        if record.lineage.attempt_id == 4 and not record.delivered_hop
    } - delivered

    assert len(delivered) == summary.total_e2e_packets_delivered
    assert len(lost) == LOST_AFTER_THE_LAST_ATTEMPT[example]
    assert summary.total_e2e_packets_sent == len(delivered) + len(lost) + sum(waiting.values()) + 1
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


# --------------------------------------------------------------------------
# The store the examples run against
# --------------------------------------------------------------------------


#: Where the two channel tracers' manifests are kept as the build before this one shipped them —
#: at ``1.0.0``, before a traced link could name the mobility of an end that walks. The modules of
#: that build, read from the history of the repository, wrote them.
MANIFESTS_OF_THE_BUILD_BEFORE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "plugin_manifests"
)

#: The digest of each of those manifests, as that build computed it. A store that build seeded
#: holds them under ``1.0.0``; the fixtures are held to them, so that they are what was written and
#: not a guess at it.
DIGEST_OF_THE_BUILD_BEFORE = {
    "plugins_examples.geometry_propagation": (
        "3726768ab906960326c3b8574800a091c5bb58eef34d1e1cbc2d68126395777b"
    ),
    "plugins_examples.sionna_rt_channel": (
        "a9f550abc13bebc659d6253a8b50b8944269a42c7132c63cd53b33578738f515"
    ),
}


def registry_of_the_build_before() -> dict[tuple[str, str], PluginManifest]:
    """What the build before this one registered: every official plugin as it is offered now, and
    the two channel tracers as that build offered them, at ``1.0.0``."""
    before = {
        manifest.plugin_id: manifest
        for path in sorted(MANIFESTS_OF_THE_BUILD_BEFORE.glob("*.json"))
        for manifest in (PluginManifest.model_validate_json(path.read_text(encoding="utf-8")),)
    }
    assert {manifest.plugin_id: sha256_canonical(manifest) for manifest in before.values()} == (
        DIGEST_OF_THE_BUILD_BEFORE
    )
    return {
        (manifest.plugin_id, manifest.version): before.get(manifest.plugin_id, manifest)
        for manifest in official_manifests().values()
    }


def test_the_examples_need_only_a_fresh_store(runner: CliRunner, tmp_path: Path) -> None:
    """Nothing is seeded into a store by hand for the walking campus: a store that holds no
    plugin, no preset and no asset compiles both examples once the command line registers the
    official plugins in it and the bundle is named by ``--preset``, and afterwards the store
    holds that registry, that bundle and nothing else."""
    from wsim.cli.main import app

    store_root = tmp_path / "store"
    with SqliteArtifactStore(store_root) as empty:
        assert empty.list_presets() == []
        assert empty.list_assets() == []

    for example in sorted(EXAMPLES_BY_TURN):
        validated = runner.invoke(
            app,
            [
                "validate",
                str(EXAMPLES / example),
                "--preset",
                str(PRESET_FILE),
                "--store-root",
                str(store_root),
            ],
        )

        assert validated.exit_code == 0, validated.output

    manifests = official_manifests()
    with SqliteArtifactStore(store_root) as store:
        assert [(preset_id, version) for preset_id, version, _ in store.list_presets()] == [
            (PRESET.preset_id, PRESET.version)
        ]
        assert store.list_assets() == []
        for key, manifest in manifests.items():
            assert store.get_plugin(*key) == manifest


def test_a_store_kept_from_an_earlier_build_compiles_again(
    runner: CliRunner, tmp_path: Path
) -> None:
    """A store seeded by the build before this one holds the two tracers' manifests at ``1.0.0``
    as that build wrote them, and the command line registers the official plugins at the start of
    every compile. The tracers take a version of their own now, so the two no longer meet: the
    store opens, and a scenario that binds no tracer compiles on it. A scenario written before,
    which binds the ray caster by a range, compiles too — the range resolves to ``1.1.0``, the
    newest version the registry offers — and one that names ``1.0.0`` exactly is answered as the
    platform answers a version it no longer serves: not found, with the version it does serve,
    and never as a fault of the store's integrity."""
    from wsim.cli.main import app

    kept = tmp_path / "kept"
    with SqliteArtifactStore(kept) as store:
        for manifest in registry_of_the_build_before().values():
            store.register_plugin(manifest)

    # The store opens, and a scenario that binds no tracer compiles on it.
    validated = runner.invoke(
        app, ["validate", str(EXAMPLES / "plain_link.yaml"), "--store-root", str(kept)]
    )
    assert validated.exit_code == 0, validated.output

    # A scenario written before binds the ray caster by the version it names.
    def written_before(version: str) -> Path:
        scenario = load_scenario(EXAMPLES / "campus_walk.yaml")
        binding = scenario.plugin_bindings["geometry"].model_copy(
            update={"plugin_version": version}
        )
        return write_yaml(
            tmp_path,
            f"before-{version.replace('.', '_')}.yaml",
            scenario.model_copy(
                update={"plugin_bindings": {**scenario.plugin_bindings, "geometry": binding}}
            ).model_dump(mode="json"),
        )

    by_range = runner.invoke(
        app,
        [
            "validate",
            str(written_before("^1.0.0")),
            "--preset",
            str(PRESET_FILE),
            "--store-root",
            str(kept),
            "--json",
        ],
    )
    assert by_range.exit_code == 0, by_range.output
    plan = json.loads(by_range.stdout)["build_plan"]
    assert [(plugin["plugin_id"], plugin["version"]) for plugin in plan["resolved_plugins"]] == [
        ("analyzer.delivery_stats", "1.0.0"),
        (RAY_CASTER, "1.1.0"),
    ]
    assert plan["expanded_scenario"]["plugin_bindings"]["geometry"]["plugin_version"] == "1.1.0"

    exactly = runner.invoke(
        app,
        [
            "validate",
            str(written_before("1.0.0")),
            "--preset",
            str(PRESET_FILE),
            "--store-root",
            str(kept),
        ],
    )
    assert exactly.exit_code != 0, exactly.output
    assert "RESOURCE_NOT_FOUND" in exactly.output
    assert f"{RAY_CASTER}@1.0.0" in exactly.output
    assert "1.1.0" in exactly.output
    assert "ARTIFACT_INTEGRITY_ERROR" not in exactly.output

    # What the kept store held before is still there, beside what this build registered.
    with SqliteArtifactStore(kept) as store:
        assert (
            sha256_canonical(store.get_plugin(RAY_CASTER, "1.0.0"))
            == DIGEST_OF_THE_BUILD_BEFORE[RAY_CASTER]
        )
        assert store.get_plugin(RAY_CASTER, "1.1.0") == official_manifests()[RAY_CASTER, "1.1.0"]
