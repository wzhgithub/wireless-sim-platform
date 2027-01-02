"""M4-T07 — a scene composed from what the caller declares, node by node.

:func:`~wsim.scene_builders.scenario_composer.compose_scenario` builds a ``Twin Scene Bundle`` from
one declarative mapping: the nodes with their radios, the links between them, the traffic, the
jammers and the control policies bound over them. Nothing is placed or invented for the caller: a
node stands where the declaration puts it and mounts the radio the declaration describes.

Every scene the tests accept is compiled by the real compiler inside the composer, and once more
through the compiler's public seam. The scenes that are run are run on the real reference engine
by the real runner and read by the real replay. Every scene the tests refuse is refused as a
``SchemaValidationError`` that answers 400 and names a reason. Nothing stands in for any of them.

The scenes are made in a park of 400 m by 300 m with two routes: ``walk``, a closed loop of 80 m
by 80 m taken at 1.2 m/s, and ``road``, 360 m along y = 200 m taken at 12 m/s. A station that
grants the uplink divides each slot of 1 ms into 50 ``Physical Resource Blocks``; a packet of 64
bytes at MCS 0 takes 36 of them, so one fits in a slot and two do not.
"""

from __future__ import annotations

import builtins
import copy
import io
import os
import random
import re
import signal
import time
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import Any, cast

import numpy as np
import pytest
from pydantic import ValidationError as ModelError

from plugins_examples.handover_a3 import HandoverA3Policy, handover_a3_manifest
from wsim.compiler import compile_scenario
from wsim.contracts import (
    ControlScope,
    EnvironmentSpec,
    JammerSpec,
    ModelSpecRef,
    NodeRole,
    PluginBinding,
    ResourceNotFoundError,
    RunManifest,
    ScenarioSpec,
    SchemaValidationError,
    SiteBoundaryConfig,
    TrafficFlowSpec,
    TriggerPolicy,
    TwinSceneBundle,
    TwinVenue,
    VenueKind,
    VenueRoute,
    sha256_canonical,
)
from wsim.contracts.enums import TriggerKind
from wsim.contracts.twin import PlaybackFrame
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.capability import UL_GRANT_MAC
from wsim.runtime import TickBatchedControlBridge, run_simulation
from wsim.scene_builders import scenario_composer
from wsim.scene_builders.scenario_composer import (
    MAX_COMPOSED_FLOWS,
    MAX_COMPOSED_JAMMERS,
    MAX_COMPOSED_LINKS,
    MAX_COMPOSED_MCS,
    MAX_COMPOSED_NODES,
    MAX_DECLARATION_DEPTH,
    MAX_TOTAL_PRBS,
    SUPPORTED_LINK_ROLES,
    SUPPORTED_MAC_MODES,
    SUPPORTED_ROLES,
    bounding_venue,
    compose_scenario,
)
from wsim.store import SqliteArtifactStore
from wsim.store.twin_store import TwinStore
from wsim.twin.replay import DEFAULT_WINDOW_MS, AggregatedRun, aggregate_run, read_run_traces

POLICY = handover_a3_manifest()
POLICY_KEY = (POLICY.plugin_id, POLICY.version)

#: The MACs these scenes mount, by name.
GRANT_MAC = UL_GRANT_MAC
GRANT_SCHEDULERS = ("rr", "pf")
TDMA_MAC = "mac.tdma.v1"
TX_ONLY_MAC = "mac.tx_only.v1"
#: A slot of the granted uplink and the blocks it is divided into.
SLOT_S = 0.001
TOTAL_PRBS = 50
#: Blocks a packet of 64 bytes at MCS 0 takes of a slot: its airtime as a share of the slot.
PACKET_PRBS = 36
#: The radio every node of these scenes mounts unless a test says otherwise.
RADIO: dict[str, Any] = {"center_freq_hz": 2.4e9, "bandwidth_hz": 20e6, "tx_power_dbm": 20.0}

WALK: dict[str, Any] = {
    "route_id": "walk",
    "waypoints_m": ((40.0, 40.0, 0.0), (120.0, 40.0, 0.0), (120.0, 120.0, 0.0), (40.0, 120.0, 0.0)),
    "closed_loop": True,
    "default_speed_mps": 1.2,
}
ROAD: dict[str, Any] = {
    "route_id": "road",
    "waypoints_m": ((20.0, 200.0, 0.0), (380.0, 200.0, 0.0)),
    "default_speed_mps": 12.0,
}
#: Where the jammer of the campus emits: inside the run, and for less than all of it.
JAMMING = (1.0, 1.4)


# -- places, declarations, and how a scene is composed, run and read --


def park(**changes: Any) -> TwinVenue:
    """A park of 400 m by 300 m, ninety metres high, with a walking loop and a road."""
    fields: dict[str, Any] = dict(
        venue_id="park",
        version="1.0.0",
        name="Park",
        kind=VenueKind.CAMPUS_3D,
        seed=7,
        bounds_m=(0.0, 400.0, 0.0, 300.0, 0.0, 90.0),
        routes=(VenueRoute(**WALK), VenueRoute(**ROAD)),
    )
    return TwinVenue(**{**fields, **changes})


def live_site(*locked: str) -> TwinVenue:
    """The park, with a ``Live Site`` that locks the nodes named."""
    return park(site_boundary=SiteBoundaryConfig(has_live_site=True, locked_node_ids=locked))


def node(node_id: str, role: str, place: Sequence[float], **keys: Any) -> dict[str, Any]:
    """One node of a declaration: its id, its role, where it stands and its radio."""
    return {"node_id": node_id, "role": role, "position_m": list(place), **RADIO, **keys}


def open_air() -> dict[str, Any]:
    """The campus without its routes, for a scene composed without a venue."""
    return changed(
        campus(),
        "nodes",
        [
            {key: value for key, value in entry.items() if key != "route_id"}
            for entry in campus()["nodes"]
        ],
    )


def handover(**keys: Any) -> dict[str, Any]:
    """The handover policy bound as the scene assembler binds it: over every node, every 200 ms."""
    return {
        "plugin_id": POLICY.plugin_id,
        "scope": {"all_nodes": True},
        "trigger": {"kind": "periodic", "interval_ms": 200.0},
        **keys,
    }


def campus(scheduler: str = "rr") -> dict[str, Any]:
    """The scene of the happy path: two gateways, a pedestrian, a vehicle, a jammer and a passive
    monitor, on the uplink a station grants, with traffic and a jammer that emits for a window."""
    station = {
        "mac": "ul_grant",
        "center_freq_hz": 2.4e9,
        "bandwidth_hz": 20e6,
        "tx_power_dbm": 30.0,
    }
    granted = {"mac": "ul_grant", **RADIO}
    return {
        "scenario_id": "campus-jam",
        "duration_s": 2.0,
        "title": "A campus with a jammer",
        "environment": {"path_loss_exponent": 3.0},
        "nodes": [
            node("gw-1", "gateway", (100.0, 150.0, 15.0), ul_scheduler=scheduler, **station),
            node("gw-2", "gateway", (300.0, 150.0, 15.0), ul_scheduler=scheduler, **station),
            node("ped-1", "terminal", (40.0, 40.0, 1.5), route_id="walk", **granted),
            node("car-1", "terminal", (20.0, 200.0, 1.5), route_id="road", **granted),
            node("jam-1", "jammer", (200.0, 150.0, 5.0), **RADIO),
            node("mon-1", "passive_monitor", (200.0, 60.0, 2.0), **granted),
        ],
        "flows": [
            {
                "src_node_id": "ped-1",
                "dst_node_id": "gw-1",
                "rate_pps": 50,
                "packet_size_bytes": 64,
            },
            {
                "src_node_id": "car-1",
                "dst_node_id": "gw-1",
                "rate_pps": 50,
                "packet_size_bytes": 64,
            },
            {
                "src_node_id": "gw-2",
                "dst_node_id": "car-1",
                "rate_pps": 40,
                "packet_size_bytes": 64,
                "model": "poisson",
            },
        ],
        "jammers": [{"node_id": "jam-1", "start_s": JAMMING[0], "end_s": JAMMING[1]}],
    }


def simple() -> dict[str, Any]:
    """The least scene that runs: one gateway, one terminal standing still, and one flow."""
    return {
        "scenario_id": "least",
        "duration_s": 1.0,
        "nodes": [
            node("gw", "gateway", (0.0, 0.0, 10.0), tx_power_dbm=30.0),
            node("ue", "terminal", (50.0, 0.0, 1.5)),
        ],
        "flows": [
            {"src_node_id": "ue", "dst_node_id": "gw", "rate_pps": 20, "packet_size_bytes": 64}
        ],
    }


_TOKEN = re.compile(r"[^.\[\]]+|\[\d+\]")


def _holder(declaration: Mapping[str, Any], path: str) -> tuple[Any, Any]:
    """The mapping or list ``path`` ends in, and the key or index it ends with."""
    *way, last = _TOKEN.findall(path)
    holder: Any = declaration
    for step in way:
        holder = holder[int(step[1:-1])] if step.startswith("[") else holder[step]
    return holder, int(last[1:-1]) if last.startswith("[") else last


def changed(declaration: Mapping[str, Any], path: str, value: Any) -> dict[str, Any]:
    """A copy of ``declaration`` with what lies at ``path`` replaced, as ``nodes[1].rate_pps``."""
    written: dict[str, Any] = copy.deepcopy(dict(declaration))
    holder, key = _holder(written, path)
    holder[key] = value
    return written


def removed(declaration: Mapping[str, Any], path: str) -> dict[str, Any]:
    """A copy of ``declaration`` without what lies at ``path``."""
    written: dict[str, Any] = copy.deepcopy(dict(declaration))
    holder, key = _holder(written, path)
    del holder[key]
    return written


def given(declaration: Mapping[str, Any], path: str, key: str, value: Any) -> dict[str, Any]:
    """A copy of ``declaration`` whose mapping at ``path`` (the whole of it for no path) also
    holds ``key``."""
    written: dict[str, Any] = copy.deepcopy(dict(declaration))
    holder: Any = written
    for step in _TOKEN.findall(path):
        holder = holder[int(step[1:-1])] if step.startswith("[") else holder[step]
    holder[key] = value
    return written


def composed(
    declaration: Mapping[str, Any], venue: TwinVenue | None = None, **options: Any
) -> TwinSceneBundle:
    """Compose a copy of ``declaration``, so that a test never works on the caller's own mapping."""
    return compose_scenario(copy.deepcopy(declaration), venue=venue, **options)


def refused(
    declaration: object, venue: TwinVenue | None = None, **options: Any
) -> SchemaValidationError:
    """The refusal ``declaration`` earns, which answers 400 and names a reason."""
    with pytest.raises(SchemaValidationError) as caught:
        compose_scenario(cast("Mapping[str, Any]", declaration), venue=venue, **options)
    error = caught.value
    assert error.http_status == 400
    assert isinstance(error.details.get("reason"), str) and error.details["reason"]
    return error


