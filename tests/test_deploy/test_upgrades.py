"""Upgrades, copies of the store, and the health of the platform (ADR-0016: restarts and upgrades).

The installer is run against the stubs of ``test_install.py``: what it would ask of ``kubectl``
and ``docker`` is only recorded, and what a command reads is kept. The store of the repository
stands in for the platform's store where a program runs in the gateway's container for real.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import uvicorn

from wsim.gateway import create_gateway_app, ensure_certificate
from wsim.gateway.identity import bootstrap_administrator
from wsim.store import SqliteArtifactStore

from . import test_install as installer_tests

IN_NAMESPACE = installer_tests.IN_NAMESPACE
COPY_POD = installer_tests.COPY_POD
TAR_STREAM = installer_tests.TAR_STREAM
GIVEN_PASSWORD = installer_tests.GIVEN_PASSWORD
Installer = installer_tests.Installer
Run = installer_tests.Run
STORE_PROGRAM = installer_tests.STORE_PROGRAM


def kubectl_calls(rig: Installer, since: int) -> list[list[str]]:
    return [call for call in rig.calls()[since:] if call[0] == "kubectl"]


def docker_calls(rig: Installer, since: int) -> list[list[str]]:
    return [call for call in rig.calls()[since:] if call[0] == "docker"]


def position(calls: list[list[str]], *words: str) -> int:
    """Where the first call that carries each of ``words`` is among ``calls``."""
    found = [index for index, call in enumerate(calls) if all(word in call for word in words)]
    assert found, f"no call carries {words}: {calls}"
    return found[0]


def copy_made_by(run: Run) -> Path:
    """The archive a run says it made, from its line about a copy of the store."""
    return Path(run.text.split("数据目录的副本：", 1)[1].splitlines()[0])


def write_back_command(call: list[str]) -> str:
    """The shell command a call that writes a copy back into the store runs."""
    return call[call.index("-c") + 1]


def compose_file(rig: Installer) -> list[str]:
    return ["compose", "-f", str(rig.output / "compose.yaml")]


def installed_then_upgraded(rig: Installer) -> tuple[Path, Path]:
    """Install 1.0 on the cluster, then upgrade to 1.1: the settings of the upgrade, and the copy
    the upgrade made before the new version started."""
    installer_tests.server_with_a_gpu(rig)
    assert (
        rig.install(
            "install",
            settings=installer_tests.write_settings(rig, IMAGE_GPU="wsim-gateway:gpu-1.0"),
        ).status
        == 0
    )
    installer_tests.answer_the_cluster(rig, administrator_exists=True)
    installer_tests.answer_the_store_copy(rig)
    settings = installer_tests.write_settings(rig, IMAGE_GPU="wsim-gateway:gpu-1.1")
    upgrade = rig.install("upgrade", settings=settings)
    assert upgrade.status == 0, upgrade.text
    copy = copy_made_by(upgrade)
    copy.write_text("the store before the upgrade\n", encoding="utf-8")
    assert installer_tests.record(rig.output / "install.record")["UPGRADE_COPY"] == str(copy)
    return settings, copy


def compose_installed(rig: Installer) -> list[str]:
    """Install under Docker Compose, and answer what stopping and starting the gateway's service.
    How Compose then answers for its container is left to the test."""
    installer_tests.server_with_compose(rig)
    compose = compose_file(rig)
    settings = installer_tests.write_settings(rig)
    assert rig.install("install", settings=settings, password=GIVEN_PASSWORD).status == 0
    rig.stub("docker", [*compose, "stop"], "")
    rig.stub("docker", [*compose, "start"], "")
    return compose


def next_step(run: Run) -> str:
    """What a run that failed told the owner to do next."""
    return run.text.split("下一步：", 1)[1]


# ---------------------------------------------------------------------------
# A rollback
# ---------------------------------------------------------------------------


def test_a_rollback_starts_the_previous_images_on_the_copy_of_the_upgrade_and_keeps_the_newer_store(
    tmp_path: Path,
) -> None:
    # The store the newer version wrote is copied first and kept; then the copy made before the
    # upgrade is written back into the store; then the previous image is applied. No record is
    # lost: both copies stay in the directory of the copies.
    rig = Installer(tmp_path)
    settings, upgrade_copy = installed_then_upgraded(rig)
    before, fed_before = len(rig.calls()), len(rig.fed())

    rollback = rig.install("rollback", settings=settings)

    assert rollback.status == 0, rollback.text
    kept = copy_made_by(rollback)
    assert kept != upgrade_copy and kept.parent == upgrade_copy.parent
    assert kept.read_text(encoding="utf-8") == f"{TAR_STREAM}\n"
    asked = kubectl_calls(rig, before)
    copied = position(asked, "exec", COPY_POD, "tar")
    written_back = position(asked, "exec", "-i", COPY_POD, "sh")
    applied = position(asked, "apply")
    assert copied < written_back < applied, [call[1:] for call in asked]
    # The pod that writes the store back mounts the claim and is given the copy of the upgrade
    # through its input, alone; it replaces what the store holds by what the copy holds.
    # The copy of the upgrade is given to the pod twice: to be read through, then to be written
    # back into the store.
    written = [call for call in rig.fed()[fed_before:] if COPY_POD in call]
    assert [call[-1] for call in written] == 2 * ["the store before the upgrade"], written
    command = write_back_command(asked[written_back])
    assert command.startswith("find /var/lib/wsim -mindepth 1 -delete"), command
    assert "tar -xf - -C /var/lib/wsim" in command, command
    # The pod that copies and writes runs the image that was running, the newer one: it is on the
    # node, because the gateway ran it.
    for call in installer_tests.calls_matching(asked, "kubectl", *IN_NAMESPACE, "run"):
        assert call[call.index("--image") + 1] == "wsim-gateway:gpu-1.1", call
    # The previous image is what runs now, and nothing is left to roll back to.
    objects = installer_tests.documents(rig.output / "kubernetes.yaml")
    assert installer_tests.gateway_pod(objects)["containers"][0]["image"] == "wsim-gateway:gpu-1.0"
    installation = installer_tests.record(rig.output / "install.record")
    assert installation["IMAGE"] == "wsim-gateway:gpu-1.0"
    assert installation["PREVIOUS_IMAGE"] == ""
    assert installation["UPGRADE_COPY"] == ""
    assert installation["ROLLBACK_COPY"] == str(kept)
    assert installation["INSTALLED"] == "yes"
    assert "管理员口令" not in rollback.text and GIVEN_PASSWORD not in rollback.text


def test_a_rollback_names_the_copy_of_the_newer_store_when_the_old_one_cannot_be_written_back(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    settings, _ = installed_then_upgraded(rig)
    rig.stub(
        "kubectl",
        [*IN_NAMESPACE, "exec", "-i", COPY_POD, "--", "sh"],
        "",
        error="tar: unexpected end of file",
        status=1,
    )
    before = len(rig.calls())

    rollback = rig.install("rollback", settings=settings)

    assert rollback.status != 0
    kept = copy_made_by(rollback)
    assert kept.exists(), "the store the newer version wrote was not kept"
    assert "恢复数据目录" in rollback.text and "unexpected end of file" in rollback.text
    # The gateway stays stopped, and the owner is told where the newer store is kept and how to
    # bring it back.
    assert "网关已经停止" in rollback.text
    assert str(kept) in rollback.text.split("下一步：", 1)[1]
    assert not [call for call in kubectl_calls(rig, before) if "apply" in call]


def test_a_rollback_whose_copy_of_the_upgrade_cannot_be_read_keeps_the_newer_store_and_names_it(
    tmp_path: Path,
) -> None:
    # The copy of the upgrade is read through before anything is removed from the store. One that
    # cannot be read stops the rollback there: the newer store, kept a moment before, is named,
    # and nothing is written into the store.
    rig = Installer(tmp_path)
    settings, upgrade_copy = installed_then_upgraded(rig)
    rig.stub(
        "kubectl",
        [*IN_NAMESPACE, "exec", "-i", COPY_POD, "--", "tar", "-tf", "-"],
        "",
        error="tar: Unexpected EOF in archive",
        status=2,
    )
    before = len(rig.calls())

    rollback = rig.install("rollback", settings=settings)

    assert rollback.status != 0
    kept = copy_made_by(rollback)
    assert kept.exists() and kept.read_text(encoding="utf-8") == f"{TAR_STREAM}\n"
    assert str(upgrade_copy) in rollback.text and "数据目录没有改动" in rollback.text
    told = next_step(rollback)
    assert str(kept) in told and "--replicas=1" in told, told
    asked = kubectl_calls(rig, before)
    assert not [call for call in asked if "-c" in call or "apply" in call], asked


def test_a_rollback_without_a_copy_made_before_an_upgrade_changes_nothing(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    installer_tests.server_with_a_gpu(rig)
    settings = installer_tests.write_settings(rig)
    assert rig.install("install", settings=settings).status == 0
    before = len(rig.changing_calls())

    rollback = rig.install("rollback", settings=settings)

    assert rollback.status != 0
    assert "回退" in rollback.text and "升级" in rollback.text.split("下一步：", 1)[1]
    assert len(rig.changing_calls()) == before


def test_a_rollback_whose_copy_of_the_upgrade_is_gone_changes_nothing(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    settings, upgrade_copy = installed_then_upgraded(rig)
    upgrade_copy.unlink()
    before = len(rig.changing_calls())

    rollback = rig.install("rollback", settings=settings)

    assert rollback.status != 0
    assert str(upgrade_copy) in rollback.text
    assert len(rig.changing_calls()) == before


def test_a_rollback_under_docker_compose_writes_the_copy_back_as_the_gateways_user(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    installer_tests.server_with_compose(rig)
    compose = compose_file(rig)
    settings = installer_tests.write_settings(rig)
    assert rig.install("install", settings=settings, password=GIVEN_PASSWORD).status == 0
    rig.stub("docker", [*compose, "stop"], "")
    rig.stub("docker", [*compose, "start"], "")
    rig.stub("docker", ["run"], TAR_STREAM)
    rig.stub(
        "docker",
        [*compose, "exec", "-T", "gateway", "wsim", "gateway", "create-administrator"],
        "",
        status=1,
        error=installer_tests.ADMINISTRATOR_EXISTS,
    )
    upgrade = rig.install("upgrade", settings=settings, password=GIVEN_PASSWORD)
    assert upgrade.status == 0, upgrade.text
    copy = copy_made_by(upgrade)
    copy.write_text("the store before the upgrade\n", encoding="utf-8")
    before, fed_before = len(rig.calls()), len(rig.fed())

    rollback = rig.install("rollback", settings=settings, password=GIVEN_PASSWORD)

    assert rollback.status == 0, rollback.text
    assert copy_made_by(rollback).read_text(encoding="utf-8") == f"{TAR_STREAM}\n"
    written = [call for call in rig.fed()[fed_before:] if call[0] == "docker" and "run" in call]
    assert [call[-1] for call in written] == 2 * ["the store before the upgrade"], written
    asked = docker_calls(rig, before)
    command = asked[position(asked, "run", "--entrypoint", "sh")]
    assert command[:5] == ["docker", "run", "--rm", "-i", "--user"]
    assert "root" in command and "wsim-store:/var/lib/wsim" in command
    # The files written back belong to the gateway's user, who is 10001 in the image.
    assert "chown -R 10001:10001 /var/lib/wsim" in write_back_command(command)
    assert installer_tests.record(rig.output / "install.record")["IMAGE"] == "wsim-gateway:gpu"


def test_a_rollback_asks_for_neither_the_registry_nor_the_image_archives_of_the_settings(
    tmp_path: Path,
) -> None:
    # The images a rollback starts are those the record names, which are on the nodes because
    # they ran there. The settings it is run with may still name a registry, one that cannot be
    # reached now, and a directory of image archives that is gone: neither is asked for, and
    # nothing is pulled, pushed or imported.
    rig = Installer(tmp_path)
    _, _ = installed_then_upgraded(rig)
    settings = installer_tests.write_settings(
        rig,
        IMAGE_GPU="wsim-gateway:gpu-1.1",
        REGISTRY="registry.internal:5000",
        IMAGE_ARCHIVES="/no/such/directory",
    )
    # How the precheck probes a registry: a HEAD request that cannot connect.
    rig.stub(
        "curl",
        [
            "-sS",
            "-I",
            "-o",
            "/dev/null",
            "-m",
            "5",
            "-w",
            "%{http_code}",
            "https://registry.internal:5000/v2/",
        ],
        "",
        status=7,
        error="curl: (7) Failed to connect to registry.internal port 5000",
    )
    before = len(rig.calls())

    rollback = rig.install("rollback", settings=settings)

    assert rollback.status == 0, rollback.text
    assert installer_tests.record(rig.output / "install.record")["IMAGE"] == "wsim-gateway:gpu-1.0"
    asked = rig.calls()[before:]
    assert installer_tests.imports_into_nodes(asked) == [], asked
    assert not [call for call in asked if "push" in call or "pull" in call], asked


# ---------------------------------------------------------------------------
# Restoring a copy
# ---------------------------------------------------------------------------


def test_a_copy_is_brought_back_on_the_cluster_with_the_gateway_stopped_and_started_again(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    installer_tests.server_with_a_gpu(rig)
    assert rig.install("install", settings=installer_tests.write_settings(rig)).status == 0
    installer_tests.answer_the_store_copy(rig)
    archive = tmp_path / "an-older-copy.tar"
    archive.write_text("an older store\n", encoding="utf-8")
    before, fed_before = len(rig.calls()), len(rig.fed())

    restored = rig.install("restore", str(archive))

    assert restored.status == 0, restored.text
    asked = kubectl_calls(rig, before)
    stopped = position(asked, "scale", "--replicas=0")
    written_back = position(asked, "exec", "-i", COPY_POD)
    started = position(asked, "scale", "--replicas=1")
    assert stopped < written_back < started, [call[1:] for call in asked]
    # The copy is given to the pod twice: to be read through, then to be written back.
    written = rig.fed()[fed_before:]
    assert [call[-1] for call in written] == 2 * ["an older store"], written
    assert written[0][:7] == ["kubectl", "-n", "wsim", "exec", "-i", COPY_POD, "--"]
    # The pod that writes the store back runs the image that is installed, which is on the node.
    assert asked[position(asked, "run", "--image")].count("wsim-gateway:gpu") == 1
    # What the installer installed is unchanged: its record still says a platform is installed.
    assert installer_tests.record(rig.output / "install.record")["INSTALLED"] == "yes"
    assert str(archive) in restored.text


def test_a_copy_is_brought_back_under_docker_compose(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    installer_tests.server_with_compose(rig)
    compose = compose_file(rig)
    settings = installer_tests.write_settings(rig)
    assert rig.install("install", settings=settings, password=GIVEN_PASSWORD).status == 0
    rig.stub("docker", [*compose, "stop"], "")
    rig.stub("docker", [*compose, "start"], "")
    rig.stub("docker", [*compose, "ps"], "wsim-gateway   running   0.0.0.0:8443   healthy")
    archive = tmp_path / "a-copy.tar"
    archive.write_text("a store\n", encoding="utf-8")
    before, fed_before = len(rig.calls()), len(rig.fed())

    restored = rig.install("restore", str(archive))

    assert restored.status == 0, restored.text
    asked = docker_calls(rig, before)
    stopped = position(asked, "stop", "gateway")
    written_back = position(asked, "run", "--entrypoint", "sh")
    started = position(asked, "start", "gateway")
    assert stopped < written_back < started, asked
    # The copy is read through by a container, then written back by another.
    assert [call[-1] for call in rig.fed()[fed_before:]] == 2 * ["a store"]
    assert "chown -R 10001:10001 /var/lib/wsim" in write_back_command(asked[written_back])


def test_a_copy_that_is_not_there_is_not_restored_and_nothing_is_changed(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    installer_tests.server_with_a_gpu(rig)
    assert rig.install("install", settings=installer_tests.write_settings(rig)).status == 0
    before = len(rig.changing_calls())

    restored = rig.install("restore", str(tmp_path / "nowhere.tar"))

    assert restored.status != 0
    assert "nowhere.tar" in restored.text
    assert len(rig.changing_calls()) == before


def test_a_copy_that_cannot_be_read_to_its_end_is_not_written_into_the_store(
    tmp_path: Path,
) -> None:
    # The copy is read through in the pod before anything is removed from the store. One that was
    # cut off, or damaged, is found there: the store is left as it was, the gateway stays stopped,
    # and the owner is told both, and how to start the gateway again.
    rig = Installer(tmp_path)
    installer_tests.server_with_a_gpu(rig)
    assert rig.install("install", settings=installer_tests.write_settings(rig)).status == 0
    installer_tests.answer_the_store_copy(rig)
    rig.stub(
        "kubectl",
        [*IN_NAMESPACE, "exec", "-i", COPY_POD, "--", "tar", "-tf", "-"],
        "",
        error="tar: Unexpected EOF in archive",
        status=2,
    )
    archive = tmp_path / "a-cut-off-copy.tar"
    archive.write_text("a copy that was cut off\n", encoding="utf-8")
    before = len(rig.calls())

    restored = rig.install("restore", str(archive))

    assert restored.status != 0
    assert "Unexpected EOF" in restored.text, restored.text
    assert "数据目录没有改动" in restored.text and "网关已经停止" in restored.text, restored.text
    assert "--replicas=1" in next_step(restored)
    asked = kubectl_calls(rig, before)
    # The copy is read through once the gateway is gone and the pod mounts the claim; the gateway
    # is not started again by the installer, which leaves that to the owner.
    read_through = position(asked, "exec", "-i", COPY_POD, "--", "tar", "-tf")
    assert position(asked, "scale", "--replicas=0") < read_through, [call[1:] for call in asked]
    assert not [call for call in asked if "--replicas=1" in call], asked
    # The copy was given to the pod to be read through, and nothing was given the command that
    # empties the store.
    assert rig.fed()[-1][-1] == "a copy that was cut off"
    assert not [call for call in asked if "-c" in call], [call[1:] for call in asked]


def test_a_copy_that_cannot_be_read_to_its_end_is_found_before_the_gateway_stops_under_compose(
    tmp_path: Path,
) -> None:
    # Under Docker Compose the copy is read through by a container of the gateway's image that
    # mounts nothing: that can be done while the gateway still runs, so a damaged copy is found
    # with the platform still in service.
    rig = Installer(tmp_path)
    compose_installed(rig)
    rig.stub(
        "docker",
        ["run", "--rm", "-i", "--network", "none", "--entrypoint", "tar"],
        "",
        error="tar: Unexpected EOF in archive",
        status=2,
    )
    archive = tmp_path / "a-cut-off-copy.tar"
    archive.write_text("a copy that was cut off\n", encoding="utf-8")
    before = len(rig.calls())

    restored = rig.install("restore", str(archive))

    assert restored.status != 0
    assert "Unexpected EOF" in restored.text, restored.text
    assert "数据目录没有改动" in restored.text and "网关仍在运行" in restored.text, restored.text
    asked = docker_calls(rig, before)
    assert not [call for call in asked if "stop" in call or "start" in call], asked
    # Nothing mounted the store.
    assert not [call for call in asked if "wsim-store:" in call], asked


def test_a_restore_under_docker_compose_waits_until_the_gateway_is_healthy(tmp_path: Path) -> None:
    # docker compose start returns once the container is started, before its health check has
    # passed, and Compose says of the container for a while that it is starting. The installer asks
    # Compose again until it says the container is healthy, and only then judges it.
    rig = Installer(tmp_path)
    compose = compose_installed(rig)
    rig.stub(
        "docker",
        [*compose, "ps"],
        "wsim-gateway  wsim-gateway:gpu  Up 2 seconds (health: starting)",
        again="wsim-gateway  wsim-gateway:gpu  Up 40 seconds (healthy)",
    )
    installer_tests.sleeping_answers_at_once(rig)
    archive = tmp_path / "a-copy.tar"
    archive.write_text("a store\n", encoding="utf-8")
    before = len(rig.calls())

    restored = rig.install("restore", str(archive))

    assert restored.status == 0, restored.text
    asked = docker_calls(rig, before)
    assert len([call for call in asked if "ps" in call]) == 2, asked
    assert position(asked, "start", "gateway") < position(asked, "ps"), asked


def test_a_restore_under_docker_compose_whose_gateway_keeps_starting_says_so(
    tmp_path: Path,
) -> None:
    # A container that is still starting after the installer's last ask is not healthy: the
    # restore stops there, and says how to look at why the gateway does not run.
    rig = Installer(tmp_path)
    compose = compose_installed(rig)
    rig.stub(
        "docker",
        [*compose, "ps"],
        "wsim-gateway  wsim-gateway:gpu  Up 2 seconds (health: starting)",
    )
    installer_tests.sleeping_answers_at_once(rig)
    archive = tmp_path / "a-copy.tar"
    archive.write_text("a store\n", encoding="utf-8")

    restored = rig.install("restore", str(archive))

    assert restored.status != 0
    assert "网关的容器没有在正常运行" in restored.text, restored.text
    assert "logs" in next_step(restored)


def test_a_restore_under_docker_compose_whose_gateway_keeps_restarting_is_not_waited_for(
    tmp_path: Path,
) -> None:
    # Compose's "Restarting" for a container that keeps exiting holds "starting" within it. It is
    # not a container still coming up: the installer does not wait for it.
    rig = Installer(tmp_path)
    compose = compose_installed(rig)
    rig.stub("docker", [*compose, "ps"], "wsim-gateway  wsim-gateway:gpu  Restarting (1)")
    before = len(rig.calls())
    archive = tmp_path / "a-copy.tar"
    archive.write_text("a store\n", encoding="utf-8")

    restored = rig.install("restore", str(archive))

    assert restored.status != 0
    assert "网关的容器没有在正常运行" in restored.text, restored.text
    assert not [call for call in rig.calls()[before:] if call[0] == "sleep"]


# ---------------------------------------------------------------------------
# The gateway that does not start over the store written back
# ---------------------------------------------------------------------------

#: What the gateway writes in its log when it refuses a store a newer version wrote: the first
#: word is its error code, as the command line of the platform reports an error.
REFUSED_NEWER_STORE = (
    "STORE_WRITTEN_BY_NEWER_VERSION: the store at /var/lib/wsim was written by wsim 1.2.0, which"
    " is newer than this version (1.1.0); it is not opened, so that nothing of what that version"
    " wrote is lost"
)


def test_a_gateway_that_refuses_the_copy_as_written_by_a_newer_version_is_named_as_that(
    tmp_path: Path,
) -> None:
    # After a copy is written back, a gateway that does not start over it leaves the reason in
    # its log. The installer reads the log and says the reason it finds there, in place of the
    # list of everything it might have been.
    rig = Installer(tmp_path)
    installer_tests.server_with_a_gpu(rig)
    assert rig.install("install", settings=installer_tests.write_settings(rig)).status == 0
    installer_tests.answer_the_store_copy(rig)
    rig.stub(
        "kubectl",
        [*IN_NAMESPACE, "rollout", "status"],
        "",
        error="error: timed out waiting for the condition",
        status=1,
    )
    rig.stub(
        "kubectl",
        [*IN_NAMESPACE, "get", "pods"],
        "NAME                       READY   STATUS             RESTARTS      AGE\n"
        "wsim-gateway-7d9f6c-abcde   0/1     CrashLoopBackOff   5 (2m ago)   6m",
    )
    rig.stub("kubectl", [*IN_NAMESPACE, "logs"], REFUSED_NEWER_STORE)
    archive = tmp_path / "a-copy-a-newer-version-wrote.tar"
    archive.write_text("a store a newer version wrote\n", encoding="utf-8")

    restored = rig.install("restore", str(archive))

    assert restored.status != 0
    assert "wsim 1.2.0" in restored.text, restored.text
    assert "数据目录" in restored.text and "更新的版本" in restored.text, restored.text
    told = next_step(restored)
    assert "restore" in told and "upgrade" in told, told


def test_a_gateway_under_docker_compose_that_refuses_a_newer_copy_is_named_as_that(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    compose = compose_installed(rig)
    rig.stub("docker", [*compose, "ps"], "wsim-gateway  wsim-gateway:gpu  Exited with code 1")
    rig.stub("docker", [*compose, "logs"], f"gateway-1  | {REFUSED_NEWER_STORE}")
    archive = tmp_path / "a-copy-a-newer-version-wrote.tar"
    archive.write_text("a store a newer version wrote\n", encoding="utf-8")

    restored = rig.install("restore", str(archive))

    assert restored.status != 0
    assert "wsim 1.2.0" in restored.text, restored.text
    told = next_step(restored)
    assert "restore" in told and "upgrade" in told, told


# ---------------------------------------------------------------------------
# A copy is never made, nor written back, while the gateway has the store open
# ---------------------------------------------------------------------------


def test_a_backup_is_refused_when_the_gateway_cannot_be_stopped(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    installer_tests.server_with_a_gpu(rig)
    assert rig.install("install", settings=installer_tests.write_settings(rig)).status == 0
    installer_tests.answer_the_store_copy(rig)
    rig.stub(
        "kubectl", [*IN_NAMESPACE, "scale"], "", error="Error from server: Forbidden", status=1
    )

    backup = rig.install("backup")

    assert backup.status != 0
    assert "复制数据目录" in backup.text and "Forbidden" in backup.text
    # Nothing read the store: the gateway may still have it open.
    assert not [call for call in kubectl_calls(rig, 0) if COPY_POD in call]
    backups = rig.output / "backups"
    assert not backups.exists() or list(backups.iterdir()) == []


def test_a_backup_is_refused_when_the_gateways_pod_did_not_stop_in_time(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    installer_tests.server_with_a_gpu(rig)
    assert rig.install("install", settings=installer_tests.write_settings(rig)).status == 0
    installer_tests.answer_the_store_copy(rig)
    rig.stub(
        "kubectl",
        [*IN_NAMESPACE, "wait"],
        "",
        error="error: timed out waiting for the condition",
        status=1,
    )

    backup = rig.install("backup")

    assert backup.status != 0, backup.text
    assert "复制数据目录" in backup.text and "timed out" in backup.text
    assert not [call for call in kubectl_calls(rig, 0) if COPY_POD in call]


def test_a_restore_is_refused_when_the_gateway_cannot_be_stopped(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    installer_tests.server_with_a_gpu(rig)
    assert rig.install("install", settings=installer_tests.write_settings(rig)).status == 0
    archive = tmp_path / "a-copy.tar"
    archive.write_text("a store\n", encoding="utf-8")
    rig.stub(
        "kubectl", [*IN_NAMESPACE, "scale"], "", error="Error from server: Forbidden", status=1
    )

    restored = rig.install("restore", str(archive))

    assert restored.status != 0
    assert not [call for call in kubectl_calls(rig, 0) if COPY_POD in call]


# ---------------------------------------------------------------------------
# The self-check
# ---------------------------------------------------------------------------


def serving_gateway(store: SqliteArtifactStore, port: int, tls_dir: Path) -> uvicorn.Server:
    """A gateway of this repository over ``store``, served over TLS on ``port`` in a thread, with
    a certificate of its own under ``tls_dir``: the gateway serves HTTPS only."""
    certificate, key = ensure_certificate(tls_dir, names=())
    gateway = uvicorn.Server(
        uvicorn.Config(
            create_gateway_app(store),
            host="127.0.0.1",
            port=port,
            ssl_certfile=str(certificate),
            ssl_keyfile=str(key),
            log_level="warning",
        )
    )
    threading.Thread(target=gateway.run, daemon=True).start()
    deadline = time.monotonic() + 60
    while not gateway.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert gateway.started, "the gateway did not start serving"
    return gateway


def test_a_selfcheck_asks_the_gateway_to_answer_and_opens_the_store(tmp_path: Path) -> None:
    # The program the installer runs in the gateway's container reaches the gateway where the
    # gateway's own probe does, and opens the store's database read-only beside the gateway. A
    # gateway of this repository and a store of this repository stand in for the platform's.
    rig = Installer(tmp_path)
    installer_tests.server_without_a_gpu(rig)
    port = installer_tests.free_port()
    store_root = tmp_path / "store"
    with SqliteArtifactStore(store_root) as store:
        bootstrap_administrator(store, "admin", GIVEN_PASSWORD)
        gateway = serving_gateway(store, port, tmp_path / "tls")
        try:
            installed = rig.install(
                "install",
                settings=installer_tests.write_settings(rig, PORT=str(port)),
                password=GIVEN_PASSWORD,
                python=sys.executable,
                paths={
                    "/srv/examples/presets": str(installer_tests.BUNDLES),
                    # The certificate the gateway made for itself is the one the program that
                    # registers the bundles is told to trust.
                    "/var/lib/wsim/tls/cert.pem": str(tmp_path / "tls" / "cert.pem"),
                },
            )
            assert installed.status == 0, installed.text
            check = rig.install(
                "selfcheck", python=sys.executable, paths={"/var/lib/wsim": str(store_root)}
            )
        finally:
            gateway.should_exit = True

    assert check.status == 0, check.text
    assert "平台运行正常" in check.text
    # The gateway's health route wants a signed-in user: refused, it still answers.
    assert "HTTP 401" in check.text
    assert "written by wsim" in check.text
    # The variant without the GPU stack expects no GPU: nothing is asked about one.
    assert not installer_tests.running(rig.calls(), installer_tests.GPU_PROGRAM)


def test_a_selfcheck_names_a_gateway_that_does_not_answer(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    installer_tests.server_without_a_gpu(rig)
    port = installer_tests.free_port()
    settings = installer_tests.write_settings(rig, PORT=str(port))
    assert rig.install("install", settings=settings).status == 0
    store_root = tmp_path / "store"
    with SqliteArtifactStore(store_root):
        pass

    check = rig.install(
        "selfcheck", python=sys.executable, paths={"/var/lib/wsim": str(store_root)}
    )

    assert check.status != 0
    assert "网关没有应答" in check.text
    assert "logs" in check.text.split("下一步：", 1)[1]


def test_a_selfcheck_names_a_store_that_does_not_open(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    installer_tests.server_without_a_gpu(rig)
    port = installer_tests.free_port()
    store_root = tmp_path / "store"
    with SqliteArtifactStore(store_root) as store:
        gateway = serving_gateway(store, port, tmp_path / "tls")
        try:
            settings = installer_tests.write_settings(rig, PORT=str(port))
            assert rig.install("install", settings=settings).status == 0
            # The directory mounted as the store holds no database.
            empty = tmp_path / "empty"
            empty.mkdir()
            check = rig.install(
                "selfcheck", python=sys.executable, paths={"/var/lib/wsim": str(empty)}
            )
        finally:
            gateway.should_exit = True

    assert check.status != 0
    assert "数据目录打不开" in check.text
    assert "restore" in check.text.split("下一步：", 1)[1]


def test_a_selfcheck_does_not_take_an_unhealthy_container_for_a_healthy_one(
    tmp_path: Path,
) -> None:
    # Compose's status for a container whose health check failed holds the word "healthy" too.
    rig = Installer(tmp_path)
    compose = compose_installed(rig)
    rig.stub("docker", [*compose, "ps"], "wsim-gateway  wsim-gateway:gpu  Up 1 minute (unhealthy)")
    before = len(rig.calls())

    check = rig.install("selfcheck")

    assert check.status != 0
    assert "网关的容器没有在正常运行" in check.text and "unhealthy" in check.text, check.text
    assert not installer_tests.running(rig.calls()[before:], installer_tests.STORE_PROGRAM)


def test_an_upgrade_and_a_rollback_are_refused_where_the_platform_was_not_installed(
    tmp_path: Path,
) -> None:
    # The store is copied, and written back, where the installation put it. When the cluster
    # cannot be reached and the installer would turn to Docker Compose instead, an upgrade would
    # copy a store that is not the platform's, and a rollback would write a copy into it. Both
    # are refused before anything is changed, and say which environment the record names.
    rig = Installer(tmp_path)
    settings, _ = installed_then_upgraded(rig)
    rig.stub(
        "kubectl",
        ["get", "--raw"],
        "",
        error="The connection to the server localhost:8080 was refused",
        status=1,
    )
    before = len(rig.changing_calls())

    for subcommand in ("upgrade", "rollback"):
        run = rig.install(subcommand, settings=settings)

        assert run.status != 0, run.text
        assert "Kubernetes 集群" in run.text and "Docker Compose" in run.text, run.text
        assert "TARGET=kubernetes" in run.text.split("下一步：", 1)[1], run.text
    assert len(rig.changing_calls()) == before
