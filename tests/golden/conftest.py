"""Fixtures of the golden suite: an authoritative store, a scratch directory, a gateway."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from wsim.gateway import GatewayClient, GatewayService, create_gateway_app
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

from .support import golden_plugins, make_access_token, make_service, make_user


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteArtifactStore]:
    """The authoritative store of the compute host, with nothing registered yet."""
    with SqliteArtifactStore(tmp_path / "store") as opened:
        yield opened


@pytest.fixture
def work_dir(tmp_path: Path) -> Path:
    """A scratch directory for the raw field exports an asset is ingested from."""
    directory = tmp_path / "field"
    directory.mkdir()
    return directory


@pytest.fixture
def executor(store: SqliteArtifactStore) -> RunExecutor:
    """A host executor on the official plugins (with the measured-asset replay plugin)."""
    return RunExecutor(plugins=golden_plugins(store))


@pytest.fixture
def service(store: SqliteArtifactStore, executor: RunExecutor) -> Iterator[GatewayService]:
    """The gateway's behaviour over ``store``, presenting the x64 + RTX 5090 compute host."""
    opened = make_service(store, executor=executor)
    yield opened
    opened.close()


@pytest.fixture
def admin(store: SqliteArtifactStore) -> UserRecord:
    """One administrator, for the gateway client: golden tests reproduce runs the executor
    archived before any user existed, and those belong to the administrators."""
    return make_user(store, username="admin", admin=True)


@pytest.fixture
def gateway(
    service: GatewayService, store: SqliteArtifactStore, admin: UserRecord
) -> Iterator[GatewayClient]:
    """A typed client served by the gateway application in this process (no socket), presenting
    the administrator's access token."""
    client = GatewayClient.over_asgi(
        create_gateway_app(service=service), token=make_access_token(store, admin)
    )
    yield client
    client.close()


@pytest.fixture
def runner() -> CliRunner:
    """Drives the ``wsim`` commands in this process."""
    return CliRunner()
