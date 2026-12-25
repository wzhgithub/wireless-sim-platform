"""Two engine backends behind one seam (ADR-0013), and no standing-in.

A job says which ``Engine Backend`` it asks for. The executor builds that engine and no other: the
containerized ``ns-3 + 5G-LENA`` engine is reached through the real adapter here, over the real
control protocol, with a stand-in process at the other end of it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_engine_and_golden_phy.support import ScenarioBuilder  # noqa: F401  (fixtures load)
from test_engine_lena.conftest import HERE, StubRig, install_executable
from test_engine_lena.support import publish_outputs
from test_gateway_and_cli.support import plain_link

from wsim.contracts import EngineBackendKind, EngineUnavailableError
from wsim.engine_lena import LenaBackendConfig
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

LENA = EngineBackendKind.NS3_5G_LENA
PYTHON = EngineBackendKind.PYTHON_REF


def backends(executor: RunExecutor) -> dict[EngineBackendKind, Any]:
    return {status.backend: status for status in executor.backends()}


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StubRig:
    """The stand-in for ``wsim-lena-runner``: a real process that speaks the real protocol."""
    rig = StubRig(
        install_executable(tmp_path / "bin" / "wsim-lena-runner", HERE / "stub_lena_runner.py"),
        tmp_path,
    )
    for name, value in rig.environment.items():
        monkeypatch.setenv(name, value)
    return rig


def test_a_host_told_nothing_about_the_containerized_engine_does_not_offer_it() -> None:
    offered = backends(RunExecutor())

    assert set(offered) == {PYTHON, LENA}
    assert offered[PYTHON].available and offered[PYTHON].reason == "available"
    assert offered[PYTHON].engine_capability_api == "1.0.0"
    assert not offered[LENA].available
    assert offered[LENA].reason == "not_configured"


def test_a_host_whose_engine_program_is_missing_says_so(
    tmp_path: Path, store: SqliteArtifactStore
) -> None:
    executor = RunExecutor(lena_config=LenaBackendConfig.binary(tmp_path / "nowhere"))

    offered = backends(executor)

    assert not offered[LENA].available
    assert offered[LENA].reason == "binary_not_found"


def test_a_job_asking_for_an_engine_this_host_cannot_run_is_refused_and_runs_on_nothing(
    tmp_path: Path, store: SqliteArtifactStore
) -> None:
    """The refusal names the engine that is missing; it is never answered with a run of the Python
    engine, which the job's user would read as the containerized engine's."""
    executor = RunExecutor(lena_config=LenaBackendConfig.binary(tmp_path / "nowhere"))

    with pytest.raises(EngineUnavailableError) as refused:
        executor.run_scenario(plain_link(duration_s=0.2), store, engine_backend=LENA)

    assert refused.value.http_status == 503
    assert refused.value.details["engine_backend"] == LENA.value
    assert refused.value.details["reason"] == "binary_not_found"
    assert store.list_runs() == []


def test_a_host_that_reaches_the_containerized_engine_runs_the_job_on_it(
    stub: StubRig, store: SqliteArtifactStore
) -> None:
    """The same submission runs on the engine it asked for: through the containerized engine's
    adapter, its control protocol and its output files, and the run says which engine made it."""
    executor = RunExecutor(lena_config=stub.config())
    scenario = plain_link(duration_s=0.5)

    plan = executor.compile(scenario, store, engine_backend=LENA)
    publish_outputs(stub.outputs, plan, scenario.base_seed)
    manifest = executor.execute(plan, store, engine_backend=LENA)

    assert manifest.engine_backend is LENA
    assert manifest.runner_state.value == "succeeded"
    assert store.get_run_manifest(manifest.run_id) == manifest
    offered = backends(executor)
    assert offered[LENA].available
    assert offered[LENA].engine_capability_api == "1.1.0"
    assert "capability" in stub.commands() and "prepare" in stub.commands()


def test_a_run_of_the_python_engine_is_still_recorded_as_one(
    stub: StubRig, store: SqliteArtifactStore
) -> None:
    """Offering the second engine changes nothing for a job that asks for the first."""
    executor = RunExecutor(lena_config=stub.config())

    manifest = executor.run_scenario(plain_link(duration_s=0.2), store)

    assert manifest.engine_backend is PYTHON
    assert all(command == "capability" for command in stub.commands()) or not stub.commands()


# --------------------------------------------------------------------------
# Through the gateway
# --------------------------------------------------------------------------


def http_of(store: SqliteArtifactStore, admin: UserRecord, **service: Any) -> Any:
    """The gateway application over ``store``, and a client presenting ``admin``'s token."""
    from fastapi.testclient import TestClient
    from test_gateway_and_cli.support import make_access_token

    from wsim.gateway import GatewayService, create_gateway_app

    opened = GatewayService(store, **service)
    app = create_gateway_app(service=opened)
    return opened, TestClient(
        app, headers={"Authorization": "Bearer " + make_access_token(store, admin)}
    )


