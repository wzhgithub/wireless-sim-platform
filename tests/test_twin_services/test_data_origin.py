"""Data Origin at the gateway (ADR-0016, Q4): where the host has Sionna RT, a ``Coverage Field``
is traced by it unless the request names another tracer, the gateway says which tracers it has,
and a run answers with its manifest whole — so the twin labels what it draws from the gateway's
own answers.

Sionna RT is stood in for in the first four tests: they ask what the gateway *asks of*, not
what Sionna RT computes, which ``test_estimator_and_coverage`` covers with the adapter's
stand-in.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_gateway_and_cli.support import make_access_token, make_user

from test_twin_services.conftest import open_service
from test_twin_services.support import base_run_of, open_small_session
from wsim.gateway import GatewayService, create_gateway_app
from wsim.store import SqliteArtifactStore

GRID: dict[str, Any] = {"bounds_m": [0.0, 200.0, 0.0, 100.0], "step_m": 20.0}


def _client_of(
    store: SqliteArtifactStore, username: str, **settings: Any
) -> tuple[GatewayService, TestClient]:
    """A gateway over ``store`` built with ``settings``, and a client signed in to it as a
    new user ``username``."""
    service = open_service(store, **settings)
    app: FastAPI = create_gateway_app(service=service)
    token = make_access_token(store, make_user(store, username=username))
    return service, TestClient(app, headers={"Authorization": f"Bearer {token}"})


@pytest.fixture
def gpu_host(store: SqliteArtifactStore) -> Iterator[tuple[GatewayService, TestClient]]:
    """A gateway on a host where Sionna RT is installed: the image with the GPU stack."""
    service, client = _client_of(store, "alice", sionna_rt=True)
    try:
        yield service, client
    finally:
        service.close()


@pytest.fixture
def plain_host(store: SqliteArtifactStore) -> Iterator[tuple[GatewayService, TestClient]]:
    """A gateway on a host where Sionna RT is not installed."""
    service, client = _client_of(store, "bob", sionna_rt=False)
    try:
        yield service, client
    finally:
        service.close()


def _coverage(client: TestClient, grid: dict[str, Any] | None = None) -> Any:
    return client.post(
        "/api/v1/twin/coverage",
        params={"bundle_id": "small-scene"},
        json={"venue_id": "small-venue", "grid": grid or GRID},
    )


def test_a_coverage_field_is_traced_by_sionna_rt_by_default_where_the_host_has_it(
    gpu_host: tuple[GatewayService, TestClient],
) -> None:
    _, client = gpu_host
    open_small_session(client)

    answer = _coverage(client)

    assert answer.status_code == 200, answer.text
    # The grid says Sionna RT was asked of; who answered is the field's ``source``, which on this
    # host — where Sionna RT is only stood in for — is the built-in caster, labelled so.
    assert answer.json()["grid"]["method"] == "sionna_rt"
    assert answer.json()["source"] == "builtin_ray_caster"


def test_a_request_that_names_the_built_in_caster_keeps_it_on_a_host_with_sionna_rt(
    gpu_host: tuple[GatewayService, TestClient],
) -> None:
    """The built-in caster stays one request away, to set a field of Sionna RT against."""
    _, client = gpu_host
    open_small_session(client)

    answer = _coverage(client, {**GRID, "method": "builtin_ray_caster"})

    assert answer.status_code == 200, answer.text
    assert answer.json()["grid"]["method"] == "builtin_ray_caster"
    assert answer.json()["source"] == "builtin_ray_caster"


def test_on_a_host_without_sionna_rt_a_field_is_traced_by_the_built_in_caster_by_default(
    plain_host: tuple[GatewayService, TestClient],
) -> None:
    _, client = plain_host
    open_small_session(client)

    answer = _coverage(client)

    assert answer.status_code == 200, answer.text
    assert answer.json()["grid"]["method"] == "builtin_ray_caster"
    assert answer.json()["source"] == "builtin_ray_caster"


def test_a_request_that_names_sionna_rt_on_a_host_without_it_gets_a_field_that_says_who_did(
    plain_host: tuple[GatewayService, TestClient],
) -> None:
    """The fallback stays and is seen: asked of Sionna RT, the field says who computed it."""
    _, client = plain_host
    open_small_session(client)

    answer = _coverage(client, {**GRID, "method": "sionna_rt"})

    assert answer.status_code == 200, answer.text
    assert answer.json()["grid"]["method"] == "sionna_rt"
    assert answer.json()["source"] == "builtin_ray_caster"


def test_the_gateway_says_which_tracers_it_has_and_which_it_uses_by_default(
    gpu_host: tuple[GatewayService, TestClient],
    plain_host: tuple[GatewayService, TestClient],
) -> None:
    _, gpu = gpu_host
    _, plain = plain_host

    on_gpu = gpu.get("/api/v1/twin/tracers")
    on_plain = plain.get("/api/v1/twin/tracers")

    assert on_gpu.status_code == 200, on_gpu.text
    assert on_gpu.json()["tracers"] == ["builtin_ray_caster", "sionna_rt"]
    assert on_gpu.json()["default_coverage_method"] == "sionna_rt"
    assert on_plain.status_code == 200, on_plain.text
    assert on_plain.json()["tracers"] == ["builtin_ray_caster"]
    assert on_plain.json()["default_coverage_method"] == "builtin_ray_caster"
    for answer in (on_gpu, on_plain):
        body = answer.json()
        assert body["gpu_model"] is None or isinstance(body["gpu_model"], str)
        assert body["cuda_version"] is None or isinstance(body["cuda_version"], str)


def test_a_gateway_probes_its_host_for_sionna_rt_when_it_is_not_told(
    store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_engine_ref_twin.test_geometry_propagation import FakeSionnaRt, install

    absent = open_service(store)
    try:
        assert absent.tracers == ("builtin_ray_caster",)
    finally:
        absent.close()
    install(monkeypatch, FakeSionnaRt())
    present = open_service(store)
    try:
        assert present.tracers == ("builtin_ray_caster", "sionna_rt")
    finally:
        present.close()


def test_a_run_made_through_the_gateway_answers_with_its_data_origin(
    plain_host: tuple[GatewayService, TestClient],
) -> None:
    """The twin reads who computed a run's channel and what the machine was from the run's
    answer, which carries the manifest whole."""
    _, client = plain_host
    session_id = open_small_session(client)["session_id"]

    run_id = base_run_of(client, session_id)["result"]["run_id"]

    manifest = client.get(f"/api/v1/runs/{run_id}").json()["manifest"]
    assert manifest["tracers"] == ["estimate"]
    assert manifest["tracer_fallback_reasons"] == []
    assert manifest["gpu_model"] is None  # nothing on this host has a CUDA device
    assert manifest["cuda_version"] is None
