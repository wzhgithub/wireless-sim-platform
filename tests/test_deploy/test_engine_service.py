"""The installer joins the gateway with the engine service (ADR-0016: the second engine as a
service, where it is installed).

The installer and the engine service were written in two worktrees and named things
differently: the gateway was told of the engine by an option ``wsim gateway serve`` does not
have, and the engine's container was started with the runner's arguments, for one run, at a
path the gateway did not mount. An installation with a second engine could not start.

Here what the installer writes for both is read by the definitions of both. The arguments of
the gateway are given to ``wsim gateway serve`` itself, which decides whether it accepts them;
those of the engine are given to the entry point of the engine's image, the supervisor, which
decides the same. Nothing is built, pulled or started: no image and no container. The installer
runs against the stubs of ``test_install.py``, and the two programs of this repository stand in
for the images that hold them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from wsim.engine_lena import LenaBackendConfig

from . import test_install as installer_tests

HERE = Path(__file__).parent
REPOSITORY = HERE.parents[1]
#: The engine service as the engine's image holds it, and the file that builds that image.
SUPERVISOR = REPOSITORY / "engine_lena" / "src" / "wsim_lena_supervisor.py"
ENGINE_DOCKERFILE = REPOSITORY / "deploy" / "Dockerfile.ns3-lena"
#: Where the gateway keeps its store inside its container, which the work directory is outside of.
STORE_DIRECTORY = "/var/lib/wsim"

Installer = installer_tests.Installer
write_settings = installer_tests.write_settings
documents = installer_tests.documents
object_named = installer_tests.object_named
gateway_pod = installer_tests.gateway_pod
calls_matching = installer_tests.calls_matching
GIVEN_PASSWORD = installer_tests.GIVEN_PASSWORD
ADMINISTRATOR_EXISTS = installer_tests.ADMINISTRATOR_EXISTS
TAR_STREAM = installer_tests.TAR_STREAM

ENGINE_IMAGE = f"wsim/ns3-lena:5.4@sha256:{'a1' * 32}"


class Written:
    """What one dry run of the installer wrote where the engine is installed: how the gateway
    and the engine are each started on the cluster and under Docker Compose, and where each
    mounts the work directory."""

    def __init__(self, rig: Installer) -> None:
        objects = documents(rig.output / "kubernetes.yaml")
        settings = next(document["data"] for document in objects if document["kind"] == "ConfigMap")
        gateway = gateway_pod(objects)["containers"][0]
        #: The arguments of the gateway's container, with the settings of the ConfigMap in place
        #: of their names, as the gateway reads them when it starts.
        self.gateway_on_the_cluster: list[str] = [
            re.sub(r"\$\((\w+)\)", lambda named: settings[named.group(1)], argument)
            for argument in gateway["args"]
        ]
        self.gateway_mounts_on_the_cluster: dict[str, str] = {
            mount["name"]: mount["mountPath"] for mount in gateway["volumeMounts"]
        }
        engine = object_named(objects, "Deployment", "wsim-engine")["spec"]["template"]["spec"]
        self.engine_on_the_cluster: list[str] = engine["containers"][0]["args"]
        self.engine_mount_on_the_cluster: str = engine["containers"][0]["volumeMounts"][0][
            "mountPath"
        ]
        compose = yaml.safe_load((rig.output / "compose.yaml").read_text(encoding="utf-8"))
        self.gateway_under_compose: dict[str, Any] = compose["services"]["gateway"]
        self.engine_under_compose: dict[str, Any] = compose["services"]["engine"]

    @property
    def gateway(self) -> Iterator[tuple[str, list[str]]]:
        """How the gateway is started in each place, with the name of the place."""
        yield "on the cluster", self.gateway_on_the_cluster
        yield "under Docker Compose", self.gateway_under_compose["command"]

    @property
    def engine(self) -> Iterator[tuple[str, list[str]]]:
        """How the engine's container is started in each place, with the name of the place."""
        yield "on the cluster", self.engine_on_the_cluster
        yield "under Docker Compose", self.engine_under_compose["command"]


def value_of(arguments: list[str], option: str) -> str:
    """What follows ``option`` in ``arguments``."""
    return arguments[arguments.index(option) + 1]


