"""``wsim gateway serve`` names the engine it can reach, and a gateway so built reaches it.

This repairs the third of the four defects of Q16: the gateway's command line had no setting by
which a host named the ``ns-3 + 5G-LENA`` engine. The engine is reached in one of three ways, and
the setting given chooses among them (ADR-0016): a service of its own beside the gateway, a
program on the host, or one container per run. Here the gateway is built from each of them, and
the first — the engine service — is followed from the command line to a job that runs on it: the
real ``wsim gateway serve`` as a child process, the real engine service, and runs of the stub
runner served by it.
"""

from __future__ import annotations

import hashlib
import json
import queue
import ssl
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TextIO, cast

import httpx
import pytest
from test_engine_lena.conftest import (
    ServiceRig,
    StubRig,
    engine_service,
    installed_stub,
    short_directory,
)
from test_engine_lena.support import publish_outputs

from test_gateway_and_cli.support import (
    console_script,
    make_access_token,
    make_user,
    plain_link,
)
from wsim.contracts import EngineBackendKind, SchemaValidationError
from wsim.engine_lena import LenaBackendConfig
from wsim.gateway import GatewayService, create_gateway_app
from wsim.store import SqliteArtifactStore

LENA = EngineBackendKind.NS3_5G_LENA
PYTHON = EngineBackendKind.PYTHON_REF
IMAGE = "registry.invalid/wsim/ns3-lena:5.4@sha256:" + "a" * 64
SOCKET = "/var/lib/wsim-engine/engine.sock"
WORK_DIR = "/var/lib/wsim-engine"

#: Startup of a Python server process; generous, as a loaded shared host starts slowly.
STARTUP_TIMEOUT_S = 120.0


def wsim() -> Any:
    from wsim.cli.main import app

    return app


def serve_line(tmp_path: Path, *engine: str) -> list[str]:
    """The arguments of ``serve`` for a test: a store and a certificate of their own, then the
    engine's settings under test."""
    return [
        "gateway",
        "serve",
        "--store-root",
        str(tmp_path / "store"),
        "--tls-dir",
        str(tmp_path / "tls"),
        *engine,
    ]


@contextmanager
def engine_service_of(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[ServiceRig, StubRig]]:
    """The engine service serving runs of an installed stub, as the engine's tests start it."""
    with (
        short_directory() as short_dir,
        installed_stub(tmp_path, monkeypatch) as stub,
        engine_service(short_dir, stub, monkeypatch) as rig,
    ):
        yield rig, stub


def stub_digest(stub: StubRig) -> str:
    return hashlib.sha256(stub.binary.read_bytes()).hexdigest()


def stub_records(stub: StubRig) -> list[dict[str, Any]]:
    if not stub.log.exists():
        return []
    lines = stub.log.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


# --------------------------------------------------------------------------
# The command line
# --------------------------------------------------------------------------


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """What ``serve`` hands the application's factory, in place of building the application."""
    seen: dict[str, Any] = {}

    def factory(root: Any, **settings: Any) -> Any:
        seen["root"] = root
        seen.update(settings)
        return "the application"

    def serve(application: Any, **settings: Any) -> None:
        seen["served"] = application

    monkeypatch.setattr("wsim.cli.gateway.create_gateway_app", factory)
    monkeypatch.setattr("wsim.cli.gateway.serve_gateway", serve)
    return seen


@pytest.mark.parametrize(
    ("engine", "mode"),
    [
        (["--lena-binary", "/opt/wsim-lena-runner"], "binary"),
        (["--lena-image", IMAGE], "docker"),
        (["--lena-socket", SOCKET, "--lena-work-dir", WORK_DIR], "service"),
    ],
    ids=["a program on the host", "a container per run", "a service of its own"],
)
def test_serve_hands_the_engine_the_command_line_named_to_the_application(
    runner: Any, built: dict[str, Any], tmp_path: Path, engine: list[str], mode: str
) -> None:
    served = runner.invoke(wsim(), [*serve_line(tmp_path, *engine), "--max-job-workers", "3"])

    assert served.exit_code == 0, served.output
    config = built["lena_config"]
    assert isinstance(config, LenaBackendConfig)
    assert config.mode == mode
    assert built["root"] == tmp_path / "store"  # the store it was told, and nothing in its place
    assert built["max_job_workers"] == 3
    assert built["served"] == "the application"


def test_serve_without_a_setting_for_the_engine_tells_the_application_nothing(
    runner: Any, built: dict[str, Any], tmp_path: Path
) -> None:
    served = runner.invoke(wsim(), serve_line(tmp_path))

    assert served.exit_code == 0, served.output
    assert built["lena_config"] is None


