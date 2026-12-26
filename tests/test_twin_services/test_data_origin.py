"""Data Origin at the gateway (ADR-0016, Q4): where the host has Sionna RT, a ``Coverage Field``
is traced by it unless the request names another tracer, the gateway says which tracers it has,
and a run answers with its manifest whole — so the twin labels what it draws from the gateway's
own answers.

Each host is pinned, so that the tests say the same on a machine with a GPU as on one without:
the device the gateway probes is replaced, and Sionna RT is stood in for in the tests that ask
what the gateway *asks of*, not what Sionna RT computes, which ``test_estimator_and_coverage``
covers with the adapter's stand-in.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_gateway_and_cli.support import make_access_token, make_user

from test_twin_services.conftest import open_service
from test_twin_services.support import base_run_of, open_small_session, wait_for_job
from wsim.contracts import ScenarioSpec
from wsim.gateway import GatewayService, create_gateway_app
from wsim.gpu_pool import ComputeDevice
from wsim.store import SqliteArtifactStore

GRID: dict[str, Any] = {"bounds_m": [0.0, 200.0, 0.0, 100.0], "step_m": 20.0}
#: The accelerator of the image with the GPU stack, as PyTorch reports it there.
RTX_5090 = ComputeDevice(
    backend="torch-cuda",
    device="cuda:0",
    gpu_model="NVIDIA GeForce RTX 5090",
    torch_version="2.9.0",
    cuda_version="12.8",
    numpy_version="2.0.0",
)
#: A host without a GPU: the image without the GPU stack.
NO_GPU = ComputeDevice(backend="numpy", device="cpu", numpy_version="2.0.0")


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
def gpu_host(
    store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[GatewayService, TestClient]]:
    """A gateway on the image with the GPU stack: Sionna RT installed, an RTX 5090 with CUDA
    12.8. Sionna RT is only stood in for."""
    monkeypatch.setattr("wsim.gateway.service.detect_compute_device", lambda: RTX_5090)
    service, client = _client_of(store, "alice", sionna_rt=True)
    try:
        yield service, client
    finally:
        service.close()


@pytest.fixture
def plain_host(
    store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[GatewayService, TestClient]]:
    """A gateway on the image without the GPU stack: no Sionna RT and no GPU."""
    monkeypatch.setattr("wsim.gateway.service.detect_compute_device", lambda: NO_GPU)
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
    assert on_gpu.json()["gpu_model"] == "NVIDIA GeForce RTX 5090"
    assert on_gpu.json()["cuda_version"] == "12.8"
    assert on_plain.status_code == 200, on_plain.text
    assert on_plain.json()["tracers"] == ["builtin_ray_caster"]
    assert on_plain.json()["default_coverage_method"] == "builtin_ray_caster"
    assert on_plain.json()["gpu_model"] is None
    assert on_plain.json()["cuda_version"] is None


def test_a_gateway_told_its_gpu_model_answers_with_that_model(
    store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gateway may be told the GPU of its host, as its health answer has always named it: the
    answer carries that model unchanged, and the CUDA version the probe reports."""
    monkeypatch.setattr("wsim.gateway.service.detect_compute_device", lambda: RTX_5090)
    service, client = _client_of(
        store, "carol", sionna_rt=False, gpu_model="NVIDIA RTX 6000 Ada Generation"
    )
    try:
        answer = client.get("/api/v1/twin/tracers")
    finally:
        service.close()

    assert answer.status_code == 200, answer.text
    assert answer.json()["gpu_model"] == "NVIDIA RTX 6000 Ada Generation"
    assert answer.json()["cuda_version"] == "12.8"