def installed_with_the_engine(tmp_path: Path) -> Written:
    """A dry run of an installation with the engine on a server with a GPU: the objects and the
    Compose file it writes, and nothing changed."""
    rig = Installer(tmp_path)
    installer_tests.server_with_a_gpu(rig)
    run = rig.install(
        "install", "--dry-run", settings=write_settings(rig, ENGINE_IMAGE=ENGINE_IMAGE)
    )

    assert run.status == 0, run.text
    assert rig.changing_calls() == [], rig.changing_calls()
    return Written(rig)


# ---- The gateway ---------------------------------------------------------------------------
#
# ``wsim gateway serve`` is the gateway's own command definition: an option it does not have is
# refused when it starts, and an installation that gives it one has no gateway.


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """What ``serve`` hands the application it builds and the server that runs it, in place of
    building and serving: the command line is read by the gateway itself, and nothing listens."""
    seen: dict[str, Any] = {}

    def build(root: Any, **settings: Any) -> Any:
        seen["root"] = root
        seen.update(settings)
        return "the application"

    def serve(application: Any, **settings: Any) -> None:
        seen["served"] = application

    monkeypatch.setattr("wsim.cli.gateway.create_gateway_app", build)
    monkeypatch.setattr("wsim.cli.gateway.serve_gateway", serve)
    return seen


def serve_given(arguments: list[str], tmp_path: Path) -> Any:
    """``wsim gateway serve`` given ``arguments``, with a store and a place for its certificate of
    the test's in place of the image's: how the command ended, and what it wrote."""
    from wsim.cli.main import app

    after = arguments.index("serve") + 1
    return CliRunner().invoke(
        app,
        [
            *arguments[:after],
            "--store-root",
            str(tmp_path / "store"),
            "--tls-dir",
            str(tmp_path / "tls"),
            *arguments[after:],
        ],
    )


def test_the_gateway_is_started_as_wsim_gateway_serve_accepts_the_engine_service(
    tmp_path: Path, served: dict[str, Any]
) -> None:
    # The gateway reaches the engine service by two options given together, the socket file and
    # the work directory both mount (wsim/cli/gateway.py). The installer writes both, in each
    # place, and the gateway's own command line accepts them and builds the engine's settings
    # from them: it cannot be told of the engine by any other name.
    written = installed_with_the_engine(tmp_path)

    for place, arguments in written.gateway:
        served.clear()
        ended = serve_given(arguments, tmp_path)

        assert ended.exit_code == 0, f"{place}: {ended.output}"
        config = served["lena_config"]
        assert isinstance(config, LenaBackendConfig), f"{place}: {served}"
        assert config.mode == "service", place
        assert config.service_socket is not None and config.service_work_dir is not None, place


def test_an_option_the_gateway_does_not_have_is_refused_by_the_same_reading(
    tmp_path: Path, served: dict[str, Any]
) -> None:
    # The reading above tells an option the gateway does not know from one it does: this is
    # what an installer that names the engine as the gateway does not expect would do.
    written = installed_with_the_engine(tmp_path)
    arguments = [
        argument
        for argument in written.gateway_on_the_cluster
        if argument not in {"--lena-socket", "--lena-work-dir"}
    ]
    socket = value_of(written.gateway_on_the_cluster, "--lena-socket")
    work_dir = value_of(written.gateway_on_the_cluster, "--lena-work-dir")

    for named in (
        ["--engine-work-dir", work_dir],
        ["--lena-socket", socket],
        ["--lena-work-dir", work_dir],
    ):
        served.clear()
        ended = serve_given([*arguments, *named], tmp_path)

        assert ended.exit_code != 0, named
        assert served == {}, named


# ---- The engine ----------------------------------------------------------------------------
#
# The entry point of the engine's image is the supervisor (engine_lena/src/wsim_lena_supervisor.py).
# Given `serve --work-dir <directory>` it is the engine service, and makes its socket file in that
# directory; given anything else it becomes the runner, for one run.


def the_supervisor() -> ModuleType:
    """The engine service read from its file and made a module of, as the engine's image copies
    it: a program of the standard library alone. Its source is compiled here and not imported,
    so that nothing is written beside the engine's sources."""
    module = ModuleType("wsim_lena_supervisor")
    module.__file__ = str(SUPERVISOR)
    exec(compile(SUPERVISOR.read_text(encoding="utf-8"), str(SUPERVISOR), "exec"), module.__dict__)
    return module


