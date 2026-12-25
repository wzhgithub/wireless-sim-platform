"""Fixtures of the twin service tests: a real store, three accounts, and a gateway over them."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_gateway_and_cli.support import lenient_plugins, make_access_token, make_user

from wsim.gateway import GatewayService, create_gateway_app
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

from .support import TOKEN_BEARER

SESSION_COOKIE = "wsim_session"
CSRF_HEADER = "X-CSRF-Token"


class Accounts(NamedTuple):
    """Three accounts of one store: an administrator and two ordinary users."""

    admin: UserRecord
    alice: UserRecord
    bob: UserRecord


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteArtifactStore]:
    """An authoritative store with nothing registered yet."""
    with SqliteArtifactStore(tmp_path / "store") as opened:
        yield opened


@pytest.fixture
def accounts(store: SqliteArtifactStore) -> Accounts:
    """An administrator and two ordinary users, ``alice`` and ``bob``."""
    return Accounts(
        admin=make_user(store, username="admin", admin=True),
        alice=make_user(store, username="alice"),
        bob=make_user(store, username="bob"),
    )


def open_service(store: SqliteArtifactStore, **settings: object) -> GatewayService:
    """A gateway over ``store`` on the official plugins, with control budgets a loaded host
    cannot lose to thread scheduling alone."""
    return GatewayService(store, executor=RunExecutor(plugins=lenient_plugins()), **settings)  # type: ignore[arg-type]


@pytest.fixture
def service(store: SqliteArtifactStore) -> Iterator[GatewayService]:
    """The gateway's behaviour over ``store``; closed when the test ends."""
    opened = open_service(store)
    yield opened
    opened.close()


@pytest.fixture
def app(service: GatewayService) -> FastAPI:
    """The gateway application over the test's service."""
    return create_gateway_app(service=service)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    """A synchronous client of the gateway application, in this process and over no socket."""
    with TestClient(app) as opened:
        yield opened


def bearer(store: SqliteArtifactStore, user: UserRecord) -> dict[str, str]:
    """The headers of a request that identifies itself by one of ``user``'s access tokens."""
    return {"Authorization": f"{TOKEN_BEARER} {make_access_token(store, user)}"}


def _signed_in_as(
    app: FastAPI, store: SqliteArtifactStore, user: UserRecord
) -> Iterator[TestClient]:
    """A client of its own presenting one user's token: two such clients are two different users,
    never one client dressed in turn."""
    with TestClient(app, headers=bearer(store, user)) as opened:
        yield opened


@pytest.fixture
def as_admin(app: FastAPI, store: SqliteArtifactStore, accounts: Accounts) -> Iterator[TestClient]:
    """A client presenting the administrator's token on every request."""
    yield from _signed_in_as(app, store, accounts.admin)


@pytest.fixture
def as_alice(app: FastAPI, store: SqliteArtifactStore, accounts: Accounts) -> Iterator[TestClient]:
    """A client presenting ``alice``'s token on every request."""
    yield from _signed_in_as(app, store, accounts.alice)


@pytest.fixture
def as_bob(app: FastAPI, store: SqliteArtifactStore, accounts: Accounts) -> Iterator[TestClient]:
    """A client presenting ``bob``'s token on every request."""
    yield from _signed_in_as(app, store, accounts.bob)
