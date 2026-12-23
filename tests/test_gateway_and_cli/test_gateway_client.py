"""Seam S5 — ``GatewayClient``: the authoring host's typed access to a live Remote Job Gateway.

The client is exercised against a real uvicorn server over HTTPS here — the other gateway tests
serve it in-process — and against everything that can go wrong on the way: a gateway that cannot
be reached, one that answers something else, a job that does not finish, and a refusal.
"""

from __future__ import annotations

import json
import ssl
import threading
import urllib.request
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Response

from wsim.contracts import (
    ArtifactIntegrityError,
    ChannelAuthorityConflictError,
    ChannelAuthorityMode,
    IdempotencyConflictError,
    JobStatus,
    ReplayMode,
    ResourceNotFoundError,
    ScenarioPreset,
    WsimError,
)
from wsim.gateway import (
    ASGITransport,
    GatewayClient,
    GatewayService,
    GatewayUnreachableError,
    GatewayWaitTimeoutError,
    create_gateway_app,
)
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore

from .support import (
    EngineProbe,
    live_gateway,
    make_access_token,
    make_service,
    make_user,
    measured_link,
    ordinary_user,
    patch_link,
    plain_link,
    register_link_asset,
    terminal_profile,
)

Action = Callable[[GatewayClient, SqliteArtifactStore], Any]


# --------------------------------------------------------------------------
# A live server
# --------------------------------------------------------------------------