def refused_bundle(bundle: TwinSceneBundle) -> SchemaValidationError:
    """The refusal ``bounding_venue`` gives for a scene composed in a venue of its own."""
    with pytest.raises(SchemaValidationError) as caught:
        bounding_venue(bundle)
    return caught.value


def stack_of(bundle: TwinSceneBundle, node_id: str) -> ModelSpecRef:
    """The MAC on the ``Radio Interface`` of the node ``node_id``."""
    return bundle.scenario.node_profiles[node_id].interfaces[0].protocol_stack


def mac_params(spec: ScenarioSpec, node_id: str) -> dict[str, Any]:
    """The MAC parameters on the ``Radio Interface`` of the node ``node_id`` of a scenario."""
    return dict(spec.node_profiles[node_id].interfaces[0].protocol_stack.params)


def types_of(bundle: TwinSceneBundle) -> Counter[str]:
    """How many nodes of a scene there are of each type."""
    return Counter(node.metadata["terminal_type"] for node in bundle.scenario.nodes.values())


def links_of(bundle: TwinSceneBundle) -> dict[str, tuple[str, str, str]]:
    """Each link of a scene by its id: where it starts, where it ends and its role."""
    return {
        link_id: (link.src_node_id, link.dst_node_id, link.link_role.value)
        for link_id, link in bundle.scenario.logical_links.items()
    }


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteArtifactStore]:
    """An authoritative store with nothing registered yet."""
    with SqliteArtifactStore(tmp_path / "store") as opened:
        yield opened


@pytest.fixture
def twin(store: SqliteArtifactStore) -> Iterator[TwinStore]:
    """The twin tables of the store, where a venue and a scene are kept."""
    with TwinStore(store) as opened:
        yield opened


@dataclass(frozen=True)
class Folded:
    """A scene run to its end by the runner, archived, and folded by the replay."""

    manifest: RunManifest
    run: AggregatedRun
    frames: tuple[PlaybackFrame, ...]


def folded(store: SqliteArtifactStore, bundle: TwinSceneBundle) -> Folded:
    """Run ``bundle`` as the gateway runs a scene and read it as the console does.

    Where the scene binds the handover policy — the one policy these scenes bind — the runner is
    given the bridge that has it decide at its instants.
    """
    decides = bool(bundle.scenario.plugin_bindings)
    plugins = {POLICY_KEY: POLICY} if decides else {}
    for policy_manifest in plugins.values():
        store.register_plugin(policy_manifest)
    plan = compile_scenario(
        bundle.scenario, reference_capability_manifest(), plugins=plugins, store=store
    )
    bridge = (
        TickBatchedControlBridge(plan, plugins, plugins={POLICY_KEY: HandoverA3Policy()})
        if decides
        else None
    )
    manifest = run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge)
    run = aggregate_run(read_run_traces(manifest, store), window_ms=DEFAULT_WINDOW_MS)
    return Folded(manifest, run, tuple(run.frame(index) for index in range(run.frame_count)))


def blocks_of(result: Folded) -> dict[str, list[float]]:
    """The share of its blocks each station was granted, window by window."""
    used: dict[str, list[float]] = {}
    for frame in result.frames:
        for sample in frame.stations:
            used.setdefault(sample.node_id, []).append(sample.prb_utilization)
    return used


# -- 1. The happy path, on the uplink a station grants --


@pytest.mark.parametrize("scheduler", GRANT_SCHEDULERS)
def test_a_composed_scene_compiles_runs_and_is_read_by_the_replay(
    store: SqliteArtifactStore, scheduler: str
) -> None:
    """Two gateways, a pedestrian, a vehicle, a jammer and a monitor compose into one bundle. It
    compiles through the compiler's public seam; run on the reference engine, real packets go out
    and arrive; and the replay reads a share of its blocks for each station that is more than
    none and less than all."""
    bundle = composed(campus(scheduler), park())

    assert isinstance(bundle, TwinSceneBundle)
    assert (bundle.bundle_id, bundle.name) == ("campus-jam", "A campus with a jammer")
    assert (bundle.scenario.scenario_id, bundle.scenario.duration_s) == ("campus-jam", 2.0)
    assert bundle.venue.sha256 == sha256_canonical(park())
    for gateway in ("gw-1", "gw-2"):
        stack = stack_of(bundle, gateway)
        assert stack.type == GRANT_MAC
        assert (stack.params["scheduler"], stack.params["total_prbs"]) == (scheduler, TOTAL_PRBS)
        assert stack.params["slot_duration_s"] == SLOT_S
    assert stack_of(bundle, "ped-1").params == {}
    assert stack_of(bundle, "car-1").params == {}
    assert stack_of(bundle, "jam-1").type == TX_ONLY_MAC
    interface = bundle.scenario.node_profiles["ped-1"].interfaces[0]
    assert (interface.interface_id, interface.antenna.type) == ("rf0", "ant.isotropic.v1")

    plan = compile_scenario(bundle.scenario, reference_capability_manifest())

    assert plan.expanded_scenario == bundle.scenario
    result = folded(store, bundle)
    assert result.manifest.termination_reason == "completed"
    assert len(result.frames) == 20
    assert result.run.records
    assert sum(frame.network.total_hop_successes for frame in result.frames) > 0
    delivered = {record.lineage.flow_id for record in result.run.records if record.delivered_e2e}
    assert delivered == {"flow-0", "flow-1", "flow-2"}
    used = blocks_of(result)
    assert list(used) == ["gw-1", "gw-2"]
    for shares in used.values():
        assert all(0.0 <= share <= 1.0 for share in shares)
        assert any(0.0 < share < 1.0 for share in shares)


def test_the_jammer_emits_inside_its_window_and_nowhere_else(store: SqliteArtifactStore) -> None:
    """The replay marks the jammer on where its window opens, and only the windows inside that
    window hold a packet that the jamming kept from being received."""
    result = folded(store, composed(campus(), park()))
    on = [
        (event.kind, event.sim_time_s)
        for event in result.run.events
        if event.kind == "interference"
    ]

    assert on == [("interference", JAMMING[0])]
    jammed = [frame for frame in result.frames if JAMMING[0] <= frame.start_s < JAMMING[1]]
    assert len(jammed) == 4
    assert all("JAMMING_DOMINANT" in frame.network.failure_reason_counts for frame in jammed)
    clear = [frame for frame in result.frames if frame not in jammed]
    assert all("JAMMING_DOMINANT" not in frame.network.failure_reason_counts for frame in clear)


def test_the_replay_sees_every_node_as_the_declaration_made_it(store: SqliteArtifactStore) -> None:
    """The cast of the run is the scene's: its two stations, then its terminals, each of the type
    the composer gave it."""
    result = folded(store, composed(campus(), park()))

    assert [(item.node_id, item.terminal_type) for item in result.run.nodes] == [
        ("gw-1", "base_station"),
        ("gw-2", "base_station"),
        ("car-1", "vehicle"),
        ("ped-1", "pedestrian"),
    ]


# -- 2. The links --


def test_without_declared_links_the_scene_joins_terminal_to_gateway_and_gateway_to_gateway() -> (
    None
):
    """Every terminal is joined to every gateway by two access links, one each way, and every two
    gateways by two relay links, one each way. No ``RELAY`` node stands between the gateways, and
    a jammer and a passive monitor stand at the end of no link."""
    bundle = composed(removed(campus(), "jammers"), park())

    assert links_of(bundle) == {
        "up-0-0": ("ped-1", "gw-1", "access"),
        "up-0-1": ("ped-1", "gw-2", "access"),
        "up-1-0": ("car-1", "gw-1", "access"),
        "up-1-1": ("car-1", "gw-2", "access"),
        "down-0-0": ("gw-1", "ped-1", "access"),
        "down-1-0": ("gw-2", "ped-1", "access"),
        "down-0-1": ("gw-1", "car-1", "access"),
        "down-1-1": ("gw-2", "car-1", "access"),
        "peer-0-1": ("gw-1", "gw-2", "relay"),
        "peer-1-0": ("gw-2", "gw-1", "relay"),
    }
    assert all(
        profile.role is not NodeRole.RELAY for profile in bundle.scenario.node_profiles.values()
    )
    assert all(
        link.src_interface_id == "rf0" and link.dst_interface_id == "rf0"
        for link in bundle.scenario.logical_links.values()
    )


def test_a_scene_left_to_join_terminals_with_no_gateway_to_join_them_to_is_refused() -> None:
    """Left out, the links join every terminal to every gateway. Where the scene holds a terminal
    and no gateway, nothing would be joined to it and its packets would have no route at all: the
    links are asked for instead."""
    lone = removed(removed(simple(), "nodes[0]"), "flows")
    error = refused(lone)

    assert error.details["reason"] == "invalid_link"
    assert error.details["node_ids"] == ["ue"]
    # Declared, the same scene stands.
    assert composed(given(lone, "", "links", [])).scenario.nodes
    # A scene of nodes that are joined to nothing needs no gateway.
    quiet = {
        "scenario_id": "quiet",
        "duration_s": 1.0,
        "nodes": [
            node("mon", "passive_monitor", (0.0, 0.0, 2.0)),
            node("jam", "jammer", (20.0, 0.0, 5.0)),
        ],
        "jammers": [{"node_id": "jam"}],
    }

    assert composed(quiet).scenario.logical_links == {}


def test_declared_links_alone_are_made_with_their_own_ids_and_roles() -> None:
    declared = given(
        campus(),
        "",
        "links",
        [
            {"src_node_id": "ped-1", "dst_node_id": "gw-1"},
            {
                "link_id": "back",
                "src_node_id": "gw-1",
                "dst_node_id": "gw-2",
                "link_role": "backbone",
            },
            {"src_node_id": "car-1", "dst_node_id": "gw-1", "link_role": "backup"},
        ],
    )

    assert links_of(composed(declared, park())) == {
        "link-0": ("ped-1", "gw-1", "access"),
        "back": ("gw-1", "gw-2", "backbone"),
        "link-2": ("car-1", "gw-1", "backup"),
    }
    # A null section is one left out, and an empty list is a scene with no link at all.
    assert len(composed(given(campus(), "", "links", None), park()).scenario.logical_links) == 10
    assert composed(given(campus(), "", "links", []), park()).scenario.logical_links == {}


