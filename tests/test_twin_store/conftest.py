"""Fixtures and builders of the twin store tests.

Everything here is plain deterministic data: no clock, no random generator, no network.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any, NamedTuple, TypedDict

import pytest

from wsim.compiler import compile_scenario
from wsim.contracts import (
    BindingMap,
    CpuArch,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    RadioInterfaceSpec,
    RunManifest,
    ScenarioSpec,
    SiteBoundaryConfig,
    TimelineAction,
    TrafficFlowSpec,
    TwinSceneBundle,
    TwinVenue,
    TwinVenueRef,
    VenueKind,
    VenueObstacle,
    VenueRoute,
    VenueSceneryItem,
    sha256_canonical,
)
from wsim.engine_ref import reference_capability_manifest
from wsim.store import SqliteArtifactStore, UserRecord
from wsim.store.twin_store import TwinStore

#: Opaque to the store: only the gateway hashes and verifies real passwords.
PASSWORD_HASH = "an-opaque-hash-only-the-gateway-can-verify"

#: The two Radio Interface bands the test scenarios use.
ACCESS_BAND = (2.4e9, 20e6)
BACKBONE_BAND = (5.8e9, 40e6)


class Request(TypedDict):
    """How a store request names who is asking, and with what authority."""

    requester_user_id: str
    is_admin: bool


def as_user(user_id: str) -> Request:
    """The request of an ordinary user."""
    return {"requester_user_id": user_id, "is_admin": False}


def as_admin(user_id: str) -> Request:
    """The request of an administrator."""
    return {"requester_user_id": user_id, "is_admin": True}


class Accounts(NamedTuple):
    """Three accounts: an administrator and two ordinary users."""

    admin: UserRecord
    alice: UserRecord
    bob: UserRecord


@pytest.fixture
def store_root(tmp_path: Path) -> Path:
    return tmp_path / "wsim-store"


@pytest.fixture
def artifact_store(store_root: Path) -> Iterator[SqliteArtifactStore]:
    with SqliteArtifactStore(store_root) as opened:
        yield opened


@pytest.fixture
def twin(artifact_store: SqliteArtifactStore) -> Iterator[TwinStore]:
    with TwinStore(artifact_store) as opened:
        yield opened


@pytest.fixture
def accounts(artifact_store: SqliteArtifactStore) -> Accounts:
    return Accounts(
        admin=artifact_store.create_user("admin", PASSWORD_HASH, is_admin=True),
        alice=artifact_store.create_user("alice", PASSWORD_HASH, is_admin=False),
        bob=artifact_store.create_user("bob", PASSWORD_HASH, is_admin=False),
    )


# -- builders ------------------------------------------------------------------


def model(primitive: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=primitive, version="1.0.0", params=params)


def radio(tx_power_dbm: float = 20.0) -> RadioInterfaceSpec:
    return RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=ACCESS_BAND[0],
        bandwidth_hz=ACCESS_BAND[1],
        tx_power_dbm=tx_power_dbm,
        antenna=model("ant.isotropic.v1"),
        protocol_stack=model("mac.tdma.v1"),
    )


def profile(profile_id: str, role: NodeRole) -> NodeProfile:
    return NodeProfile(
        profile_id=profile_id,
        role=role,
        mobility=model("mob.static.v1"),
        interfaces=(radio(),),
    )


def scenario(
    scenario_id: str = "smoke",
    *,
    nodes: Mapping[str, NodeRole] | None = None,
    duration_s: float = 60.0,
) -> ScenarioSpec:
    """A network of one base station and two terminals, or of the ``nodes`` given.

    ``nodes`` maps a node id to its role. Every terminal sends a steady flow to ``bs-1``,
    which every network built here has.
    """
    roles = nodes or {"bs-1": NodeRole.GATEWAY, "t-1": NodeRole.TERMINAL, "t-2": NodeRole.TERMINAL}
    terminals = [node_id for node_id, role in roles.items() if role is NodeRole.TERMINAL]
    return ScenarioSpec(
        scenario_id=scenario_id,
        duration_s=duration_s,
        environment=EnvironmentSpec(propagation=model("prop.log_distance.v1", exponent=3.0)),
        node_profiles={
            "station": profile("station", NodeRole.GATEWAY),
            "terminal": profile("terminal", NodeRole.TERMINAL),
        },
        nodes={
            node_id: HeterogeneousNodeSpec(
                node_id=node_id, profile_id="station" if role is NodeRole.GATEWAY else "terminal"
            )
            for node_id, role in roles.items()
        },
        logical_links={
            f"{node_id}-up": LogicalLinkSpec(
                link_id=f"{node_id}-up",
                src_node_id=node_id,
                src_interface_id="rf0",
                dst_node_id="bs-1",
                dst_interface_id="rf0",
                link_role=LinkRole.ACCESS,
            )
            for node_id in terminals
        },
        traffic_flows={
            f"{node_id}-flow": TrafficFlowSpec(
                flow_id=f"{node_id}-flow",
                src_node_id=node_id,
                dst_node_id="bs-1",
                model=model("traffic.cbr.v1", rate_pps=2.0),
                start_s=0.0,
                stop_s=duration_s,
            )
            for node_id in terminals
        },
    )


def build_venue(
    venue_id: str = "campus",
    version: str = "1.0.0",
    *,
    name: str = "小园区",
    boundary: SiteBoundaryConfig | None = None,
) -> TwinVenue:
    """A small campus of one building and a walking route, or the same place as a ``Live Site``."""
    live = boundary is not None and boundary.has_live_site
    return TwinVenue(
        venue_id=venue_id,
        version=version,
        name=name,
        kind=VenueKind.INDOOR_LAB if live else VenueKind.CAMPUS_3D,
        seed=42,
        bounds_m=(0.0, 17.85, 0.0, 6.9, 0.0, 3.2) if live else (0.0, 400.0, 0.0, 300.0, 0.0, 90.0),
        obstacles=(
            VenueObstacle(
                obstacle_id="partition" if live else "b1",
                name="Center building",
                shape="box",
                position_m=(9.0, 3.45, 1.25) if live else (200.0, 150.0, 20.0),
                size_m=(0.2, 6.9, 2.5) if live else (40.0, 30.0, 40.0),
                material="concrete",
                attenuation_db=18.0,
                editable=not live,
                site_locked=live,
            ),
        ),
        scenery=(
            VenueSceneryItem(
                scenery_id="river", kind="river", points_m=((0.0, 20.0), (400.0, 60.0))
            ),
        ),
        routes=(
            VenueRoute(
                route_id="loop",
                name="Walking loop",
                waypoints_m=((20.0, 20.0, 1.5), (380.0, 20.0, 1.5), (380.0, 280.0, 1.5)),
                closed_loop=True,
                default_speed_mps=1.4,
            ),
        ),
        site_boundary=boundary or SiteBoundaryConfig(),
    )


#: The boundary of the laboratory's ``Live Site``: two live base stations and the partition.
LAB_BOUNDARY = SiteBoundaryConfig(
    has_live_site=True,
    locked_node_ids=("rru-live-1", "rru-live-2"),
    locked_obstacle_ids=("partition",),
    boundary_statement="不修改现场设备",
)


def build_lab_venue(version: str = "1.0.0") -> TwinVenue:
    return build_venue("lab-studio", version, name="实验室", boundary=LAB_BOUNDARY)


def bundle_of(
    venue: TwinVenue,
    *,
    bundle_id: str = "scene-1",
    nodes: Mapping[str, NodeRole] | None = None,
    digest: str | None = None,
) -> TwinSceneBundle:
    """A scene in ``venue``: the venue named by ``digest`` (its own unless given) and a network."""
    network = nodes or {"bs-1": NodeRole.GATEWAY, "t-1": NodeRole.TERMINAL}
    terminals = [node_id for node_id, role in network.items() if role is NodeRole.TERMINAL]
    return TwinSceneBundle(
        bundle_id=bundle_id,
        name=f"A walk through {venue.name}",
        venue=TwinVenueRef(
            venue_id=venue.venue_id,
            version=venue.version,
            sha256=digest or sha256_canonical(venue),
        ),
        scenario=scenario(venue.venue_id, nodes=network),
        # A sampling at five seconds, aimed at a terminal when the network has one.
        timeline_actions=(
            TimelineAction(
                action_id="sample-1",
                kind="sample",
                at_s=5.0,
                target_id=terminals[0],
                params={"metric": "sinr_db"},
            ),
        )
        if terminals
        else (),
        binding_map=BindingMap(raw_to_node_id={"walker": "t-1"}, raw_to_interface_id={"rf": "rf0"}),
    )


def rows_of(
    artifact_store: SqliteArtifactStore, table: str, *columns: str
) -> list[tuple[Any, ...]]:
    """The rows of one table, read straight from the database."""
    with closing(sqlite3.connect(artifact_store.db_path)) as raw:
        return [tuple(row) for row in raw.execute(f"SELECT {', '.join(columns)} FROM {table}")]


def count_rows(artifact_store: SqliteArtifactStore, table: str) -> int:
    with closing(sqlite3.connect(artifact_store.db_path)) as raw:
        return int(raw.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def roles_of(scenario_spec: ScenarioSpec) -> Mapping[NodeRole, Sequence[str]]:
    """The node ids of a scenario, grouped by the role of their ``Node Profile``."""
    grouped: dict[NodeRole, list[str]] = {}
    for node_id, spec in scenario_spec.nodes.items():
        grouped.setdefault(scenario_spec.node_profiles[spec.profile_id].role, []).append(node_id)
    return grouped


def store_run(
    artifact_store: SqliteArtifactStore, scenario_spec: ScenarioSpec, run_id: str
) -> RunManifest:
    """Compile ``scenario_spec`` for the Python engine and archive one run of it, as a job does."""
    plan = compile_scenario(scenario_spec, reference_capability_manifest())
    artifact_store.save_build_plan(plan)
    manifest = RunManifest(
        run_id=run_id,
        scenario_id=plan.expanded_scenario.scenario_id,
        engine_image_digest="sha256:" + "e" * 64,
        ns3_baseline_id="wsim-reference-python-1.0.0",
        engine_capability_api="1.0.0",
        sdk_version="1.0.0",
        cpu_arch=CpuArch.DARWIN_ARM64,
        scenario_canonical_digest=plan.scenario_canonical_digest,
        build_plan_digest=plan.build_plan_digest,
    )
    artifact_store.save_run_manifest(manifest)
    return manifest
