"""Seam S5 — the console's host status page: how busy the compute host is, for any signed-in user.

The numbers a user reads must agree with the authoritative store's own job records: pending and
running as the store counts them, the host's concurrency limits as the gateway is configured with.
The GPU slot usage is the one count the gateway itself keeps — the free permits of its slot
semaphore — and the page reports that rather than inventing a measurement of the accelerator.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from wsim.contracts import JobStatus
from wsim.gateway import ASGITransport, GatewayClient, create_gateway_app
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

from .support import (
    COMPUTE_HOST,
    EngineProbe,
    make_access_token,
    make_service,
    make_user,
    plain_link,
    wait_until,
)

API = "/api/v1"


@pytest.fixture
def harness(store: SqliteArtifactStore, executor: RunExecutor) -> Iterator[dict[str, Any]]:
    """A gateway over its own store, with plain HTTP clients of an ordinary user and an admin."""
    service = make_service(store, executor=executor)
    app = create_gateway_app(service=service)
    alice = make_user(store, username="alice")
    admin = make_user(store, username="admin", admin=True)
    opened: dict[str, Any] = {
        "service": service,
        "store": store,
        "app": app,
        "alice": alice,
        "as_alice": _client_for(app, make_access_token(store, alice)),
        "as_admin": _client_for(app, make_access_token(store, admin)),
    }
    yield opened
    opened["as_alice"].close()
    opened["as_admin"].close()
    service.close()


def _client_for(app: FastAPI, token: str) -> httpx.Client:
    return httpx.Client(
        transport=ASGITransport(app),
        base_url="http://gateway",
        headers={"Authorization": f"Bearer {token}"},
    )


def _typed_client(harness: dict[str, Any], user: UserRecord) -> GatewayClient:
    """The typed client of the harness's application, presenting ``user``'s token."""
    client = GatewayClient.over_asgi(
        harness["app"], token=make_access_token(harness["store"], user)
    )
    return client


def test_the_host_status_of_a_quiet_host_agrees_with_the_store(harness: dict[str, Any]) -> None:
    store: SqliteArtifactStore = harness["store"]
    with _typed_client(harness, harness["alice"]) as alice:
        finished = alice.wait_for_job(
            alice.submit_scenario(plain_link(), idempotency_key="done").job_id
        )
    assert finished.status.value == "succeeded"

    body = _get(harness["as_alice"], "/host/status")
    assert body["host_arch"] == COMPUTE_HOST["host_arch"]
    assert body["gpu_model"] == COMPUTE_HOST["gpu_model"]
    assert (body["jobs_pending"], body["jobs_running"]) == (0, 0)
    assert body["jobs_pending"] == store.count_jobs(status=JobStatus.PENDING)
    assert body["jobs_running"] == store.count_jobs(status=JobStatus.RUNNING)
    assert body["max_job_workers"] == 2
    assert body["gpu_worker_slots"] == 2
    assert body["gpu_slots_in_use"] == 0  # no batch is being served: every slot permit is back

    assert _get(harness["as_admin"], "/host/status") == body


def test_the_host_status_reports_running_and_pending_jobs(harness: dict[str, Any]) -> None:
    store: SqliteArtifactStore = harness["store"]
    probe = EngineProbe()
    probe.gate = threading.Event()  # neither run can finish until the test lets it
    service = make_service(store, executor=RunExecutor(engine_factory=probe), max_job_workers=1)
    try:
        app = create_gateway_app(service=service)
        running_client = httpx.Client(
            transport=ASGITransport(app),
            base_url="http://gateway",
            headers={"Authorization": f"Bearer {make_access_token(store, harness['alice'])}"},
        )
        typed = GatewayClient.over_asgi(app, token=make_access_token(store, harness["alice"]))
        first = typed.submit_scenario(plain_link(), idempotency_key="first")
        second = typed.submit_scenario(plain_link(), idempotency_key="second")
        wait_until(lambda: store.get_job(first.job_id).status is JobStatus.RUNNING)

        body = _get(running_client, "/host/status")
        assert body["jobs_running"] == 1
        assert body["jobs_running"] == store.count_jobs(status=JobStatus.RUNNING)
        assert body["jobs_pending"] == 1
        assert body["jobs_pending"] == store.count_jobs(status=JobStatus.PENDING)
        assert body["gpu_slots_in_use"] == 0

        probe.gate.set()
        typed.wait_for_job(first.job_id)
        typed.wait_for_job(second.job_id)
        assert _get(running_client, "/host/status")["jobs_running"] == 0
        running_client.close()
        typed.close()
    finally:
        probe.gate.set()  # never leave a run waiting if an assertion failed above
        service.close()


def _get(client: httpx.Client, path: str) -> dict[str, Any]:
    response = client.get(f"{API}{path}")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body