@contextmanager
def nothing_listens(module: ModuleType, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Path]]:
    """While this holds, the service the supervisor starts is a stand-in that records the work
    directory it is started on: nothing listens, no signal handler of this process is replaced,
    and a start that turns the entry point into the runner cannot run a program here."""
    directories: list[Path] = []
    socket_name: str = module.SOCKET_NAME

    class Service:
        def __init__(self, work_dir: Path, **settings: Any) -> None:
            self.work_dir = Path(work_dir)
            self.runner = settings["runner"]
            self.max_runs = settings["max_runs"]
            directories.append(self.work_dir)

        @property
        def socket_path(self) -> Path:
            return self.work_dir / socket_name

        def listen(self) -> None: ...

        def serve(self) -> None: ...

    def cannot_exec(*_: Any) -> None:
        raise OSError("no runner is installed on this machine")

    monkeypatch.setattr(module, "Supervisor", Service)
    monkeypatch.setattr(
        module, "signal", SimpleNamespace(SIGTERM=15, SIGINT=2, signal=lambda *_: None)
    )
    monkeypatch.setattr(module, "os", SimpleNamespace(execv=cannot_exec))
    yield directories


def started_on(arguments: list[str], monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The work directories the engine service is started on when its entry point is given
    ``arguments``; none when the entry point did not become the service."""
    module = the_supervisor()
    with nothing_listens(module, monkeypatch) as directories:
        module.main(arguments)
    return directories


def test_the_engine_is_started_as_the_supervisor_accepts_for_its_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The service takes the work directory by --work-dir, after the word serve that makes the
    # entry point the service (the form --serve --work-dir is the runner's, for one run).
    written = installed_with_the_engine(tmp_path)

    for place, arguments in written.engine:
        assert started_on(arguments, monkeypatch) == [Path(value_of(arguments, "--work-dir"))], (
            place
        )


def test_the_forms_that_are_not_the_service_s_do_not_start_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # What the installer wrote before: the runner's form, and the work directory without the
    # word that makes the entry point the service. Neither starts the service.
    for arguments in (["--serve", "--work-dir", "/var/lib/wsim-engine"], ["--work-dir", "/x"]):
        assert started_on(arguments, monkeypatch) == [], arguments


def test_the_engine_s_arguments_begin_with_the_word_its_image_s_entry_point_needs(
    tmp_path: Path,
) -> None:
    # The image starts the supervisor and nothing else: its entry point carries no argument, so
    # the word that makes it the service is the first one the installer writes.
    entrypoints = [
        json.loads(line.removeprefix("ENTRYPOINT "))
        for line in ENGINE_DOCKERFILE.read_text(encoding="utf-8").splitlines()
        if line.startswith("ENTRYPOINT ")
    ]

    assert len(entrypoints) == 1
    assert entrypoints[0][-1].endswith("wsim_lena_supervisor.py"), entrypoints
    assert "serve" not in entrypoints[0], entrypoints
    written = installed_with_the_engine(tmp_path)
    for place, arguments in written.engine:
        assert arguments[0] == "serve", place


# ---- One work directory, at one path, with the socket in it --------------------------------


def test_the_gateway_and_the_engine_mount_one_work_directory_at_one_path_where_the_socket_is(
    tmp_path: Path,
) -> None:
    # The gateway and the engine service exchange files through a work directory that both
    # mount, at the same path in both; the service's socket file is in it, and the gateway is
    # told of the engine by that socket and that directory. The path is outside the store, so
    # that no copy of the store carries the engine's work, and short enough for a socket file.
    written = installed_with_the_engine(tmp_path)
    module = the_supervisor()

    socket = value_of(written.gateway_on_the_cluster, "--lena-socket")
    work_dir = value_of(written.gateway_on_the_cluster, "--lena-work-dir")
    engine_dir = value_of(written.engine_on_the_cluster, "--work-dir")
    assert engine_dir == work_dir
    assert socket == f"{work_dir}/{module.SOCKET_NAME}"
    assert work_dir == written.gateway_mounts_on_the_cluster["engine-work"]
    assert work_dir == written.engine_mount_on_the_cluster
    assert set(written.gateway_mounts_on_the_cluster) == {"store", "engine-work"}
    assert not work_dir.startswith(f"{STORE_DIRECTORY}/"), work_dir
    assert len(socket.encode()) <= 104, socket  # the limit of a socket file's path

    gateway, engine = written.gateway_under_compose, written.engine_under_compose
    assert value_of(gateway["command"], "--lena-socket") == socket
    assert value_of(gateway["command"], "--lena-work-dir") == work_dir
    assert value_of(engine["command"], "--work-dir") == work_dir
    assert gateway["volumes"] == [f"wsim-store:{STORE_DIRECTORY}", f"wsim-engine-work:{work_dir}"]
    assert engine["volumes"] == [f"wsim-engine-work:{work_dir}"]


def test_under_compose_the_engine_runs_as_the_gateway_does_and_the_gateway_waits_for_it_to_start(
    tmp_path: Path,
) -> None:
    # Each must read what the other writes in the work directory, so the engine service runs as
    # the gateway's user. A new volume takes the ownership of the directory it is mounted over,
    # and it is the engine's image that has the work directory as that user's own, so the
    # gateway starts after the engine. The service writes only into the work directory, so its
    # container is locked down as it is on the cluster, and whether it answers is asked on its
    # socket, where no port is opened for it.
    written = installed_with_the_engine(tmp_path)
    engine, gateway = written.engine_under_compose, written.gateway_under_compose

    assert engine["user"] == "10001:10001"
    assert engine["read_only"] is True
    assert engine["cap_drop"] == ["ALL"]
    assert engine["security_opt"] == gateway["security_opt"] == ["no-new-privileges:true"]
    assert "privileged" not in engine
    assert engine["network_mode"] == "none" and "ports" not in engine
    assert gateway["depends_on"] == {"engine": {"condition": "service_started", "required": False}}
    health = engine["healthcheck"]["test"]
    assert (
        health[1:4] == ["python3", "-I", "-c"]
        and value_of(written.gateway_under_compose["command"], "--lena-socket") in health[-1]
    )


def test_without_the_engine_the_gateway_is_told_of_no_engine(tmp_path: Path) -> None:
    # Where the engine is not installed the gateway names none: a job that asks for it is
    # refused with ENGINE_UNAVAILABLE, and nothing of the engine is written.
    rig = Installer(tmp_path)
    installer_tests.server_with_a_gpu(rig)
    run = rig.install("install", "--dry-run", settings=write_settings(rig))

    assert run.status == 0, run.text
    objects = documents(rig.output / "kubernetes.yaml")
    gateway = gateway_pod(objects)["containers"][0]
    assert not {"--lena-socket", "--lena-work-dir"} & set(gateway["args"])
    assert [mount["name"] for mount in gateway["volumeMounts"]] == ["store"]
    assert not {document["metadata"]["name"] for document in objects} & {
        "wsim-engine",
        "wsim-engine-work",
    }
    compose = yaml.safe_load((rig.output / "compose.yaml").read_text(encoding="utf-8"))
    assert set(compose["services"]) == {"gateway"}
    assert set(compose["volumes"]) == {"wsim-store"}
    assert "depends_on" not in compose["services"]["gateway"]


def test_a_backup_under_docker_compose_with_the_engine_stops_and_starts_the_engine_by_its_name(
    tmp_path: Path,
) -> None:
    # Under Docker Compose the store is copied while the gateway's container is stopped, and
    # the engine's with it, which is started again with the gateway afterwards. Both are named
    # as the Compose file names their services.
    rig = Installer(tmp_path)
    installer_tests.server_with_compose(rig)
    settings = write_settings(rig, ENGINE_IMAGE=ENGINE_IMAGE)
    assert rig.install("install", settings=settings, password=GIVEN_PASSWORD).status == 0
    compose = ["compose", "-f", str(rig.output / "compose.yaml")]
    rig.stub("docker", [*compose, "stop"], "")
    rig.stub("docker", [*compose, "start"], "")
    rig.stub("docker", ["run"], TAR_STREAM)
    rig.stub(
        "docker",
        [*compose, "exec", "-T", "gateway", "wsim", "gateway", "create-administrator"],
        "",
        status=1,
        error=ADMINISTRATOR_EXISTS,
    )
    before = len(rig.calls())

    backup = rig.install("backup")

    assert backup.status == 0, backup.text
    asked = [
        call[len(compose) + 1 :]
        for call in calls_matching(rig.calls()[before:], "docker", *compose)
    ]
    assert ["stop", "gateway", "engine"] in asked, asked
    assert ["start", "gateway", "engine"] in asked, asked