def test_a_gateway_probes_its_host_for_sionna_rt_when_it_is_not_told(
    store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The host is pinned on both sides of the probe: Sionna RT absent is a host without the
    package at all, present one with it, wherever the tests run."""
    from test_engine_ref_twin.test_geometry_propagation import FakeSionnaRt, install

    monkeypatch.setitem(sys.modules, "sionna", None)
    monkeypatch.setitem(sys.modules, "sionna.rt", None)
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


def test_a_run_made_through_the_gateway_answers_with_the_machine_it_ran_on(
    gpu_host: tuple[GatewayService, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The twin reads who computed a run's channel and what the machine was from the run's
    answer, which carries the manifest whole: the accelerator the runner learned of its host."""
    _, client = gpu_host
    monkeypatch.setattr("wsim.runtime.runner.detect_compute_device", lambda: RTX_5090)
    session_id = open_small_session(client)["session_id"]

    run_id = base_run_of(client, session_id)["result"]["run_id"]

    manifest = client.get(f"/api/v1/runs/{run_id}").json()["manifest"]
    assert manifest["tracers"] == ["estimate"]
    assert manifest["tracer_fallback_reasons"] == []
    assert manifest["gpu_model"] == "NVIDIA GeForce RTX 5090"
    assert manifest["cuda_version"] == "12.8"


# --------------------------------------------------------------------------
# A scenario that requires Sionna RT
# --------------------------------------------------------------------------


def _scenario_requiring_sionna_rt() -> ScenarioSpec:
    """The smallest link, on a scenario that says it requires Sionna RT."""
    from test_gateway_and_cli.support import plain_link

    return plain_link(duration_s=0.1).model_copy(update={"requires_sionna_rt": True})


def _jobs_requiring_sionna_rt() -> list[tuple[str, dict[str, Any]]]:
    """A job of each kind that compiles a scenario, on the scenario that requires Sionna RT."""
    scenario = _scenario_requiring_sionna_rt().model_dump(mode="json")
    experiment = {"experiment_id": "requiring-sionna", "scenario": scenario}
    return [
        ("single_run", {"job_kind": "single_run", "scenario": scenario}),
        ("experiment", {"job_kind": "experiment", "experiment": experiment}),
    ]


def _refusal_of(client: TestClient, job: dict[str, Any]) -> tuple[Any, Any]:
    """What the gateway answers to the scenario that requires Sionna RT, at validation and at
    submission of ``job``."""
    checked = client.post(
        "/api/v1/validate",
        json={"scenario": _scenario_requiring_sionna_rt().model_dump(mode="json")},
    )
    submitted = client.post("/api/v1/jobs", json=job)
    return checked, submitted


@pytest.mark.parametrize(
    ("job", "payload"),
    _jobs_requiring_sionna_rt(),
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_a_gateway_on_a_host_without_sionna_rt_refuses_a_scenario_that_requires_it(
    plain_host: tuple[GatewayService, TestClient], job: str, payload: dict[str, Any]
) -> None:
    """The scenario requires Sionna RT and the host has none: the gateway refuses it before
    anything is compiled, with the reason, at validation and at submission of a job of either kind
    alike, and no run is recorded. Nothing of the scenario is traced by the built-in ray caster in
    its place."""
    service, client = plain_host

    checked, submitted = _refusal_of(client, payload)

    assert checked.status_code == 200
    assert checked.json()["valid"] is False
    error = checked.json()["error"]
    assert error["error_code"] == "CAPABILITY_MISMATCH"
    assert error["details"] == {
        "scenario_id": "plain-link",
        "requires": "sionna_rt",
        "reason": "sionna_rt_not_installed",
    }
    assert "requires Sionna RT" in error["message"]
    assert submitted.status_code == 422
    assert submitted.json() == error
    assert service.store.list_runs() == []


def test_a_gateway_on_a_host_with_sionna_rt_runs_a_scenario_that_requires_it(
    gpu_host: tuple[GatewayService, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The host has Sionna RT: the gateway admits the scenario and the job runs. Sionna RT is
    stood in for on this host, wherever the tests run, so that the compiler — which asks the host
    itself — agrees with what the gateway was told."""
    from test_engine_ref_twin.test_geometry_propagation import FakeSionnaRt, install

    install(monkeypatch, FakeSionnaRt())
    _, client = gpu_host

    submitted = client.post("/api/v1/jobs", json=_jobs_requiring_sionna_rt()[0][1])

    assert submitted.status_code == 201, submitted.text
    job = wait_for_job(client, submitted.json()["job_id"])
    assert job["status"] == "succeeded", job


def test_the_gateway_judges_the_requirement_by_what_it_was_told_of_its_host(
    store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sionna RT is on the host and the gateway was told it is not: what the gateway was told
    decides, as it decides what a coverage field is traced by, so that one account of the host
    holds for both."""
    from test_engine_ref_twin.test_geometry_propagation import FakeSionnaRt, install

    install(monkeypatch, FakeSionnaRt())
    monkeypatch.setattr("wsim.gateway.service.detect_compute_device", lambda: NO_GPU)
    service, client = _client_of(store, "dave", sionna_rt=False)
    try:
        checked, _ = _refusal_of(client, _jobs_requiring_sionna_rt()[0][1])
    finally:
        service.close()

    assert checked.json()["valid"] is False
    assert checked.json()["error"]["details"]["reason"] == "sionna_rt_not_installed"