def make_admin(store: SqliteArtifactStore) -> Any:
    from test_gateway_and_cli.support import make_user

    return make_user(store, username="admin", admin=True)


def submission(engine_backend: str) -> dict[str, Any]:
    return {
        "job_kind": "single_run",
        "engine_backend": engine_backend,
        "scenario": plain_link(duration_s=0.3).model_dump(mode="json"),
    }


def test_a_job_asking_over_http_for_an_engine_this_host_cannot_run_is_refused(
    tmp_path: Path, store: SqliteArtifactStore
) -> None:
    service, client = http_of(
        store, make_admin(store), lena_config=LenaBackendConfig.binary(tmp_path / "nowhere")
    )
    try:
        refused = client.post("/api/v1/jobs", json=submission(LENA.value))
        listed = client.get("/api/v1/jobs").json()

        body = envelope_of(refused, 503, "ENGINE_UNAVAILABLE")
        assert body["details"]["engine_backend"] == "ns3_5g_lena"
        # The job is on record as one that could not run — never as one that ran on another engine.
        assert [job["status"] for job in listed] == ["cancelled"]
        assert listed[0]["error_code"] == "ENGINE_UNAVAILABLE"
        assert store.list_runs() == []
    finally:
        service.close()


def test_a_job_asking_over_http_for_the_containerized_engine_runs_on_it_and_says_so(
    stub: StubRig, store: SqliteArtifactStore
) -> None:
    service, client = http_of(store, make_admin(store), lena_config=stub.config())
    try:
        offered = {
            item["backend"]: item for item in client.get("/api/v1/twin/engines").json()["backends"]
        }

        assert offered[LENA]["available"] is True
        # The stand-in engine publishes the files a run produced from a directory it is told of;
        # they are laid out as the engine would lay them out, before the job runs.
        scenario = plain_link(duration_s=0.3)
        publish_outputs(
            stub.outputs,
            RunExecutor(lena_config=stub.config()).compile(scenario, store, engine_backend=LENA),
            scenario.base_seed,
        )
        queued = client.post("/api/v1/jobs", json=submission(LENA.value))
        assert queued.status_code == 201, queued.text
        job = wait_for_job(queued.json()["job_id"], client)
        assert job["status"] == "succeeded", job
        manifest = client.get(f"/api/v1/runs/{job['result']['run_id']}").json()["manifest"]
        assert manifest["engine_backend"] == "ns3_5g_lena"
        kept = store.get_job(job["job_id"])
        assert kept.engine_backend is LENA
        assert store.get_run_manifest(job["result"]["run_id"]).engine_backend is LENA
        # The Python engine was not started in its place: the stub received the whole run.
        assert "prepare" in stub.commands() and "collect" in stub.commands()
    finally:
        service.close()


def envelope_of(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body: dict[str, Any] = response.json()
    assert body["error_code"] == code
    return body


def wait_for_job(job_id: str, client: Any) -> dict[str, Any]:
    import time

    deadline = time.monotonic() + 120.0
    job: dict[str, Any]
    while time.monotonic() < deadline:
        job = client.get(f"/api/v1/jobs/{job_id}").json()
        if job["status"] in ("succeeded", "failed", "cancelled"):
            ended: dict[str, Any] = dict(job)
            return ended
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish")