def test_more_links_than_a_scene_holds_are_refused_whether_declared_or_made() -> None:
    """One hundred gateways and one hundred terminals ask for more links than any scene holds when
    the scene is left to join them, and as many declared links are refused by their count."""
    fleet = simple()
    fleet["nodes"] = [
        *(node(f"gw-{step}", "gateway", (float(step), 0.0, 10.0)) for step in range(100)),
        *(node(f"ue-{step}", "terminal", (float(step), 50.0, 1.5)) for step in range(100)),
    ]
    made = refused(fleet)
    declared = refused(
        given(
            fleet,
            "",
            "links",
            [
                {"src_node_id": "ue-0", "dst_node_id": f"gw-{step}"}
                for step in range(MAX_COMPOSED_LINKS + 1)
            ],
        )
    )

    assert made.details["reason"] == "too_many_links"
    assert made.details["limit"] == MAX_COMPOSED_LINKS
    assert declared.details["reason"] == "too_many_links"


# -- 3. The venue: routes, types and bounds --


def test_a_node_on_a_route_walks_it_from_where_it_stands() -> None:
    """The corners of the route are written as offsets from the node's own place, which is where
    it sets out; a corner it stands on already is left out. It walks at the route's speed unless
    it gives one, and keeps the height it was given."""
    bundle = composed(campus(), park())

    assert bundle.scenario.node_profiles["ped-1"].mobility.type == "mob.waypoints.v1"
    assert bundle.scenario.node_profiles["ped-1"].mobility.params == {
        "waypoints_m": [[0.0, 0.0, 0.0], [80.0, 0.0, 0.0], [80.0, 80.0, 0.0], [0.0, 80.0, 0.0]],
        "speed_mps": 1.2,
        "closed_loop": True,
    }
    assert bundle.scenario.nodes["ped-1"].position_m == (40.0, 40.0, 1.5)
    assert bundle.scenario.nodes["ped-1"].metadata == {
        "terminal_type": "pedestrian",
        "route_id": "walk",
        "speed_mps": "1.2",
    }
    assert bundle.scenario.node_profiles["car-1"].mobility.params == {
        "waypoints_m": [[0.0, 0.0, 0.0], [360.0, 0.0, 0.0]],
        "speed_mps": 12.0,
        "closed_loop": False,
    }
    off_route = composed(
        changed(
            campus(),
            "nodes[2]",
            node(
                "ped-1",
                "terminal",
                (50.0, 60.0, 1.7),
                route_id="walk",
                speed_mps=3.0,
                mac="ul_grant",
            ),
        ),
        park(),
    )

    assert off_route.scenario.node_profiles["ped-1"].mobility.params == {
        "waypoints_m": [
            [0.0, 0.0, 0.0],
            [-10.0, -20.0, 0.0],
            [70.0, -20.0, 0.0],
            [70.0, 60.0, 0.0],
            [-10.0, 60.0, 0.0],
        ],
        "speed_mps": 3.0,
        "closed_loop": True,
    }
    assert off_route.scenario.nodes["ped-1"].metadata["terminal_type"] == "pedestrian"


@pytest.mark.parametrize(("speed", "kind"), [(3.0, "pedestrian"), (3.01, "vehicle")])
def test_a_terminal_on_a_route_is_a_vehicle_only_above_three_metres_a_second(
    speed: float, kind: str
) -> None:
    """At 3 m/s a terminal on a route is a pedestrian and at 3.01 m/s a vehicle, whether the
    speed is the node's own or the route's."""
    by_node = composed(changed(campus(), "nodes[2].speed_mps", speed), park())
    by_route = composed(
        campus(),
        park(routes=(VenueRoute(**WALK), VenueRoute(**{**ROAD, "default_speed_mps": speed}))),
    )

    assert by_node.scenario.nodes["ped-1"].metadata["terminal_type"] == kind
    assert by_route.scenario.nodes["car-1"].metadata["terminal_type"] == kind


def test_every_node_says_what_it_is_unless_the_caller_says_otherwise() -> None:
    """A gateway is a base station, a terminal that stands still is fixed, and a jammer and a
    passive monitor say what they are. A terminal type the caller gives is written in place of
    these, and other labels are kept beside it."""
    assert types_of(composed(campus(), park())) == Counter(
        {"base_station": 2, "pedestrian": 1, "vehicle": 1, "jammer": 1, "passive_monitor": 1}
    )
    assert types_of(composed(simple())) == Counter({"base_station": 1, "fixed": 1})
    named = composed(changed(simple(), "nodes[1].terminal_type", "camera"))
    labelled = composed(given(simple(), "nodes[1]", "metadata", {"owner": "lab", "floor": "2"}))

    assert named.scenario.nodes["ue"].metadata == {"terminal_type": "camera"}
    assert labelled.scenario.nodes["ue"].metadata == {
        "terminal_type": "fixed",
        "owner": "lab",
        "floor": "2",
    }


def test_in_a_venue_every_node_stands_inside_its_bounds() -> None:
    """A node on the edge of the bounds stands there, one beyond it on any axis is refused by name,
    and without a venue a node stands anywhere."""
    edge = composed(changed(simple(), "nodes[1].position_m", [400.0, 300.0, 90.0]), park())
    anywhere = composed(changed(simple(), "nodes[1].position_m", [-5000.0, 8000.0, 3.0]))

    assert edge.scenario.nodes["ue"].position_m == (400.0, 300.0, 90.0)
    assert anywhere.scenario.nodes["ue"].position_m == (-5000.0, 8000.0, 3.0)
    for place in ([400.5, 10.0, 1.5], [10.0, -0.5, 1.5], [10.0, 10.0, 90.5]):
        error = refused(changed(simple(), "nodes[1].position_m", place), park())

        assert error.details["reason"] == "node_out_of_bounds"
        assert error.details["node_id"] == "ue"
        assert error.details["bounds_m"] == [0.0, 400.0, 0.0, 300.0, 0.0, 90.0]


def test_a_route_is_cut_where_it_leaves_the_venue_and_the_node_keeps_its_height() -> None:
    """A route that runs beyond the venue is followed only inside it, and a node on it stays at
    the height it was given although the route lies thirty metres up."""
    beyond = park(
        routes=(
            VenueRoute(route_id="out", waypoints_m=((-100.0, 100.0, 30.0), (600.0, 100.0, 30.0))),
        )
    )
    walker = composed(
        changed(simple(), "nodes[1]", node("ue", "terminal", (10.0, 100.0, 1.5), route_id="out")),
        beyond,
    )

    assert walker.scenario.node_profiles["ue"].mobility.params == {
        "waypoints_m": [[0.0, 0.0, 0.0], [-10.0, 0.0, 0.0], [390.0, 0.0, 0.0]],
        "speed_mps": 1.0,
        "closed_loop": False,
    }


def test_without_a_venue_the_scene_stands_in_one_made_round_its_nodes() -> None:
    """The venue is a box round every node with a margin of a tenth of the longest side on every
    side; it is the venue the bundle names, under the same digest, and the same declaration
    always makes the same one."""
    bundle = composed(open_air())
    venue = bounding_venue(bundle)

    assert venue.venue_id.startswith("composed-")
    assert (venue.venue_id, venue.version) == (bundle.venue.venue_id, bundle.venue.version)
    assert sha256_canonical(venue) == bundle.venue.sha256
    assert venue.name == "A campus with a jammer"
    assert venue.seed == bundle.scenario.base_seed == 1
    assert venue.kind is VenueKind.CAMPUS_3D
    # x runs 20 to 300 m, y 40 to 200 m and z 1.5 to 15 m: the longest side is 280 m.
    assert venue.bounds_m == (-8.0, 328.0, 12.0, 228.0, -26.5, 43.0)
    assert bounding_venue(composed(open_air())) == venue
    close = composed(
        {
            "scenario_id": "close",
            "duration_s": 1.0,
            "nodes": [
                node("a", "gateway", (0.0, 0.0, 0.0)),
                node("b", "terminal", (2.0, 0.0, 0.0)),
            ],
        }
    )

    assert bounding_venue(close).bounds_m == (-1.0, 3.0, -1.0, 1.0, -1.0, 1.0)


def test_a_scene_composed_without_a_venue_is_ready_to_save_once_its_venue_is(
    twin: TwinStore,
) -> None:
    """A store holds a scene only beside the venue it names: saved before the scene, the venue
    made round its nodes lets the scene in."""
    bundle = composed(simple())

    with pytest.raises(ResourceNotFoundError):
        twin.save_scene_bundle(bundle)
    twin.save_venue(bounding_venue(bundle))

    assert twin.save_scene_bundle(bundle) == sha256_canonical(bundle)


def test_a_scene_composed_in_a_venue_of_its_own_has_no_venue_made_round_it() -> None:
    bundle = composed(simple(), park())
    error = refused_bundle(bundle)

    assert error.details["reason"] == "invalid_venue"


# -- 4. The same declaration makes the same scene --


def test_the_same_declaration_makes_the_same_scene_and_changes_nothing_of_its_own() -> None:
    """Composed twice, a declaration makes two scenes of one digest. The declaration and the venue
    are as they were, and what the caller does with its declaration afterwards changes nothing of
    the scene it made."""
    declaration = campus()
    venue = park()
    before = (copy.deepcopy(declaration), sha256_canonical(venue))
    first = composed(declaration, venue)
    second = composed(declaration, venue)

    assert first == second
    assert sha256_canonical(first) == sha256_canonical(second)
    assert (declaration, sha256_canonical(venue)) == before
    slots = [1, 2]
    with_slots = composed(changed(simple(), "nodes[1].mac", {"mode": "tdma", "tx_slots": slots}))
    made = sha256_canonical(first)
    declaration["nodes"][0]["position_m"][0] = 99.0
    declaration["nodes"][2]["metadata"] = {"owner": "nobody"}
    declaration["flows"][0]["rate_pps"] = 1.0

    assert sha256_canonical(first) == made
    slots.append(3)

    # The slots the caller gave, and went on to change, are not the scene's.
    assert with_slots.scenario.node_profiles["ue"].interfaces[0].protocol_stack.params == {
        "frame_duration_s": 0.01,
        "slots_per_frame": 10,
        "tx_slots": [1, 2],
    }
    with pytest.raises(ModelError):
        first.name = "another scene"
    with pytest.raises(ModelError):
        first.scenario.duration_s = 9.0


def test_the_scene_follows_its_seed_and_not_the_order_of_its_keys() -> None:
    """Another seed makes another scene. The same nodes written with their keys in another order
    make the same scene: a digest is taken over what a declaration says and not over how it is
    written."""
    reordered = given(
        simple(), "", "nodes", [dict(reversed(list(entry.items()))) for entry in simple()["nodes"]]
    )

    assert sha256_canonical(composed(reordered)) == sha256_canonical(composed(simple()))
    assert composed(simple(), base_seed=7).scenario.base_seed == 7
    assert composed(simple()).scenario.base_seed == 1
    assert sha256_canonical(composed(simple(), base_seed=7)) != sha256_canonical(composed(simple()))