def test_the_engine_service_is_named_by_its_socket_and_by_its_work_directory(
    runner: Any, built: dict[str, Any], tmp_path: Path
) -> None:
    socket, work_dir = tmp_path / "engine.sock", tmp_path / "engine"
    served = runner.invoke(
        wsim(),
        serve_line(tmp_path, "--lena-socket", str(socket), "--lena-work-dir", str(work_dir)),
    )

    assert served.exit_code == 0, served.output
    config = cast(LenaBackendConfig, built["lena_config"])
    assert (config.service_socket, config.service_work_dir) == (socket, work_dir)
    # The runs are made where the service reads them.
    assert config.workspace_root == work_dir / "runs"


@pytest.mark.parametrize(
    "engine",
    [
        ["--lena-binary", "/opt/wsim-lena-runner", "--lena-image", IMAGE],
        [
            "--lena-binary",
            "/opt/wsim-lena-runner",
            "--lena-socket",
            "/e.sock",
            "--lena-work-dir",
            "/e",
        ],
        ["--lena-image", IMAGE, "--lena-socket", "/e.sock", "--lena-work-dir", "/e"],
        ["--lena-socket", "/e.sock"],
        ["--lena-work-dir", "/e"],
    ],
    ids=["two ways", "three ways", "image and service", "socket alone", "work directory alone"],
)
def test_serve_refuses_the_engine_named_in_two_ways_or_the_service_named_by_half(
    runner: Any, built: dict[str, Any], tmp_path: Path, engine: list[str]
) -> None:
    served = runner.invoke(wsim(), serve_line(tmp_path, *engine))

    assert served.exit_code == 1
    assert "SCHEMA_VALIDATION_ERROR" in served.output
    assert built == {}  # nothing was built


def test_serve_refuses_an_image_that_is_not_pinned_by_its_digest(
    runner: Any, built: dict[str, Any], tmp_path: Path
) -> None:
    served = runner.invoke(wsim(), serve_line(tmp_path, "--lena-image", "wsim/ns3-lena:5.4"))

    assert served.exit_code == 1
    assert "SCHEMA_VALIDATION_ERROR" in served.output  # a tag alone is not reproducible
    assert built == {}


def test_the_rule_of_the_command_line_is_a_function_of_its_own(tmp_path: Path) -> None:
    from wsim.cli.gateway import lena_backend

    assert lena_backend(binary=None, image=None, socket=None, work_dir=None) is None
    service = lena_backend(binary=None, image=None, socket=tmp_path / "s", work_dir=tmp_path / "w")
    assert isinstance(service, LenaBackendConfig) and service.mode == "service"
    with pytest.raises(SchemaValidationError) as refused:
        lena_backend(binary=None, image=None, socket=tmp_path / "s", work_dir=None)
    assert refused.value.details["reason"] == "engine_service_half_named"


# --------------------------------------------------------------------------
# The application, built with the engine service
# --------------------------------------------------------------------------


@contextmanager
def gateway_of(store: SqliteArtifactStore, **settings: Any) -> Iterator[httpx.Client]:
    """The gateway application over ``store``, served in this process; a client holding an
    administrator's token."""
    from wsim.gateway import ASGITransport

    service = GatewayService(store, **settings)
    app = create_gateway_app(service=service)
    token = make_access_token(store, make_user(store, username="admin", admin=True))
    try:
        with httpx.Client(
            transport=ASGITransport(app),
            base_url="http://gateway",
            headers={"Authorization": f"Bearer {token}"},
        ) as client:
            yield client
    finally:
        service.close()


def engines(client: httpx.Client) -> dict[str, dict[str, Any]]:
    listed = client.get("/api/v1/twin/engines")
    assert listed.status_code == 200, listed.text
    backends = cast(list[dict[str, Any]], listed.json()["backends"])
    return {item["backend"]: item for item in backends}


def submission() -> dict[str, Any]:
    scenario = plain_link(duration_s=0.3)
    return {
        "job_kind": "single_run",
        "engine_backend": LENA.value,
        "scenario": scenario.model_dump(mode="json"),
    }


