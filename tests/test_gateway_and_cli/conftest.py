"""Fixtures of the scheduler / gateway / CLI tests: a real store and a gateway over it."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from typer.testing import CliRunner

from wsim.gateway import GatewayClient, GatewayService, create_gateway_app
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

from .support import (
    VENDOR_CSV,
    lenient_plugins,
    make_access_token,
    make_service,
    make_user,
    ordinary_user,
    plain_link,
    write_yaml,
)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteArtifactStore]:
    """An authoritative store with nothing registered yet."""
    with SqliteArtifactStore(tmp_path / "store") as opened:
        yield opened


@pytest.fixture
def user(store: SqliteArtifactStore) -> UserRecord:
    """One ordinary platform user; a test that needs the console's rules holds itself to it.
    The account named ``researcher`` when the store already holds one, so fixtures that share
    the store present the same account."""
    return ordinary_user(store)


@pytest.fixture
def admin(store: SqliteArtifactStore) -> UserRecord:
    """One administrator, for tests that manage users or read every audit record."""
    return make_user(store, username="admin", admin=True)


@pytest.fixture
def runner() -> CliRunner:
    """Drives the ``wsim`` commands in this process."""
    return CliRunner()


@pytest.fixture
def files(tmp_path: Path) -> dict[str, Path]:
    """The files a workflow reads: a scenario, an experiment spec and a raw field export."""
    scenario = plain_link(duration_s=0.5)
    experiment = {
        "experiment_id": "cli-sweep",
        "scenario": scenario.model_dump(mode="json"),
        "sweep_params": {"traffic_flows.f.model.params.rate_pps": [10, 20]},
        "seed_list": [42, 43],
        "max_cpu_workers": 2,
    }
    raw = tmp_path / "telemetry.csv"
    raw.write_text(VENDOR_CSV, encoding="utf-8")
    return {
        "scenario": write_yaml(tmp_path, "link.yaml", scenario.model_dump(mode="json")),
        "experiment": write_yaml(tmp_path, "sweep.yaml", experiment),
        "raw": raw,
    }


@pytest.fixture
def executor() -> RunExecutor:
    """A host executor on the official plugins, with control budgets a loaded host cannot miss."""
    return RunExecutor(plugins=lenient_plugins())


@pytest.fixture
def service(store: SqliteArtifactStore, executor: RunExecutor) -> Iterator[GatewayService]:
    """The gateway's behaviour over ``store``, presenting the x64 + RTX 5090 compute host."""
    opened = make_service(store, executor=executor)
    yield opened
    opened.close()


@pytest.fixture
def gateway(
    service: GatewayService, store: SqliteArtifactStore, user: UserRecord
) -> Iterator[GatewayClient]:
    """A typed client served by the gateway application in this process (no socket), presenting
    an ordinary signed-in user: everything it submits belongs to them."""
    client = GatewayClient.over_asgi(_app(service), token=make_access_token(store, user))
    yield client
    client.close()


@pytest.fixture
def admin_gateway(
    service: GatewayService, store: SqliteArtifactStore, admin: UserRecord
) -> Iterator[GatewayClient]:
    """A typed client presenting an administrator: it reads every job and run of the host."""
    client = GatewayClient.over_asgi(_app(service), token=make_access_token(store, admin))
    yield client
    client.close()


def _app(service: GatewayService) -> FastAPI:
    return create_gateway_app(service=service)