def test_composing_reads_no_file_consults_no_clock_and_draws_no_random_number(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With every way of opening a file, of asking the time and of drawing a random number made
    to fail, a declaration composes to the scene it composed before, plugins included."""
    declaration = given(campus(), "", "plugins", [handover()])
    before = sha256_canonical(composed(declaration, park()))

    def forbidden(*args: Any, **options: Any) -> Any:
        raise AssertionError("the composer reached outside itself")

    monkeypatch.setattr(builtins, "open", forbidden)
    monkeypatch.setattr(io, "open", forbidden)
    monkeypatch.setattr(os, "open", forbidden)
    monkeypatch.setattr(time, "time", forbidden)
    monkeypatch.setattr(time, "monotonic", forbidden)
    monkeypatch.setattr(random, "random", forbidden)
    monkeypatch.setattr(np.random, "default_rng", forbidden)

    assert sha256_canonical(composed(declaration, park())) == before


# -- 5. A Live Site --


def test_every_node_a_live_site_locks_is_a_node_of_the_scene(
    twin: TwinStore,
) -> None:
    """A scene that holds the node the ``Live Site`` locks is composed with that node as it was
    declared, and the store keeps it. One that holds no such node is refused before anything is
    built, by the composer and not by the store."""
    venue = live_site("rru-live-1")
    kept = composed(locked_scene("rru-live-1"), venue)
    error = refused(simple(), venue)

    assert kept.scenario.nodes["rru-live-1"].position_m == (0.0, 0.0, 10.0)
    assert error.details["reason"] == "locked_node_missing"
    assert error.details["missing_node_ids"] == ["rru-live-1"]
    twin.save_venue(venue)

    assert twin.save_scene_bundle(kept) == sha256_canonical(kept)


def locked_scene(station: str) -> dict[str, Any]:
    """The least scene whose gateway is the node ``station``."""
    return twice(simple(), "nodes[0].node_id", station, "flows[0].dst_node_id", station)


def test_two_locked_nodes_are_each_named_by_the_refusal() -> None:
    error = refused(locked_scene("rru-live-1"), live_site("rru-live-1", "rru-live-2"))

    assert error.details["reason"] == "locked_node_missing"
    assert error.details["missing_node_ids"] == ["rru-live-2"]


def test_a_live_site_that_locks_a_node_by_a_blank_id_is_refused() -> None:
    error = refused(simple(), live_site(" "))

    assert error.details["reason"] == "locked_node_id_blank"


# -- 6. Refusals: one defect, one reason --


def granted() -> dict[str, Any]:
    """The least scene on the uplink a station grants."""
    declaration = simple()
    for entry in declaration["nodes"]:
        entry["mac"] = "ul_grant"
    return declaration


def with_jammer() -> dict[str, Any]:
    """The least scene with a jammer beside it, emitting throughout the run."""
    declaration = simple()
    declaration["nodes"].append(node("jam", "jammer", (25.0, 25.0, 5.0)))
    declaration["jammers"] = [{"node_id": "jam"}]
    return declaration


def monitored() -> dict[str, Any]:
    """The least scene with a passive monitor beside it."""
    declaration = simple()
    declaration["nodes"].append(node("mon", "passive_monitor", (10.0, 10.0, 2.0)))
    return declaration


def linked() -> dict[str, Any]:
    """The least scene with its two links declared."""
    return given(
        simple(),
        "",
        "links",
        [
            {"src_node_id": "ue", "dst_node_id": "gw"},
            {"src_node_id": "gw", "dst_node_id": "ue"},
        ],
    )


def bound(**keys: Any) -> dict[str, Any]:
    """The least scene with the handover policy bound over every node."""
    return given(simple(), "", "plugins", [handover(**keys)])


def twice(
    declaration: Mapping[str, Any], first: str, value: Any, second: str, other: Any
) -> dict[str, Any]:
    """A copy of ``declaration`` with two of its values replaced."""
    return changed(changed(declaration, first, value), second, other)


DEFECTS: list[tuple[str, Mapping[str, Any], str]] = []
_name: str
_path: str
_value: Any
_reason: str
_declaration: Mapping[str, Any]


def defect(name: str, declaration: Mapping[str, Any], reason: str) -> None:
    """One declaration with one defect, and the reason it is refused for."""
    DEFECTS.append((name, declaration, reason))


for _name, _path, _value, _reason in (
    ("top key", "colour", "red", "unknown_key"),
    ("blank id", "scenario_id", "", "invalid_text"),
    ("spaces id", "scenario_id", "  ", "invalid_text"),
    ("numeric id", "scenario_id", 7, "invalid_text"),
    ("zero duration", "duration_s", 0, "invalid_number"),
    ("negative duration", "duration_s", -1.0, "invalid_number"),
    ("hour and more", "duration_s", 3601.0, "invalid_number"),
    ("bool duration", "duration_s", True, "invalid_number"),
    ("text duration", "duration_s", "10", "invalid_number"),
    ("nan duration", "duration_s", float("nan"), "not_finite_number"),
    ("infinite duration", "duration_s", float("inf"), "not_finite_number"),
    ("huger than a float", "duration_s", 10**5000, "invalid_number"),
    ("flat exponent", "environment", {"path_loss_exponent": 0.9}, "invalid_number"),
    ("steep exponent", "environment", {"path_loss_exponent": 7.0}, "invalid_number"),
    ("bool noise figure", "environment", {"noise_figure_db": True}, "invalid_number"),
    ("no distance", "environment", {"reference_distance_m": 0}, "invalid_number"),
    ("environment key", "environment", {"colour": 1}, "unknown_key"),
    ("environment text", "environment", "quiet", "invalid_spec"),
    ("nan ambient", "environment", {"ambient_psd_dbm_hz": float("nan")}, "not_finite_number"),
    ("nodes mapping", "nodes", {}, "invalid_spec"),
    ("nodes text", "nodes", "none", "invalid_spec"),
    ("links mapping", "links", {}, "invalid_spec"),
    ("flows text", "flows", "none", "invalid_spec"),
    ("jammers number", "jammers", 5, "invalid_spec"),
    ("plugins text", "plugins", "policy", "invalid_spec"),
    ("no node", "nodes", [], "missing_field"),
    ("blank title", "title", "", "invalid_text"),
    ("blank version", "version", " ", "invalid_text"),
):
    defect(_name, changed(simple(), _path, _value), _reason)

for _name, _path, _value, _reason in (
    ("node key", "nodes[1].colour", 1, "unknown_key"),
    ("same node twice", "nodes[1].node_id", "gw", "duplicate_id"),
    ("blank node id", "nodes[1].node_id", " ", "invalid_text"),
    ("relay", "nodes[1].role", "relay", "unsupported_role"),
    ("satellite", "nodes[1].role", "satellite", "unsupported_role"),
    ("type for role", "nodes[1].role", "base_station", "unknown_role"),
    ("other case", "nodes[1].role", "Terminal", "unknown_role"),
    ("numeric role", "nodes[1].role", 5, "unknown_role"),
    ("short place", "nodes[1].position_m", [1.0, 2.0], "invalid_number"),
    ("long place", "nodes[1].position_m", [1.0, 2.0, 3.0, 4.0], "invalid_number"),
    ("text axis", "nodes[1].position_m", [1.0, "2.0", 3.0], "invalid_number"),
    ("bool axis", "nodes[1].position_m", [1.0, True, 3.0], "invalid_number"),
    ("text place", "nodes[1].position_m", "(0, 0, 0)", "invalid_number"),
    ("nan axis", "nodes[1].position_m", [1.0, float("nan"), 3.0], "not_finite_number"),
    ("huger axis", "nodes[1].position_m", [10**5000, 0.0, 0.0], "invalid_number"),
    ("far axis", "nodes[1].position_m", [2.0e9, 0.0, 0.0], "invalid_number"),
    ("no carrier", "nodes[1].center_freq_hz", 0, "invalid_number"),
    ("negative carrier", "nodes[1].center_freq_hz", -2.4e9, "invalid_number"),
    ("bool carrier", "nodes[1].center_freq_hz", True, "invalid_number"),
    ("no bandwidth", "nodes[1].bandwidth_hz", 0, "invalid_number"),
    ("text bandwidth", "nodes[1].bandwidth_hz", "20e6", "invalid_number"),
    ("band under zero", "nodes[1].bandwidth_hz", 4.8e9, "invalid_number"),
    ("bool power", "nodes[1].tx_power_dbm", True, "invalid_number"),
    ("infinite power", "nodes[1].tx_power_dbm", float("-inf"), "not_finite_number"),
    ("power beyond a ratio", "nodes[1].tx_power_dbm", 1.0e308, "invalid_number"),
    ("gain to transmit", "nodes[1].tx_gain_db", 18.0, "unsupported_field"),
    ("gain to receive", "nodes[1].rx_gain_db", 18.0, "unsupported_field"),
    ("speed without route", "nodes[1].speed_mps", 5.0, "speed_without_route"),
    ("route without venue", "nodes[1].route_id", "road", "dangling_route_id"),
    ("blank type", "nodes[1].terminal_type", "", "invalid_text"),
    ("numeric type", "nodes[1].terminal_type", 5, "invalid_text"),
    ("type in metadata", "nodes[1].metadata", {"terminal_type": "x"}, "reserved_metadata_key"),
    ("route in metadata", "nodes[1].metadata", {"route_id": "road"}, "reserved_metadata_key"),
    ("speed in metadata", "nodes[1].metadata", {"speed_mps": "1"}, "reserved_metadata_key"),
    ("numeric label", "nodes[1].metadata", {"owner": 5}, "invalid_text"),
    ("blank label name", "nodes[1].metadata", {"": "x"}, "invalid_text"),
    ("labels as text", "nodes[1].metadata", "owner", "invalid_spec"),
    ("numeric label name", "nodes[1].metadata", {1: "x"}, "invalid_spec"),
    ("surrogate in label", "nodes[1].metadata", {"owner": "x\ud800"}, "not_utf8"),
    ("numeric mac", "nodes[1].mac", 5, "unknown_mac_mode"),
    ("empty mac", "nodes[1].mac", {}, "unknown_mac_mode"),
    ("other mac", "nodes[1].mac", {"mode": "lte"}, "unknown_mac_mode"),
    ("unknown mac param", "nodes[1].mac", {"mode": "tdma", "bogus": 1}, "invalid_mac_param"),
    ("half a frame", "nodes[1].mac", {"mode": "tdma", "slots_per_frame": 20}, "invalid_mac_param"),
    ("no slot", "nodes[1].mac", {"mode": "tdma", "slots_per_frame": 0}, "invalid_mac_param"),
    (
        "no window",
        "nodes[1].mac",
        {"mode": "csma", "contention_window_slots": 0},
        "invalid_mac_param",
    ),
    ("bool slot", "nodes[1].mac", {"mode": "csma", "slot_s": True}, "invalid_mac_param"),
    (
        "nan in mac",
        "nodes[0].mac",
        {"mode": "tdma", "max_tx_attempts": float("nan")},
        "not_finite_number",
    ),
    ("order for tdma", "nodes[1].ul_scheduler", "pf", "invalid_mac_param"),
    ("blocks for tdma", "nodes[1].total_prbs", 50, "invalid_mac_param"),
    ("offset for tdma", "nodes[1].slot_offset_s", 0.0, "invalid_mac_param"),
    ("surrogate id", "scenario_id", "bad\ud800", "not_utf8"),
):
    defect(_name, changed(simple(), _path, _value), _reason)

for _name, _path, _value, _reason in (
    ("no blocks", "nodes[0].total_prbs", 0, "invalid_number"),
    ("too many blocks", "nodes[0].total_prbs", MAX_TOTAL_PRBS + 1, "invalid_number"),
    ("bool blocks", "nodes[0].total_prbs", True, "invalid_number"),
    ("fractional blocks", "nodes[0].total_prbs", 2.5, "invalid_number"),
    ("order unknown", "nodes[0].ul_scheduler", "priority", "invalid_choice"),
    ("bool order", "nodes[0].ul_scheduler", True, "invalid_choice"),
    ("offset of a slot", "nodes[0].slot_offset_s", SLOT_S, "invalid_mac_param"),
    ("negative offset", "nodes[0].slot_offset_s", -0.0001, "invalid_number"),
    ("blocks for terminal", "nodes[1].total_prbs", 50, "invalid_mac_param"),
    ("order for terminal", "nodes[1].ul_scheduler", "pf", "invalid_mac_param"),
    ("offset for terminal", "nodes[1].slot_offset_s", 0.0, "invalid_mac_param"),
    (
        "slot for terminal",
        "nodes[1].mac",
        {"mode": "ul_grant", "slot_duration_s": SLOT_S},
        "invalid_mac_param",
    ),
):
    defect(_name, changed(granted(), _path, _value), _reason)
defect(
    "blocks twice",
    twice(
        granted(), "nodes[0].mac", {"mode": "ul_grant", "total_prbs": 50}, "nodes[0].total_prbs", 20
    ),
    "invalid_mac_param",
)

for _name, _path, _value, _reason in (
    ("mac for jammer", "nodes[2].mac", "tdma", "invalid_mac_for_role"),
    ("blocks for jammer", "nodes[2].total_prbs", 10, "invalid_mac_for_role"),
    ("order for jammer", "nodes[2].ul_scheduler", "pf", "invalid_mac_for_role"),
    ("offset for jammer", "nodes[2].slot_offset_s", 0.0, "invalid_mac_for_role"),
):
    defect(_name, changed(with_jammer(), _path, _value), _reason)

for _name, _path, _value, _reason in (
    ("flow to nothing", "flows[0].dst_node_id", "nobody", "dangling_node_id"),
    ("no rate", "flows[0].rate_pps", 0, "invalid_number"),
    ("bool rate", "flows[0].rate_pps", True, "invalid_number"),
    ("text rate", "flows[0].rate_pps", "20", "invalid_number"),
    ("infinite rate", "flows[0].rate_pps", float("inf"), "not_finite_number"),
    ("rate beyond a packet a nanosecond", "flows[0].rate_pps", 1.0e10, "invalid_number"),
    ("no packet", "flows[0].packet_size_bytes", 0, "invalid_number"),
    ("fractional packet", "flows[0].packet_size_bytes", 64.0, "invalid_number"),
    ("huger packet", "flows[0].packet_size_bytes", 10**5000, "invalid_number"),
    ("other model", "flows[0].model", "udp", "invalid_choice"),
    ("negative start", "flows[0].start_s", -1.0, "invalid_number"),
    ("no end of the flow", "flows[0].end_s", 0.0, "invalid_number"),
    ("end after the scene", "flows[0].end_s", 2.0, "invalid_window"),
    ("negative mcs", "flows[0].mcs", -1, "invalid_number"),
    ("fractional mcs", "flows[0].mcs", 2.5, "invalid_number"),
    ("flow as text", "flows[0]", "ue to gw", "invalid_spec"),
):
    defect(_name, changed(simple(), _path, _value), _reason)
for _name, _path, _value, _reason in (
    ("link from nothing", "links[0].src_node_id", "nobody", "dangling_node_id"),
    ("link to itself", "links[0].dst_node_id", "ue", "invalid_link"),
    ("satellite link", "links[0].link_role", "service", "invalid_choice"),
    ("other link role", "links[0].link_role", "sideways", "invalid_choice"),
    ("numeric link role", "links[0].link_role", 3, "invalid_choice"),
    ("other interface", "links[0].src_interface_id", "rf1", "unknown_interface_id"),
    ("link as text", "links[0]", "ue to gw", "invalid_spec"),
):
    defect(_name, changed(linked(), _path, _value), _reason)
defect(
    "flow inside out",
    twice(simple(), "flows[0].start_s", 0.6, "flows[0].end_s", 0.5),
    "invalid_window",
)
defect(
    "same link twice",
    changed(linked(), "links", [{"src_node_id": "ue", "dst_node_id": "gw"}] * 2),
    "invalid_link",
)
defect(
    "same link id twice",
    twice(linked(), "links[0].link_id", "same", "links[1].link_id", "same"),
    "duplicate_id",
)
defect(
    "same flow id twice",
    changed(
        simple(),
        "flows",
        [
            {
                "flow_id": "same",
                "src_node_id": "ue",
                "dst_node_id": "gw",
                "rate_pps": 1,
                "packet_size_bytes": 64,
            }
        ]
        * 2,
    ),
    "duplicate_id",
)

for _name, _declaration, _reason in (
    ("no role", removed(simple(), "nodes[1].role"), "missing_field"),
    ("no place", removed(simple(), "nodes[1].position_m"), "missing_field"),
    ("no power", removed(simple(), "nodes[1].tx_power_dbm"), "missing_field"),
    ("no packet size", removed(simple(), "flows[0].packet_size_bytes"), "missing_field"),
    ("no scenario id", removed(simple(), "scenario_id"), "missing_field"),
    ("no duration", removed(simple(), "duration_s"), "missing_field"),
    ("null scenario id", changed(simple(), "scenario_id", None), "missing_field"),
):
    defect(_name, _declaration, _reason)

ONE_FLOW = {"src_node_id": "ue", "dst_node_id": "gw", "rate_pps": 1, "packet_size_bytes": 64}

for _name, _path, _value, _reason in (
    ("jammer is a terminal", "jammers[0].node_id", "ue", "invalid_jammer"),
    ("jammer from nothing", "jammers[0].node_id", "nobody", "dangling_node_id"),
    ("other waveform", "jammers[0].waveform", "sweep", "invalid_choice"),
    ("pulsed without period", "jammers[0].waveform", "pulsed", "missing_field"),
    ("duty for a barrage", "jammers[0].duty_cycle", 0.5, "invalid_jammer"),
    ("no end of the window", "jammers[0].end_s", 0.0, "invalid_number"),
    ("window past the scene", "jammers[0].end_s", 5.0, "invalid_window"),
    ("negative jammer start", "jammers[0].start_s", -1.0, "invalid_number"),
    ("other jammer interface", "jammers[0].interface_id", "rf1", "unknown_interface_id"),
    ("jammer as text", "jammers[0]", "jam", "invalid_spec"),
    ("jammer entry of nothing", "jammers", [None], "invalid_spec"),
):
    defect(_name, changed(with_jammer(), _path, _value), _reason)
for _name, _changes, _reason in (
    (
        "pulsed without duty",
        (("jammers[0].waveform", "pulsed"), ("jammers[0].pulse_period_s", 0.01)),
        "missing_field",
    ),
    (
        "duty of one",
        (
            ("jammers[0].waveform", "pulsed"),
            ("jammers[0].pulse_period_s", 0.01),
            ("jammers[0].duty_cycle", 1.0),
        ),
        "invalid_number",
    ),
    (
        "bool duty",
        (
            ("jammers[0].waveform", "pulsed"),
            ("jammers[0].pulse_period_s", 0.01),
            ("jammers[0].duty_cycle", True),
        ),
        "invalid_number",
    ),
    (
        "no period",
        (
            ("jammers[0].waveform", "pulsed"),
            ("jammers[0].pulse_period_s", 0),
            ("jammers[0].duty_cycle", 0.5),
        ),
        "invalid_number",
    ),
    (
        "window inside out",
        (("jammers[0].start_s", 0.5), ("jammers[0].end_s", 0.2)),
        "invalid_window",
    ),
):
    _declaration = with_jammer()
    for _path, _value in _changes:
        _declaration = changed(_declaration, _path, _value)
    defect(_name, _declaration, _reason)
defect(
    "same jammer id twice",
    changed(with_jammer(), "jammers", [{"jammer_id": "same", "node_id": "jam"}] * 2),
    "duplicate_id",
)
defect(
    "one jammer twice",
    changed(with_jammer(), "jammers", [{"node_id": "jam"}] * 2),
    "invalid_jammer",
)

defect(
    "flow to itself",
    changed(simple(), "flows", [{**ONE_FLOW, "dst_node_id": "ue"}]),
    "invalid_flow",
)
defect(
    "flow from a jammer",
    changed(with_jammer(), "flows", [{**ONE_FLOW, "src_node_id": "jam"}]),
    "invalid_flow",
)
defect(
    "flow to a jammer",
    changed(with_jammer(), "flows", [{**ONE_FLOW, "dst_node_id": "jam"}]),
    "invalid_flow",
)
defect(
    "flow from a monitor",
    changed(monitored(), "flows", [{**ONE_FLOW, "src_node_id": "mon"}]),
    "invalid_flow",
)
defect(
    "link to a jammer",
    changed(with_jammer(), "links", [{"src_node_id": "ue", "dst_node_id": "jam"}]),
    "invalid_link",
)

SENSING = {
    "plugin_id": "spectrum.sensing",
    "scope": {"all_nodes": True},
    "trigger": {"kind": "periodic", "interval_ms": 100.0},
}

for _name, _path, _value, _reason in (
    ("unknown plugin", "plugins[0].plugin_id", "no.such.policy", "unknown_plugin"),
    (
        "analyzer for policy",
        "plugins[0].plugin_id",
        "analyzer.delivery_stats",
        "unsupported_plugin_kind",
    ),
    ("version not served", "plugins[0].plugin_version", "9.9.9", "unknown_plugin"),
    (
        "raw per-packet trigger",
        "plugins[0].trigger",
        {"kind": "windowed_event", "event_kind": "on_packet_rx", "min_cooldown_ms": 10.0},
        "invalid_trigger",
    ),
    ("periodic without interval", "plugins[0].trigger", {"kind": "periodic"}, "invalid_trigger"),
    ("other trigger kind", "plugins[0].trigger", {"kind": "each_packet"}, "invalid_choice"),
    (
        "no interval of the trigger",
        "plugins[0].trigger",
        {"kind": "periodic", "interval_ms": 0},
        "invalid_number",
    ),
    (
        "unknown policy param",
        "plugins[0].params",
        {"no_such_parameter": 1},
        "invalid_plugin_params",
    ),
    ("policy key", "plugins[0].weight", 1, "unknown_key"),
    ("scope names nothing", "plugins[0].scope", {"node_ids": ["nobody"]}, "dangling_node_id"),
    (
        "scope of an interface",
        "plugins[0].scope",
        {"interface_refs": [{"node_id": "ue", "interface_id": "rf9"}]},
        "unknown_interface_id",
    ),
    ("scope of a role", "plugins[0].scope", {"roles": ["robot"]}, "invalid_choice"),
    ("scope flag as text", "plugins[0].scope", {"all_nodes": "yes"}, "invalid_choice"),
    ("scope key", "plugins[0].scope", {"everything": True}, "unknown_key"),
    ("scope of a subnet", "plugins[0].scope", {"subnet_ids": ["a"]}, "invalid_scene"),
    ("policy as text", "plugins[0]", "handover", "invalid_spec"),
):
    defect(_name, changed(bound(), _path, _value), _reason)
for _name, _declaration, _reason in (
    ("scope as text", changed(bound(), "plugins[0].scope", "everywhere"), "invalid_spec"),
    ("trigger as text", changed(bound(), "plugins[0].trigger", "often"), "invalid_spec"),
    ("no plugin id", removed(bound(), "plugins[0].plugin_id"), "missing_field"),
    (
        "same instance twice",
        given(simple(), "", "plugins", [handover(), handover()]),
        "duplicate_id",
    ),
):
    defect(_name, _declaration, _reason)


@pytest.mark.parametrize(
    ("declaration", "reason"),
    [item[1:] for item in DEFECTS],
    ids=[item[0] for item in DEFECTS],
)
def test_a_declaration_with_one_defect_is_refused_by_its_reason(
    declaration: Mapping[str, Any], reason: str
) -> None:
    """Each of these is the least scene with one thing wrong with it, and each is refused by the
    reason that names what is wrong."""
    error = refused(declaration)

    assert error.details["reason"] == reason


def test_a_refusal_says_where_the_defect_lies() -> None:
    error = refused(changed(simple(), "nodes[1].tx_power_dbm", True))

    assert error.details["section"] == "nodes"
    assert error.details["index"] == 1
    assert error.details["field"] == "tx_power_dbm"
    assert "nodes[1].tx_power_dbm" in error.message
    assert "True" in error.message


def test_a_venue_that_is_no_twin_venue_is_refused() -> None:
    error = refused(simple(), cast("TwinVenue", {"venue_id": "park"}))

    assert error.details["reason"] == "invalid_venue"


def test_a_link_role_of_a_constellation_is_refused_as_one_the_scene_cannot_join() -> None:
    error = refused(changed(linked(), "links[0].link_role", "feeder"))

    assert error.details["reason"] == "invalid_choice"
    assert "satellite" in error.message


def test_a_route_the_venue_does_not_hold_is_refused_by_name() -> None:
    walker = changed(
        simple(), "nodes[1]", node("ue", "terminal", (50.0, 0.0, 1.5), route_id="lane")
    )
    error = refused(walker, park())

    assert error.details["reason"] == "dangling_route_id"
    assert error.details["route_id"] == "lane"


def test_a_link_mixed_of_two_macs_is_refused_by_the_compiler() -> None:
    """The compiler requires the MAC that grants the uplink at both ends of a link or at neither:
    a declared link from a terminal that waits for grants to a gateway that shares by TDMA is
    refused, and the refusal names the compiler's own."""
    mixed = given(
        granted(),
        "",
        "links",
        [
            {"src_node_id": "ue", "dst_node_id": "gw"},
            {"src_node_id": "gw", "dst_node_id": "ue", "link_role": "backup"},
        ],
    )
    mixed["nodes"][0]["mac"] = "tdma"
    error = refused(mixed)

    assert error.details["reason"] == "invalid_scene"
    assert error.details["cause"] == "SEMANTIC_VALIDATION_ERROR"
    assert "mac.ul_grant.v1" in error.message


# -- 7. What is no declaration at all --


JUNK: tuple[object, ...] = (
    None,
    [],
    "scene",
    7,
    b"scene",
    object(),
    {1: "x"},
    {"nodes": None},
    {"nodes": [None]},
    {"nodes": [7]},
    {"nodes": {"a": {}}},
    {"scenario_id": "s", "duration_s": 1.0, "nodes": [object()]},
    {"scenario_id": "s", "duration_s": 1.0, "nodes": [{"node_id": object()}]},
)


def test_what_is_no_declaration_at_all_is_refused_and_no_other_error_let_out() -> None:
    for junk in JUNK:
        assert refused(junk).details["reason"]


def test_a_declaration_that_holds_itself_is_refused_and_never_walked_for_ever() -> None:
    params: dict[str, Any] = {}
    params["itself"] = params
    itself: dict[str, Any] = {"scenario_id": "s", "duration_s": 1.0}
    itself["itself"] = itself
    nested: dict[str, Any] = {"scenario_id": "s", "duration_s": 1.0}
    nested["nodes"] = nested

    assert refused(itself).details["reason"] == "unknown_key"
    assert refused(nested).details["reason"] == "invalid_spec"
    assert refused(given(simple(), "", "plugins", [handover(params=params)])).details["reason"] == (
        "invalid_plugin_params"
    )


# -- 8. Counts and the seed --


def fleet(terminals: int) -> dict[str, Any]:
    """One gateway and as many terminals as asked for, with no traffic."""
    declaration = simple()
    declaration["nodes"] = [
        node("gw", "gateway", (0.0, 0.0, 10.0), tx_power_dbm=30.0),
        *(
            node(f"ue-{step}", "terminal", (10.0 * step, 50.0, 1.5))
            for step in range(1, terminals + 1)
        ),
    ]
    del declaration["flows"]
    return declaration


def test_a_scene_holds_at_most_so_many_nodes() -> None:
    at_the_limit = composed(fleet(MAX_COMPOSED_NODES - 1))
    error = refused(fleet(MAX_COMPOSED_NODES))

    assert len(at_the_limit.scenario.nodes) == MAX_COMPOSED_NODES
    assert len(at_the_limit.scenario.logical_links) == 2 * (MAX_COMPOSED_NODES - 1)
    assert error.details["reason"] == "too_many_nodes"
    assert error.details["limit"] == MAX_COMPOSED_NODES


def test_a_scene_holds_at_most_so_many_flows() -> None:
    at_the_limit = composed(changed(simple(), "flows", [ONE_FLOW] * MAX_COMPOSED_FLOWS))
    error = refused(changed(simple(), "flows", [ONE_FLOW] * (MAX_COMPOSED_FLOWS + 1)))

    assert len(at_the_limit.scenario.traffic_flows) == MAX_COMPOSED_FLOWS
    assert error.details["reason"] == "too_many_flows"


def test_a_scene_holds_at_most_so_many_jammers() -> None:
    def jammed(count: int) -> dict[str, Any]:
        declaration = simple()
        declaration["nodes"] = [
            node("gw", "gateway", (0.0, 0.0, 10.0), tx_power_dbm=30.0),
            node("ue", "terminal", (50.0, 0.0, 1.5)),
            *(node(f"jam-{step}", "jammer", (25.0, 5.0 * step, 5.0)) for step in range(count)),
        ]
        declaration["jammers"] = [{"node_id": f"jam-{step}"} for step in range(count)]
        return declaration

    at_the_limit = composed(jammed(MAX_COMPOSED_JAMMERS))
    error = refused(jammed(MAX_COMPOSED_JAMMERS + 1))

    assert len(at_the_limit.scenario.jammers) == MAX_COMPOSED_JAMMERS
    assert error.details["reason"] == "too_many_jammers"


@pytest.mark.parametrize("seed", [True, -1, 1.5, "1", 2**64, None])
def test_a_seed_that_is_no_whole_number_from_zero_is_refused(seed: Any) -> None:
    error = refused(simple(), base_seed=seed)

    assert error.details["reason"] == "invalid_seed"


@pytest.mark.parametrize("seed", [0, 7, 2**63 - 1])
def test_a_seed_that_is_a_whole_number_from_zero_seeds_the_scene(seed: int) -> None:
    assert composed(simple(), base_seed=seed).scenario.base_seed == seed


# -- 9. The MACs and their conventions --


def every_node(declaration: Mapping[str, Any], mac: Any) -> dict[str, Any]:
    """A copy of ``declaration`` with every node mounting ``mac``."""
    return changed(declaration, "nodes", [{**entry, "mac": mac} for entry in declaration["nodes"]])


def test_a_tdma_frame_has_a_slot_for_every_node_that_mounts_it_and_ten_at_least() -> None:
    """A node that mounts ``mac.tdma.v1`` by name is given a frame with a slot for every node that
    mounts it, ten slots at least, none shorter than a millisecond. A jammer mounts no TDMA and
    takes no slot of the frame."""
    few = composed(simple()).scenario
    many = composed(fleet(21)).scenario
    mixed = composed(with_jammer()).scenario

    assert mac_params(few, "ue") == {"frame_duration_s": 0.01, "slots_per_frame": 10}
    assert mac_params(many, "ue-21") == {"frame_duration_s": 0.022, "slots_per_frame": 22}
    assert mac_params(mixed, "ue") == {"frame_duration_s": 0.01, "slots_per_frame": 10}


def test_no_tdma_slot_is_shorter_than_the_longest_packet_is_on_the_air() -> None:
    """A packet of 512 bytes at MCS 0 is on the air for 4.288 ms, so the slot grows to 5 ms; the
    same packet at MCS 2 takes 1.216 ms, and the slot is 2 ms."""
    slow = composed(changed(simple(), "flows[0].packet_size_bytes", 512)).scenario
    faster = composed(
        changed(changed(simple(), "flows[0].packet_size_bytes", 512), "flows[0].mcs", 2)
    ).scenario

    assert mac_params(slow, "ue") == {"frame_duration_s": 0.05, "slots_per_frame": 10}
    assert mac_params(faster, "ue") == {"frame_duration_s": 0.02, "slots_per_frame": 10}


def test_a_node_may_give_its_own_tdma_frame() -> None:
    own = composed(
        changed(
            simple(),
            "nodes[1].mac",
            {"mode": "tdma", "frame_duration_s": 0.02, "slots_per_frame": 4, "tx_slots": [1]},
        )
    ).scenario

    assert mac_params(own, "ue") == {
        "frame_duration_s": 0.02,
        "slots_per_frame": 4,
        "tx_slots": [1],
    }
    assert mac_params(own, "gw") == {"frame_duration_s": 0.01, "slots_per_frame": 10}


def test_a_gateway_that_grants_the_uplink_starts_its_grid_at_its_share_of_a_slot() -> None:
    """Of the gateways that grant the uplink, the first opens its slots at zero and every one
    after it at its own share of a slot, unless the caller says where. The share is taken from the
    slot the gateway itself was given."""
    bundle = composed(campus(), park())
    placed = composed(changed(campus(), "nodes[1].slot_offset_s", 0.00025), park()).scenario
    shorter = composed(
        changed(campus(), "nodes[1].mac", {"mode": "ul_grant", "slot_duration_s": 0.0005}), park()
    ).scenario

    assert mac_params(bundle.scenario, "gw-1") == {
        "slot_duration_s": SLOT_S,
        "slot_offset_s": 0.0,
        "total_prbs": TOTAL_PRBS,
        "scheduler": "rr",
    }
    assert mac_params(bundle.scenario, "gw-2") == {
        "slot_duration_s": SLOT_S,
        "slot_offset_s": 0.0005,
        "total_prbs": TOTAL_PRBS,
        "scheduler": "rr",
    }
    assert mac_params(placed, "gw-2")["slot_offset_s"] == 0.00025
    assert mac_params(shorter, "gw-2") == {
        "slot_duration_s": 0.0005,
        "slot_offset_s": 0.00025,
        "total_prbs": TOTAL_PRBS,
        "scheduler": "rr",
    }


def test_the_mac_of_a_node_is_mounted_with_the_parameters_the_declaration_gives() -> None:
    """A MAC is written by name, or as a mapping of its mode and the parameters of the primitive's
    schema; the three keys of a node that stand for parameters are written into it."""
    plain = composed(changed(simple(), "nodes[1].mac", "csma")).scenario
    told = composed(
        changed(simple(), "nodes[1].mac", {"mode": "csma", "contention_window_slots": 31})
    ).scenario
    scheduled = composed(
        twice(
            every_node(simple(), "prb_ofdma"),
            "nodes[0].total_prbs",
            20,
            "nodes[0].ul_scheduler",
            "priority",
        )
    ).scenario

    assert plain.node_profiles["ue"].interfaces[0].protocol_stack.type == "mac.csma.v1"
    assert mac_params(plain, "ue") == {}
    assert mac_params(told, "ue") == {"contention_window_slots": 31}
    assert mac_params(scheduled, "gw") == {
        "slot_duration_s": SLOT_S,
        "total_prbs": 20,
        "scheduler": "priority",
    }
    assert mac_params(scheduled, "ue") == {
        "slot_duration_s": SLOT_S,
        "total_prbs": TOTAL_PRBS,
        "scheduler": "pf",
    }


@pytest.mark.parametrize("mac", SUPPORTED_MAC_MODES)
def test_a_scene_composed_on_any_of_the_four_macs_runs_and_delivers(
    store: SqliteArtifactStore, mac: str
) -> None:
    """The least scene mounts each of the four MACs a declaration names, and on each of them real
    packets arrive."""
    result = folded(store, composed(every_node(simple(), mac)))

    assert result.manifest.termination_reason == "completed"
    assert sum(frame.network.total_hop_successes for frame in result.frames) > 0


# -- 10. The environment, the traffic and the jammers --


def test_the_environment_is_the_engines_own_unless_the_declaration_gives_it() -> None:
    own = composed(simple()).scenario.environment
    told = composed(
        changed(
            simple(),
            "environment",
            {
                "path_loss_exponent": 3.5,
                "reference_distance_m": 10.0,
                "reference_loss_db": 60.0,
                "noise_figure_db": 9.0,
                "ambient_psd_dbm_hz": -170.0,
            },
        )
    ).scenario.environment

    assert own == EnvironmentSpec(
        propagation=ModelSpecRef(
            type="prop.log_distance.v1", version="1.0.0", params={"exponent": 3.0}
        )
    )
    assert told == EnvironmentSpec(
        propagation=ModelSpecRef(
            type="prop.log_distance.v1",
            version="1.0.0",
            params={"exponent": 3.5, "reference_distance_m": 10.0, "reference_loss_db": 60.0},
        ),
        noise_figure_db=9.0,
        ambient_psd_dbm_hz=-170.0,
    )


def test_the_noise_figure_the_nodes_give_is_the_environments_when_they_agree() -> None:
    """The noise figure is the environment's alone: given on nodes it is written once, for the
    environment, where every node that gives it gives the same one."""
    both = composed(changed(simple(), "nodes[1].noise_figure_db", 9.0)).scenario.environment
    several = composed(
        changed(
            changed(simple(), "nodes[0].noise_figure_db", 9),
            "nodes[1].noise_figure_db",
            9.0,
        )
    ).scenario.environment
    agreeing = composed(
        changed(
            changed(simple(), "environment", {"noise_figure_db": 9.0}),
            "nodes[1].noise_figure_db",
            9,
        )
    ).scenario.environment

    partly = composed(
        changed(
            changed(simple(), "environment", {"path_loss_exponent": 3.2}),
            "nodes[1].noise_figure_db",
            9.0,
        )
    ).scenario.environment

    assert both.noise_figure_db == 9.0
    assert several.noise_figure_db == 9.0
    assert agreeing.noise_figure_db == 9.0
    assert partly.noise_figure_db == 9.0
    assert partly.propagation.params == {"exponent": 3.2}


def test_nodes_that_disagree_on_the_noise_figure_or_contradict_the_environment_are_refused() -> (
    None
):
    disagreeing = twice(simple(), "nodes[0].noise_figure_db", 5.0, "nodes[1].noise_figure_db", 9.0)
    contradicting = changed(
        changed(simple(), "environment", {"noise_figure_db": 5.0}),
        "nodes[1].noise_figure_db",
        9.0,
    )

    for declaration in (disagreeing, contradicting):
        error = refused(declaration)

        assert error.details["reason"] == "invalid_number"
        assert error.details["field"] == "noise_figure_db"
        assert "noise figure" in error.message


def test_flows_and_jammers_are_written_as_declared() -> None:
    traffic = composed(
        changed(
            simple(),
            "flows",
            [
                {
                    "flow_id": "video",
                    "src_node_id": "ue",
                    "dst_node_id": "gw",
                    "rate_pps": 20,
                    "packet_size_bytes": 128,
                    "model": "poisson",
                    "start_s": 0.25,
                    "end_s": 0.75,
                    "mcs": 3,
                },
                {"src_node_id": "gw", "dst_node_id": "ue", "rate_pps": 5, "packet_size_bytes": 64},
            ],
        )
    ).scenario
    emission = composed(
        changed(
            with_jammer(),
            "jammers",
            [
                {
                    "jammer_id": "sweep",
                    "node_id": "jam",
                    "waveform": "pulsed",
                    "pulse_period_s": 0.01,
                    "duty_cycle": 0.5,
                    "start_s": 0.5,
                }
            ],
        )
    ).scenario

    assert traffic.traffic_flows == {
        "video": TrafficFlowSpec(
            flow_id="video",
            src_node_id="ue",
            dst_node_id="gw",
            model=ModelSpecRef(
                type="traffic.poisson.v1", version="1.0.0", params={"rate_pps": 20.0}
            ),
            start_s=0.25,
            stop_s=0.75,
            packet_size_bytes=128,
            mcs=3,
        ),
        "flow-1": TrafficFlowSpec(
            flow_id="flow-1",
            src_node_id="gw",
            dst_node_id="ue",
            model=ModelSpecRef(type="traffic.cbr.v1", version="1.0.0", params={"rate_pps": 5.0}),
            start_s=0.0,
            stop_s=1.0,
            packet_size_bytes=64,
            mcs=0,
        ),
    }
    assert emission.jammers == {
        "sweep": JammerSpec(
            jammer_id="sweep",
            node_id="jam",
            interface_id="rf0",
            waveform=ModelSpecRef(
                type="jammer.pulsed.v1",
                version="1.0.0",
                params={"pulse_period_s": 0.01, "duty_cycle": 0.5},
            ),
            start_s=0.5,
            stop_s=None,
        )
    }
    barrage = composed(with_jammer()).scenario.jammers["jammer-0"]

    assert barrage.waveform == ModelSpecRef(type="jammer.barrage.v1", version="1.0.0")
    assert (barrage.start_s, barrage.stop_s) == (0.0, None)


def test_a_scene_without_flows_carries_no_traffic_and_a_jammer_without_an_entry_emits_nothing(
    store: SqliteArtifactStore,
) -> None:
    silent = removed(removed(with_jammer(), "jammers"), "flows")
    result = folded(store, composed(silent))

    assert result.manifest.termination_reason == "completed"
    assert result.run.records == ()
    assert [event.kind for event in result.run.events if event.kind == "interference"] == []


# -- 11. Control policies --


def corridor() -> dict[str, Any]:
    """Two gateways and a vehicle that drives past the middle of the park in seven seconds, on
    TDMA, with its uplink to the first gateway."""
    return {
        "scenario_id": "corridor",
        "duration_s": 7.0,
        "nodes": [
            node("gw-1", "gateway", (100.0, 150.0, 15.0), tx_power_dbm=30.0),
            node("gw-2", "gateway", (300.0, 150.0, 15.0), tx_power_dbm=30.0),
            node("car-1", "terminal", (20.0, 200.0, 1.5), route_id="road", speed_mps=40.0),
        ],
        "flows": [
            {"src_node_id": "car-1", "dst_node_id": "gw-1", "rate_pps": 50, "packet_size_bytes": 64}
        ],
    }


def test_a_bound_policy_is_bound_as_declared_and_decides_through_the_run(
    store: SqliteArtifactStore,
) -> None:
    """The handover policy bound over the terminals decides every 200 ms of the run, and hands
    the vehicle from the first gateway to the second as it drives past the middle."""
    declaration = given(
        corridor(), "", "plugins", [handover(instance_id="handover", scope={"roles": ["terminal"]})]
    )
    bundle = composed(declaration, park())

    assert bundle.scenario.plugin_bindings["handover"] == PluginBinding(
        instance_id="handover",
        plugin_id=POLICY.plugin_id,
        plugin_version=POLICY.version,
        scope=ControlScope(roles=(NodeRole.TERMINAL,)),
        trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=200.0),
        params={},
    )
    result = folded(store, bundle)

    assert result.manifest.termination_reason == "completed"
    assert sum(frame.network.control_decisions_count for frame in result.frames) > 30
    assert [
        (event.kind, event.node_id) for event in result.run.events if event.kind == "handover"
    ] == [("handover", "car-1")]


