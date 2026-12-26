"""Fixtures of the end-to-end tests: a real gateway over a real store, and three accounts.

The gateway is started the way the command line starts one — :class:`~wsim.gateway.GatewayService`
over an opened store, with nothing replaced — so it runs the reference engine
(``ReferenceDiscreteEventAdapter``) on the official plugins, keeps a real ``TwinStore`` and a real
realtime ingest, and puts what the platform ships into the store as it opens. Nothing of the twin
services is doubled: a test drives the routes the Web Console drives.

One gateway serves the tests of one module, as one deployment serves a session of work; each
test opens what it needs of its own and leaves the scheduler as it found it.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_gateway_and_cli.support import make_access_token, make_user

from wsim.gateway import GatewayService, create_gateway_app
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

from .support import TOKEN_BEARER

#: The built pages of the console, as the repository keeps them for the gateway to serve.
CONSOLE_DIRECTORY = Path(__file__).resolve().parents[2] / "web" / "static"


def pytest_configure(config: pytest.Config) -> None:
    """Name the markers of these tests here: the project's pytest settings are a frozen contract,
    and a marker nobody has named is only a warning."""
    config.addinivalue_line(
        "markers",
        "scale_60s: runs a scene for the sixty seconds it ships with, which takes minutes on the"
        " reference engine; WSIM_SCALE_60S=1 asks for such a test",
    )


class Gateway(NamedTuple):
    """A gateway over a store of its own, and the three accounts of that store."""

    store: SqliteArtifactStore
    service: GatewayService
    app: FastAPI
    admin: UserRecord
    """An Administrator."""
    alice: UserRecord
    """An ordinary user, who opens the twin's sessions."""
    bob: UserRecord
    """A second ordinary user, who must find nothing of Alice's."""

    def client(self, user: UserRecord | None) -> TestClient:
        """A client of this gateway presenting ``user``'s access token on every request, or no
        credentials at all when ``user`` is ``None``."""
        if user is None:
            return TestClient(self.app)
        token = make_access_token(self.store, user)
        return TestClient(self.app, headers={"Authorization": f"{TOKEN_BEARER} {token}"})


@pytest.fixture(scope="module")
def gateway(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Gateway]:
    """A real gateway over a store of its own, shared by the tests of one module."""
    root = tmp_path_factory.mktemp("e2e-twin") / "store"
    with SqliteArtifactStore(root) as store:
        service = GatewayService(store)
        try:
            yield Gateway(
                store=store,
                service=service,
                app=create_gateway_app(service=service),
                admin=make_user(store, username="admin", admin=True),
                alice=make_user(store, username="alice"),
                bob=make_user(store, username="bob"),
            )
        finally:
            service.close()


@pytest.fixture
def as_admin(gateway: Gateway) -> Iterator[TestClient]:
    """A client presenting the administrator's token on every request."""
    with gateway.client(gateway.admin) as client:
        yield client


@pytest.fixture
def as_alice(gateway: Gateway) -> Iterator[TestClient]:
    """A client presenting an ordinary user's token on every request."""
    with gateway.client(gateway.alice) as client:
        yield client


@pytest.fixture
def as_bob(gateway: Gateway) -> Iterator[TestClient]:
    """A client presenting a second ordinary user's token on every request."""
    with gateway.client(gateway.bob) as client:
        yield client


@pytest.fixture
def anonymous(gateway: Gateway) -> Iterator[TestClient]:
    """A client presenting no credentials: a visitor the gateway can name nobody as."""
    with gateway.client(None) as client:
        yield client