def wait_for_job(job_id: str, client: httpx.Client) -> dict[str, Any]:
    deadline = time.monotonic() + 120.0
    while time.monotonic() < deadline:
        job = cast(dict[str, Any], client.get(f"/api/v1/jobs/{job_id}").json())
        if job["status"] in ("succeeded", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish")


def test_a_gateway_told_where_the_engine_service_is_lists_the_engine_as_available(
    tmp_path: Path, store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        engine_service_of(tmp_path, monkeypatch) as (rig, stub),
        gateway_of(store, lena_config=rig.config()) as client,
    ):
        offered = engines(client)

        assert offered[LENA]["available"] is True
        assert offered[LENA]["reason"] == "available"
        assert offered[LENA]["image_digest"] == "sha256:" + stub_digest(stub)
        assert offered[PYTHON]["available"] is True  # the Python engine, as before


def test_a_job_asking_for_the_engine_service_runs_on_it_and_on_no_other_engine(
    tmp_path: Path, store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    with engine_service_of(tmp_path, monkeypatch) as (rig, stub):
        scenario = plain_link(duration_s=0.3)
        from wsim.scheduler import RunExecutor

        plan = RunExecutor(lena_config=rig.config()).compile(scenario, store, engine_backend=LENA)
        publish_outputs(stub.outputs, plan, scenario.base_seed)
        with gateway_of(store, lena_config=rig.config()) as client:
            queued = client.post("/api/v1/jobs", json=submission())
            assert queued.status_code == 201, queued.text
            job = wait_for_job(queued.json()["job_id"], client)
            manifest = client.get(f"/api/v1/runs/{job['result']['run_id']}").json()["manifest"]

            assert job["status"] == "succeeded", job
            assert manifest["engine_backend"] == LENA.value
            # The run went through the service: an engine was started by it, with the job's own
            # seed, and received the whole run.
            started = {record["argv"][-1] for record in stub_records(stub) if "argv" in record}
            assert str(scenario.base_seed) in started
            assert "prepare" in stub.commands() and "collect" in stub.commands()
            # From now on the listing carries the engine's own capability API, read through it.
            assert engines(client)[LENA]["engine_capability_api"] == "1.1.0"
        assert store.get_run_manifest(manifest["run_id"]).engine_backend is LENA


def test_a_gateway_whose_engine_service_is_not_there_refuses_the_job_and_runs_it_on_nothing(
    tmp_path: Path, store: SqliteArtifactStore
) -> None:
    nowhere = tmp_path / "nowhere"
    with gateway_of(
        store, lena_config=LenaBackendConfig.service(nowhere / "e.sock", nowhere)
    ) as client:
        offered = engines(client)
        assert offered[LENA]["available"] is False
        assert offered[LENA]["reason"] == "engine_service_unreachable"

        refused = client.post("/api/v1/jobs", json=submission())

        assert refused.status_code == 503, refused.text
        assert refused.json()["error_code"] == "ENGINE_UNAVAILABLE"
        assert store.list_runs() == []


# --------------------------------------------------------------------------
# From the command line to the gateway: a process of its own
# --------------------------------------------------------------------------


class ServedGateway:
    """``wsim gateway serve`` told where the engine service is, running as a child process."""

    def __init__(self, store_root: Path, rig: ServiceRig) -> None:
        self.log: list[str] = []
        self.url = ""
        self.cert_path: Path | None = None
        self._process = subprocess.Popen(  # noqa: SIM115  (its pipes end with __exit__)
            [
                console_script(),
                "gateway",
                "serve",
                "--port",
                "0",  # any free port: the address is read back from the server's own log
                "--store-root",
                str(store_root),
                "--log-level",
                "info",
                "--lena-socket",
                str(rig.socket),
                "--lena-work-dir",
                str(rig.work_dir),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        lines: queue.Queue[str] = queue.Queue()
        stdout = cast(TextIO, self._process.stdout)

        def pump() -> None:
            for line in stdout:
                lines.put(line)

        threading.Thread(target=pump, daemon=True).start()
        try:
            self._wait_until_serving(lines)
        except BaseException:
            self.__exit__()  # a gateway that did not start is still a process to end
            raise

    def _wait_until_serving(self, lines: queue.Queue[str]) -> None:
        """Read the gateway's own log until it says where it serves."""
        deadline = time.monotonic() + STARTUP_TIMEOUT_S
        while not self.url:
            try:
                line = lines.get(timeout=max(deadline - time.monotonic(), 0.0))
            except queue.Empty as error:
                raise AssertionError("the gateway did not start: " + "".join(self.log)) from error
            self.log.append(line)
            if line.startswith("TLS certificate: "):
                self.cert_path = Path(line.split("TLS certificate: ", 1)[1].strip())
            if "Uvicorn running on " in line:
                self.url = line.split("Uvicorn running on ", 1)[1].split(" ", 1)[0].strip()

    def __enter__(self) -> ServedGateway:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._process.terminate()
        try:
            self._process.wait(timeout=60.0)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait(timeout=10.0)


def test_a_gateway_served_from_the_command_line_with_the_engine_service_offers_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway's whole side, as it is deployed: the command line names the engine service,
    the gateway that starts from it lists the engine as available, and nothing was configured
    anywhere but on that command line."""
    with engine_service_of(tmp_path, monkeypatch) as (rig, _):
        store_root = tmp_path / "authority"
        with SqliteArtifactStore(store_root) as store:  # shut before the gateway opens it
            token = make_access_token(store, make_user(store, username="admin", admin=True))
        with ServedGateway(store_root, rig) as gateway:
            assert gateway.url.startswith("https://127.0.0.1:")
            assert gateway.cert_path is not None  # printed before the gateway served
            with httpx.Client(
                base_url=gateway.url,
                verify=ssl.create_default_context(cafile=str(gateway.cert_path)),
                headers={"Authorization": f"Bearer {token}"},
                timeout=60.0,
            ) as client:
                health = client.get("/api/v1/health")
                offered = engines(client)

        assert health.status_code == 200, health.text
        assert offered[LENA]["available"] is True
        assert offered[LENA]["reason"] == "available"