def test_a_policy_named_by_its_id_alone_is_bound_as_the_assembler_binds_the_handover() -> None:
    """With nothing but its id, a policy is bound under that id, over every node, and asked for a
    decision every 200 ms."""
    bindings = composed(given(simple(), "", "plugins", [{"plugin_id": POLICY.plugin_id}]))

    assert bindings.scenario.plugin_bindings == {
        POLICY.plugin_id: PluginBinding(
            instance_id=POLICY.plugin_id,
            plugin_id=POLICY.plugin_id,
            plugin_version=POLICY.version,
            scope=ControlScope(all_nodes=True),
            trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=200.0),
            params={},
        )
    }


def test_the_version_and_the_params_a_policy_is_given_are_kept() -> None:
    bindings = composed(
        given(
            simple(),
            "",
            "plugins",
            [handover(plugin_version=POLICY.version, params={"hysteresis_db": 9.0})],
        )
    ).scenario.plugin_bindings

    assert bindings[POLICY.plugin_id].plugin_version == POLICY.version
    assert bindings[POLICY.plugin_id].params == {"hysteresis_db": 9.0}


def test_two_policies_that_write_one_knob_on_one_target_are_refused() -> None:
    """Sensing, power control and reactive jamming all reach every node, and the last two both
    write the transmit power: the compiler's single-writer rule refuses the scene."""
    control = {**SENSING, "plugin_id": "spectrum.power_control"}
    reactive = {**SENSING, "plugin_id": "jam.reactive"}
    error = refused(given(simple(), "", "plugins", [SENSING, control, reactive]))

    assert error.details["reason"] == "single_writer_conflict"
    assert error.details["cause"] == "SINGLE_WRITER_CONFLICT"