def test_over_a_live_server_the_client_talks_https_to_the_real_gateway(
    store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    service = make_service(store, executor=executor)
    token = make_access_token(store, make_user(store))
    with live_gateway(service) as live:
        # Not httpx and not this client: anyone who can make an authenticated HTTPS request can
        # use the gateway.
        request = urllib.request.Request(
            f"{live.url}/api/v1/health",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(
            request, timeout=60, context=ssl.create_default_context(cafile=str(live.cert_path))
        ) as response:
            assert response.status == 200
            assert json.loads(response.read())["gpu_model"] == "NVIDIA GeForce RTX 5090"

        with GatewayClient(
            live.url, verify=live.cert_path, token=token, timeout_s=120.0
        ) as gateway:
            assert gateway.health().status == "ok"
            job = gateway.wait_for_job(
                gateway.submit_scenario(patch_link(), idempotency_key="live-1").job_id
            )
            replay = gateway.wait_for_job(
                gateway.reproduce(
                    job.target_ref_id, replay_mode=ReplayMode.ACTION_LOG_REPLAY
                ).job_id
            )

            assert job.status is JobStatus.SUCCEEDED
            recorded = gateway.get_run(job.target_ref_id)
            assert recorded.run_id == job.target_ref_id
            assert gateway.get_run_metrics(job.target_ref_id).metrics == recorded.metrics_summary
            assert replay.status is JobStatus.SUCCEEDED
            reproduced = gateway.get_run(replay.result["run_id"])
            assert reproduced.artifact_checksums == recorded.artifact_checksums
    service.close()


# --------------------------------------------------------------------------
# What can go wrong on the way
# --------------------------------------------------------------------------


def test_a_gateway_that_cannot_be_reached_is_one_typed_error() -> None:
    # Nothing listens on port 1.
    with (
        GatewayClient("http://127.0.0.1:1", timeout_s=5.0) as gateway,
        pytest.raises(GatewayUnreachableError) as unreachable,
    ):
        gateway.health()

    assert unreachable.value.http_status == 502
    assert unreachable.value.details["base_url"] == "http://127.0.0.1:1"
    assert "http://127.0.0.1:1" in unreachable.value.message


def test_a_response_that_is_not_a_gateway_envelope_is_unreachable() -> None:
    app = FastAPI()

    @app.get("/api/v1/health")
    def not_the_gateway() -> Response:
        return Response("Bad Gateway", status_code=502)

    with (
        GatewayClient(transport=ASGITransport(app)) as gateway,
        pytest.raises(GatewayUnreachableError, match="without an error envelope"),
    ):
        gateway.health()


def test_waiting_for_a_job_that_does_not_finish_in_time_times_out_without_failing_the_job(
    store: SqliteArtifactStore,
) -> None:
    probe = EngineProbe()
    probe.gate = threading.Event()
    service = make_service(store, executor=RunExecutor(engine_factory=probe))
    token = make_access_token(store, make_user(store))
    with GatewayClient.over_asgi(create_gateway_app(service=service), token=token) as gateway:
        job = gateway.submit_scenario(plain_link())

        with pytest.raises(GatewayWaitTimeoutError) as timed_out:
            gateway.wait_for_job(job.job_id, timeout_s=0.2, poll_interval_s=0.02)

        assert timed_out.value.http_status == 504
        assert timed_out.value.details["status"] in ("pending", "running")
        # The job itself is untouched: it finishes as soon as the run can.
        probe.gate.set()
        assert gateway.wait_for_job(job.job_id).status is JobStatus.SUCCEEDED
    service.close()


def get_job(gateway: GatewayClient, store: SqliteArtifactStore) -> Any:
    return gateway.get_job("job-nowhere")


def get_run(gateway: GatewayClient, store: SqliteArtifactStore) -> Any:
    return gateway.get_run("run-nowhere")


def get_metrics(gateway: GatewayClient, store: SqliteArtifactStore) -> Any:
    return gateway.get_run_metrics("run-nowhere")


def reproduce(gateway: GatewayClient, store: SqliteArtifactStore) -> Any:
    return gateway.reproduce("run-nowhere")


def submit_violation(gateway: GatewayClient, store: SqliteArtifactStore) -> Any:
    """A scalar SINR trace under a jammer: the compiler refuses it before any compute."""
    asset = register_link_asset(store, "scalar-sinr")
    # An asset without an owner is an administrator's alone under the Web Console's rule;
    # the ordinary user presenting this request owns the trace, so what gets refused here
    # is the compiler's violation, not the asset's ownership.
    store.claim_asset_owner(asset.asset_id, asset.version, ordinary_user(store).user_id)
    return gateway.submit_scenario(measured_link(ChannelAuthorityMode.MEASURED_SINR_TRACE, asset))


@pytest.mark.parametrize(
    ("action", "error_class", "status"),
    [
        (get_job, ResourceNotFoundError, 404),
        (get_run, ResourceNotFoundError, 404),
        (get_metrics, ResourceNotFoundError, 404),
        (reproduce, ResourceNotFoundError, 404),
        (submit_violation, ChannelAuthorityConflictError, 422),
    ],
    ids=["job", "run", "metrics", "reproduce", "invalid-scenario"],
)
def test_the_client_raises_the_gateway_s_own_typed_error(
    gateway: GatewayClient,
    store: SqliteArtifactStore,
    action: Action,
    error_class: type[WsimError],
    status: int,
) -> None:
    with pytest.raises(error_class) as raised:
        action(gateway, store)

    assert type(raised.value) is error_class
    assert raised.value.http_status == status


def test_a_conflicting_key_is_raised_as_the_gateway_raised_it(gateway: GatewayClient) -> None:
    gateway.submit_scenario(plain_link(), idempotency_key="claimed")

    with pytest.raises(IdempotencyConflictError) as conflict:
        gateway.submit_scenario(patch_link(), idempotency_key="claimed")

    assert conflict.value.http_status == 409
    assert conflict.value.details["idempotency_key"] == "claimed"


def test_registering_a_changed_preset_version_is_an_integrity_conflict(
    gateway: GatewayClient,
) -> None:
    preset = ScenarioPreset(
        preset_id="tests.terminal", version="1.0.0", node_profiles={"terminal": terminal_profile()}
    )
    gateway.register_preset(preset)
    changed = preset.model_copy(
        update={"node_profiles": {"terminal": terminal_profile(tx_power_dbm=1.0)}}
    )

    with pytest.raises(ArtifactIntegrityError, match="immutable version"):
        gateway.register_preset(changed)


# --------------------------------------------------------------------------
# Ownership
# --------------------------------------------------------------------------


def test_the_client_closes_what_it_owns_and_leaves_a_supplied_client_to_its_owner(
    store: SqliteArtifactStore, service: GatewayService
) -> None:
    token = make_access_token(store, make_user(store))
    supplied = httpx.Client(
        transport=ASGITransport(create_gateway_app(service=service)),
        base_url="http://gateway",
        headers={"Authorization": f"Bearer {token}"},
    )
    owned = GatewayClient.over_asgi(create_gateway_app(service=service), token=token)
    borrower = GatewayClient(client=supplied, token=token)

    owned.close()
    borrower.close()

    assert not supplied.is_closed  # closing the borrower is not closing the owner's client
    supplied.get("/api/v1/health").raise_for_status()
    with pytest.raises(RuntimeError):
        owned.health()  # its own connection pool is gone
    supplied.close()