def test_a_policy_that_reads_what_nothing_writes_is_refused_and_is_bound_once_something_does() -> (
    None
):
    control = {**SENSING, "plugin_id": "spectrum.power_control"}
    alone = refused(given(simple(), "", "plugins", [control]))
    together = composed(given(simple(), "", "plugins", [SENSING, control]), park())

    assert alone.details["reason"] == "invalid_scene"
    assert alone.details["cause"] == "SEMANTIC_VALIDATION_ERROR"
    assert "spectrum_occupancy" in alone.message
    assert set(together.scenario.plugin_bindings) == {"spectrum.sensing", "spectrum.power_control"}


def test_the_constants_say_what_a_declaration_may_name() -> None:
    assert SUPPORTED_ROLES == (
        "gateway",
        "terminal",
        "relay",
        "satellite",
        "jammer",
        "passive_monitor",
    )
    assert SUPPORTED_MAC_MODES == ("tdma", "ul_grant", "csma", "prb_ofdma")
    assert SUPPORTED_LINK_ROLES == ("access", "relay", "backup", "backbone")
    assert (MAX_COMPOSED_NODES, MAX_COMPOSED_LINKS, MAX_COMPOSED_FLOWS, MAX_COMPOSED_JAMMERS) == (
        1024,
        16384,
        512,
        64,
    )
    assert (MAX_COMPOSED_MCS, MAX_DECLARATION_DEPTH) == (31, 32)


# -- 12. An index too great to double, and a tree nested too deep to copy --


def nested(depth: int) -> dict[str, Any]:
    """A mapping nested ``depth`` mappings deep, with nothing but a leaf at the bottom."""
    value: dict[str, Any] = {"leaf": 1}
    for _ in range(depth - 1):
        value = {"deeper": value}
    return value


def nested_lists(depth: int) -> list[Any]:
    """A list nested ``depth`` lists deep, with nothing but a leaf at the bottom."""
    value: list[Any] = [1]
    for _ in range(depth - 1):
        value = [value]
    return value


def containers_deep(tree: object) -> int:
    """How many mappings and lists ``tree`` nests one inside another, counting itself."""
    count = 0
    while isinstance(tree, dict | list):
        count += 1
        inner = tree.values() if isinstance(tree, dict) else tree
        (only,) = inner
        tree = only
    return count


def with_mac(value: Any) -> dict[str, Any]:
    """The least scene whose terminal mounts a CSMA MAC with ``value`` for a parameter the MAC
    does not take. The scene is built afresh and never copied, as a copy is what the composer is
    not to make of it."""
    declaration = simple()
    declaration["nodes"][1]["mac"] = {"mode": "csma", "bogus": value}
    return declaration


def with_param(value: Any) -> dict[str, Any]:
    """The least scene with the handover policy bound, ``value`` given as one of its parameters."""
    declaration = simple()
    declaration["plugins"] = [handover(params={"hysteresis_db": value})]
    return declaration


@contextmanager
def promptly(limit_s: float = 60.0) -> Iterator[None]:
    """Fail a test that is still running after ``limit_s``: a refusal that hangs is no refusal.

    The limit is far above what a refusal takes, so that a machine under load fails no healthy
    composer, and far below the minutes a composer that doubles two to the power of two to the
    sixty-two spends on it.
    """
    if not hasattr(signal, "SIGALRM"):
        yield
        return

    def late(signum: int, frame: FrameType | None) -> None:
        raise AssertionError(f"still running after {limit_s:g} s")

    earlier = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, limit_s)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, earlier)


def test_a_flow_may_name_an_mcs_up_to_the_ceiling() -> None:
    at_the_limit = composed(changed(simple(), "flows[0].mcs", MAX_COMPOSED_MCS)).scenario

    assert at_the_limit.traffic_flows["flow-0"].mcs == MAX_COMPOSED_MCS


@pytest.mark.parametrize(
    "mcs",
    [MAX_COMPOSED_MCS + 1, 100_000_000, 2**62],
    ids=["the ceiling and one", "a hundred million", "two to the sixty-two"],
)
def test_an_mcs_beyond_the_ceiling_is_refused_before_any_rate_is_doubled(mcs: int) -> None:
    """The engine doubles the payload rate with every step of the index. An index beyond the
    ceiling is refused by its value, and the rate is never computed: a hundred million overflows
    it, and two to the sixty-two is computed for minutes."""
    with promptly():
        error = refused(changed(simple(), "flows[0].mcs", mcs))

    assert error.details["reason"] == "invalid_number"
    assert error.details["field"] == "mcs"
    assert str(MAX_COMPOSED_MCS) in error.message


@pytest.mark.parametrize("failure", [OverflowError("too great"), RecursionError("too deep")])
def test_an_overflow_or_a_recursion_under_the_composer_is_refused_and_let_out_no_other_error(
    monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    """The last guard of the composer turns an overflow or a recursion, wherever under it one
    happens, into a refusal that names what was raised."""

    def failing(*args: Any, **options: Any) -> None:
        raise failure

    monkeypatch.setattr(scenario_composer, "compile_scenario", failing)
    error = refused(simple())

    assert error.details["reason"] == "invalid_spec"
    assert error.details["cause"] == type(failure).__name__


@pytest.mark.parametrize("depth", [500, 2000])
def test_a_mac_parameter_nested_too_deep_is_refused_and_never_copied(depth: int) -> None:
    """A mapping nested 500 or 2,000 deep inside a MAC is refused as it is read, before anything
    copies it or measures it against a schema."""
    with promptly():
        error = refused(with_mac(nested(depth)))

    assert error.details["reason"] == "max_depth_exceeded"
    assert error.details["limit"] == MAX_DECLARATION_DEPTH
    assert len(error.message) <= 1000


@pytest.mark.parametrize("depth", [800, 2000])
def test_a_policy_parameter_nested_too_deep_is_refused_and_never_copied(depth: int) -> None:
    """A mapping nested 800 or 2,000 deep inside the parameters of a bound policy is refused as
    it is read, before anything copies it or measures it against the plugin's schema."""
    with promptly():
        error = refused(with_param(nested(depth)))

    assert error.details["reason"] == "max_depth_exceeded"
    assert error.details["limit"] == MAX_DECLARATION_DEPTH
    assert len(error.message) <= 1000


def test_a_parameter_nested_within_the_ceiling_is_left_to_the_rules_of_its_field() -> None:
    """A parameter nested ten deep is within the ceiling. The schema of the MAC or of the policy
    then refuses it for what it is, as it refuses any other value of the wrong shape."""
    mac = refused(with_mac(nested(10)))
    policy = refused(with_param(nested(10)))

    assert mac.details["reason"] == "invalid_mac_param"
    assert "bogus" in mac.message
    assert policy.details["reason"] == "invalid_plugin_params"
    assert "hysteresis_db" in policy.message


@pytest.mark.parametrize("tree", [nested, nested_lists], ids=["mappings", "lists"])
def test_the_ceiling_is_counted_from_the_declaration_down_to_the_parameter(tree: Any) -> None:
    """Four containers lie above a parameter of a MAC: the declaration, its nodes, the node and
    its MAC. A tree that brings the count to the ceiling is read, and one container beyond it is
    refused, whether the tree is made of mappings or of lists."""
    deepest = MAX_DECLARATION_DEPTH - 4
    assert containers_deep(tree(deepest)) == deepest
    at_the_limit = refused(with_mac(tree(deepest)))
    beyond = refused(with_mac(tree(deepest + 1)))

    assert at_the_limit.details["reason"] == "invalid_mac_param"
    assert "bogus" in at_the_limit.message
    assert beyond.details["reason"] == "max_depth_exceeded"


def test_a_refusal_quotes_a_value_of_a_hundred_thousand_characters_only_in_part() -> None:
    """The schema of a MAC or of a policy quotes the value it refuses. A value that long is
    quoted in a message of at most a thousand characters, which still names the parameter."""
    policy = refused(with_param("x" * 100_000))
    mac = refused(changed(simple(), "nodes[1].mac", {"mode": "csma", "slot_s": "x" * 100_000}))

    assert policy.details["reason"] == "invalid_plugin_params"
    assert "hysteresis_db" in policy.message
    assert len(policy.message) <= 1000
    assert mac.details["reason"] == "invalid_mac_param"
    assert "slot_s" in mac.message
    assert len(mac.message) <= 1000


def test_a_refusal_of_many_wrong_parameters_stays_short_however_long_each_is() -> None:
    """Three parameters, each wrong and each fifty thousand characters long, are refused together
    in one message: it is cut like any other, and not three times the length of the values."""
    wrong = {
        "mode": "tdma",
        "frame_duration_s": "x" * 50_000,
        "slots_per_frame": "y" * 50_000,
        "tx_slots": "z" * 50_000,
    }
    error = refused(changed(simple(), "nodes[1].mac", wrong))

    assert error.details["reason"] == "invalid_mac_param"
    assert len(error.message) <= 1000


class Unprintable:
    """A value whose repr raises, as an object of the caller's own might."""

    def __repr__(self) -> str:
        raise RuntimeError("a repr of its own")


def test_a_value_that_cannot_be_written_out_is_refused_all_the_same() -> None:
    """A refusal quotes the value it refuses. A value whose repr raises is refused by its type
    instead, and the error its repr raises is let out no more than any other."""
    declaration = simple()
    declaration["nodes"][1]["role"] = Unprintable()
    error = refused(declaration)

    assert error.details["reason"] == "unknown_role"
    assert "Unprintable" in error.message
