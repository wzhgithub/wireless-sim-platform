"""The installer of the deployment: ``deploy/install.sh`` installs, upgrades, backs up and checks.

The installer is run with a ``PATH`` that holds nothing but stubs, as the precheck's tests run
the precheck: the installer runs the precheck first and reads its report before it changes
anything. A stub records how it was called and, when it was given lines to read, what it read;
it prints the answer the test left for it. The system files the scripts read and write come
from a directory of the test's instead of the system's (``PRECHECK_SYSROOT``). Nothing here
reaches the network, a container runtime or a cluster, and no image is built or pulled: what the
installer would ask of ``kubectl`` and ``docker`` is only recorded.

The machines are the ones the decision names (ADR-0016): an x86_64 server with an RTX 5090 that
runs Kubernetes, the same server without a GPU, and one that has no Kubernetes and is installed
with Docker Compose.
"""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from . import test_precheck as precheck

HERE = Path(__file__).parent
REPOSITORY = HERE.parents[1]
DEPLOY = REPOSITORY / "deploy"
INSTALLER = DEPLOY / "install.sh"
EXAMPLE = DEPLOY / "install.settings.example"

#: Separates the arguments of one call, and the lines it read, in what the stubs record.
ARGUMENT_SEPARATOR = "\x1f"
INPUT_SEPARATOR = "\x1e"

#: The words by which kubectl, docker and the package manager change something. The precheck runs
#: none of them; an installation that stops before it changes anything runs none either.
CHANGING_COMMANDS = frozenset(
    {"apply", "create", "delete", "scale", "run", "up", "install", "restart", "load"}
)

#: How the program the installer runs in the gateway's container to register the bundles begins,
#: and the one that confirms the GPU and Sionna RT: its first line. A stub tells the two apart by
#: the first words of that line.
REGISTRATION_PROGRAM = "# registers the Scenario Preset bundles the image ships with"
GPU_PROGRAM = "# confirms the GPU and Sionna RT can be used in the gateway"

#: The programs on the PATH that are the system's own, as on any Linux: the scripts keep their
#: time limits with sleep, write the files of the installation, and encode the secrets.
REAL_TOOLS = ("sleep", "cat", "mkdir", "rm", "chmod", "base64", "od", "tr", "date")

STUB = r"""#!/bin/bash
# A stub of one command the installer or the precheck runs. It records how it was called in
# PRECHECK_STUB_LOG, one line a call with the arguments separated by \037, and what it was given
# to read in PRECHECK_STUB_STDIN, one line a call that read anything: the command, its arguments,
# then the lines it read, separated by \036. It prints the answer the test left for it in
# PRECHECK_STUB_ANSWERS: the file named after the command and the first words of its arguments,
# the longest such name that exists; <name>.rc is the exit status it ends with and <name>.err what
# it writes to its error output.
name=${0##*/}
answers=$PRECHECK_STUB_ANSWERS
tokens=()
# An argument with line breaks is recorded on one line: each break is written as the two
# characters \n, which the test reads back.
printf '%s' "$name" >> "$PRECHECK_STUB_LOG"
for arg in "$@"; do
    printf '\037%s' "${arg//$'\n'/\\n}" >> "$PRECHECK_STUB_LOG"
    token=${arg//[^A-Za-z0-9._-]/_}
    tokens[${#tokens[@]}]=${token:0:40}
done
printf '\n' >> "$PRECHECK_STUB_LOG"
read_lines=()
while IFS= read -r line; do read_lines[${#read_lines[@]}]=$line; done
if [ ${#read_lines[@]} -gt 0 ]; then
    printf '%s' "$name" >> "$PRECHECK_STUB_STDIN"
    for arg in "$@"; do printf '\037%s' "${arg//$'\n'/\\n}" >> "$PRECHECK_STUB_STDIN"; done
    for line in "${read_lines[@]}"; do printf '\036%s' "$line" >> "$PRECHECK_STUB_STDIN"; done
    printf '\n' >> "$PRECHECK_STUB_STDIN"
fi
answer=
count=${#tokens[@]}
while [ -z "$answer" ] && [ "$count" -ge 0 ]; do
    candidate=$name
    index=0
    while [ "$index" -lt "$count" ]; do
        candidate="$candidate.${tokens[$index]}"
        index=$((index + 1))
    done
    [ -f "$answers/$candidate" ] && answer=$candidate
    count=$((count - 1))
done
[ -n "$answer" ] || exit 0
[ ! -f "$answers/$answer.err" ] || printf '%s\n' "$(<"$answers/$answer.err")" >&2
[ ! -f "$answers/$answer.rc" ] || exit "$(<"$answers/$answer.rc")"
printf '%s\n' "$(<"$answers/$answer")"
"""

#: The settings of an installation, as the example beside the installer gives them.
SETTINGS = {
    "NAMESPACE": "wsim",
    "TARGET": "auto",
    "VARIANT": "auto",
    "IMAGE_CPU": "wsim-gateway:local",
    "IMAGE_GPU": "wsim-gateway:gpu",
    "REGISTRY": "",
    "STORAGE_CLASS": "",
    "STORE_SIZE": "20Gi",
    "CONSOLE": "NodePort",
    "NODE_PORT": "30443",
    "INGRESS_HOST": "",
    "INGRESS_CLASS": "",
    "PORT": "8443",
    "MAX_JOB_WORKERS": "4",
    "GPU_WORKER_SLOTS": "1",
    "LOG_LEVEL": "info",
    "ENGINE_IMAGE": "",
    "ENGINE_WORK_STORAGE_CLASS": "",
    "ENGINE_WORK_SIZE": "5Gi",
    "TLS_CERT": "",
    "TLS_KEY": "",
    "ADMIN_USERNAME": "admin",
    "DEVICE_PLUGIN_MANIFEST": (
        "https://raw.githubusercontent.com/NVIDIA/k8s-device-plugin/"
        "v0.17.3/nvidia-device-plugin.yml"
    ),
}

#: The password of an administrator the test gives; the installer must never print it.
GIVEN_PASSWORD = "correct horse battery staple"

#: What ``kubectl exec`` answers when the store holds a user already.
ADMINISTRATOR_EXISTS = (
    "the store already holds a user: the first administrator can be created only before any"
    " user exists"
)

#: What the pod that copies the store answers with: the store, as a tar stream.
TAR_STREAM = "the store, as a tar stream"


class Run:
    """One run of the installer: what it wrote and how it ended."""

    def __init__(self, result: subprocess.CompletedProcess[str]) -> None:
        self.status = result.returncode
        self.out = result.stdout
        self.err = result.stderr

    @property
    def text(self) -> str:
        """Everything the run wrote, on both outputs: what the owner would send back."""
        return self.out + self.err


class Installer(precheck.Rig):
    """One installer against stubs: the precheck's rig, with what a command read recorded."""

    def __init__(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        super().__init__(root)
        (self.bin / "stub").write_text(STUB, encoding="utf-8")
        for tool in REAL_TOOLS:
            if (self.bin / tool).exists():
                continue  # the precheck's rig already put sleep there
            found = shutil.which(tool)
            assert found is not None, f"the installer uses the system's {tool}"
            (self.bin / tool).symlink_to(found)
        self.fed_log = root / "stdin.log"

    def install(
        self,
        *arguments: str,
        settings: Path | None = None,
        password: str | None = None,
        installer: Path = INSTALLER,
    ) -> Run:
        """Run the installer once, with nothing on its PATH but the stubs and the system's tools."""
        command = [precheck.BASH, str(installer), *arguments, "--output", str(self.output)]
        if settings is not None:
            command += ["--settings", str(settings)]
        environment = {
            "PATH": str(self.bin),
            "HOME": str(self.home),
            "TMPDIR": str(self.temporary),
            "PRECHECK_STUB_LOG": str(self.log),
            "PRECHECK_STUB_ANSWERS": str(self.answers),
            "PRECHECK_STUB_STDIN": str(self.fed_log),
            "PRECHECK_SYSROOT": str(self.system),
        }
        if password is not None:
            environment["WSIM_ADMIN_PASSWORD"] = password
        result = subprocess.run(
            command,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            stdin=subprocess.DEVNULL,
            timeout=180,
            check=False,
        )
        return Run(result)

    @property
    def output(self) -> Path:
        """The directory the installer writes into."""
        return self.root / "wsim-install"

    def fed(self) -> list[list[str]]:
        """Every call that read lines: its command, its arguments, then the lines it read."""
        if not self.fed_log.exists():
            return []
        calls = []
        # Split on the newlines alone: str.splitlines would split on the separator as well.
        text = self.fed_log.read_text(encoding="utf-8")
        for line in text.split("\n"):
            if not line:
                continue
            call, *lines = line.split(INPUT_SEPARATOR)
            calls.append([*call.split(ARGUMENT_SEPARATOR), *lines])
        return calls

    def changing_calls(self) -> list[list[str]]:
        """The calls that asked a tool to change something."""
        return [call for call in self.calls() if CHANGING_COMMANDS.intersection(call[1:])]


def write_settings(rig: Installer, **values: str) -> Path:
    """Write the settings of an installation into the directory of the test's."""
    merged = {**SETTINGS, **values}
    path = rig.root / "install.settings"
    path.write_text("".join(f"{key}={merged[key]}\n" for key in SETTINGS), encoding="utf-8")
    return path


#: How the installer reaches the gateway's container on the cluster, and the pod that copies the
#: store: every call of kubectl that names the namespace begins with these words.
IN_NAMESPACE = ["-n", "wsim"]
IN_GATEWAY = [*IN_NAMESPACE, "exec", "-i", "deployment/wsim-gateway", "--"]
IN_GATEWAY_READING_NOTHING = [*IN_NAMESPACE, "exec", "deployment/wsim-gateway", "--"]


def answer_the_cluster(rig: Installer, *, administrator_exists: bool = False) -> None:
    """What kubectl answers to an installation on the cluster."""
    rig.stub(
        "kubectl",
        [*IN_NAMESPACE, "get", "secret"],
        base64.b64encode(GIVEN_PASSWORD.encode()).decode() if administrator_exists else "",
        status=0 if administrator_exists else 1,
        error="",
    )
    rig.stub(
        "kubectl",
        ["apply"],
        "namespace/wsim unchanged\ndeployment.apps/wsim-gateway configured",
    )
    rig.stub(
        "kubectl",
        [*IN_NAMESPACE, "rollout", "status"],
        'deployment "wsim-gateway" successfully rolled out',
    )
    rig.stub(
        "kubectl",
        [*IN_GATEWAY, "wsim", "gateway", "create-administrator"],
        "access token: t0ken-of-the-first-administrator\n"
        "TLS certificate: /var/lib/wsim/tls/cert.pem"
        if not administrator_exists
        else "",
        status=1 if administrator_exists else 0,
        error=ADMINISTRATOR_EXISTS if administrator_exists else "",
    )
    rig.stub(
        "kubectl",
        [*IN_GATEWAY, "python", "-c", REGISTRATION_PROGRAM],
        "registered measured_link_replay.yaml\nregistered red_blue_jamming.json\n"
        "registered tdma_backbone.yaml",
    )
    rig.stub(
        "kubectl",
        [*IN_GATEWAY_READING_NOTHING, "python", "-c", GPU_PROGRAM],
        "torch 2.16.0+cu130 cuda 13.0 gpu NVIDIA GeForce RTX 5090",
    )


def answer_the_store_copy(rig: Installer) -> None:
    """What kubectl answers while the store is copied out of a pod that mounts its claim."""
    rig.stub("kubectl", [*IN_NAMESPACE, "scale"], "deployment.apps/wsim-gateway scaled")
    rig.stub("kubectl", [*IN_NAMESPACE, "wait"], "")
    rig.stub("kubectl", [*IN_NAMESPACE, "delete"], 'pod "wsim-store-copy" deleted')
    rig.stub("kubectl", [*IN_NAMESPACE, "run"], "pod/wsim-store-copy created")
    rig.stub("kubectl", [*IN_NAMESPACE, "exec", "wsim-store-copy"], TAR_STREAM)


def server_with_a_gpu(rig: Installer, driver: str = "595.45.04") -> None:
    """An x86_64 server with an RTX 5090, Docker with the toolkit, and a cluster with a GPU node."""
    precheck.linux_host(rig)
    precheck.gpu_on_the_host(rig, driver)
    precheck.docker_with_the_toolkit(rig)
    precheck.answering_cluster(
        rig, nodes=precheck.NODES_WITH_A_GPU_NODE, pods=precheck.PODS_WITH_THE_DEVICE_PLUGIN
    )
    precheck.reachable_network(rig)
    answer_the_cluster(rig)


def server_without_a_gpu(rig: Installer) -> None:
    """The same server with no NVIDIA driver, and a cluster whose nodes offer no GPU."""
    precheck.linux_host(rig)
    precheck.docker_with_the_toolkit(rig)
    precheck.answering_cluster(
        rig,
        nodes="node-1|amd64|containerd://1.7.22|32|128Gi|True||\n",
        pods=precheck.PODS_WITHOUT_THE_DEVICE_PLUGIN,
    )
    precheck.reachable_network(rig)
    answer_the_cluster(rig)


def server_with_compose(rig: Installer, *, toolkit: bool = True) -> None:
    """A server with no kubectl: Docker with its Compose plugin, and the NVIDIA runtime or not."""
    precheck.linux_host(rig)
    precheck.gpu_on_the_host(rig, "595.45.04")
    if toolkit:
        precheck.docker_with_the_toolkit(rig)
    else:
        rig.stub("docker", ["--version"], "Docker version 27.3.1, build ce12230")
        rig.stub("docker", ["info"], "27.3.1|runc")
        rig.stub("docker", ["compose", "version"], "Docker Compose version v2.29.7")
    precheck.reachable_network(rig)
    compose = ["compose", "-f", str(rig.output / "compose.yaml")]
    rig.stub("docker", [*compose, "up"], " Container wsim-gateway  Healthy")
    rig.stub(
        "docker",
        [*compose, "exec", "-T", "gateway", "wsim", "gateway", "create-administrator"],
        "access token: t0ken-of-the-first-administrator\n"
        "TLS certificate: /var/lib/wsim/tls/cert.pem",
    )
    rig.stub(
        "docker",
        [*compose, "exec", "-T", "gateway", "python", "-c", REGISTRATION_PROGRAM],
        "registered tdma_backbone.yaml",
    )
    rig.stub(
        "docker",
        [*compose, "exec", "-T", "gateway", "python", "-c", GPU_PROGRAM],
        "torch 2.16.0+cu130 cuda 13.0 gpu NVIDIA GeForce RTX 5090",
    )


def documents(path: Path) -> list[dict[str, Any]]:
    """The objects of one manifest of Kubernetes, in the order the file holds them."""
    text = path.read_text(encoding="utf-8")
    return [document for document in yaml.safe_load_all(text) if document]


def object_named(objects: Sequence[dict[str, Any]], kind: str, name: str) -> dict[str, Any]:
    """The one object of a manifest that is of this kind and has this name."""
    found = [
        document
        for document in objects
        if document.get("kind") == kind and document["metadata"]["name"] == name
    ]
    assert len(found) == 1, f"{kind} {name} appears {len(found)} times"
    return found[0]


def gateway_pod(objects: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """The pod specification of the gateway's deployment."""
    deployment = object_named(objects, "Deployment", "wsim-gateway")
    spec: dict[str, Any] = deployment["spec"]["template"]["spec"]
    return spec


def record(path: Path) -> dict[str, str]:
    """The installation record, as its keys and values."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))


def calls_matching(calls: Sequence[Sequence[str]], *prefix: str) -> list[Sequence[str]]:
    """The calls that begin with these words."""
    return [call for call in calls if call[: len(prefix)] == list(prefix)]


def running(calls: Sequence[Sequence[str]], program: str) -> list[Sequence[str]]:
    """The calls that give the gateway's container this program to run."""
    return [call for call in calls if any(argument.startswith(program) for argument in call)]


def assert_never_builds(rig: Installer) -> None:
    """No stub was asked to build an image."""
    building = [call for call in rig.calls() if "build" in call[1:]]
    assert building == [], f"the installer asked a tool to build an image: {building}"


def assert_password_is_private(run: Run, rig: Installer, password: str) -> None:
    """The password is in nothing the installer wrote and on no command line it ran."""
    assert password not in run.text, "the installer printed the password it was given"
    on_commands = [call for call in rig.calls() if password in call]
    assert on_commands == [], f"the password was put on a command line: {on_commands}"


def installations(calls: Sequence[Sequence[str]]) -> list[Sequence[str]]:
    """The calls by which the NVIDIA container toolkit would be installed or Docker restarted."""
    toolkit = {"apt-get", "systemctl", "gpg"}
    return [call for call in calls if call[0] in toolkit or call[:2] == ["nvidia-ctk", "runtime"]]


def administrator_secret(rig: Installer) -> dict[str, Any]:
    """The secret of the administrator as the installer wrote it."""
    return object_named(
        documents(rig.output / "administrator.secret.yaml"), "Secret", "wsim-administrator"
    )


def test_a_server_with_a_gpu_is_installed_with_the_variant_with_the_gpu_stack(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)

    run = rig.install("install", settings=write_settings(rig, STORAGE_CLASS="longhorn"))

    assert run.status == 0, run.text
    objects = documents(rig.output / "kubernetes.yaml")
    pod = gateway_pod(objects)
    assert object_named(objects, "Deployment", "wsim-gateway")["spec"]["replicas"] == 1
    assert pod["containers"][0]["image"] == "wsim-gateway:gpu"
    assert pod["containers"][0]["resources"]["limits"] == {"nvidia.com/gpu": "1", "memory": "2Gi"}
    # The cluster offers a runtime class named nvidia, so the pod asks for it.
    assert pod["runtimeClassName"] == "nvidia"
    claim = object_named(objects, "PersistentVolumeClaim", "wsim-store")
    assert claim["spec"]["storageClassName"] == "longhorn"
    assert record(rig.output / "install.record")["VARIANT"] == "gpu"
    assert [call[2:] for call in calls_matching(rig.calls(), "kubectl", "apply")] == [
        ["-f", str(rig.output / "kubernetes.yaml")],
        ["-f", str(rig.output / "administrator.secret.yaml")],
    ]
    assert_never_builds(rig)


def test_a_server_without_a_gpu_is_installed_with_the_variant_without_it(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    server_without_a_gpu(rig)

    run = rig.install("install", settings=write_settings(rig))

    assert run.status == 0, run.text
    pod = gateway_pod(documents(rig.output / "kubernetes.yaml"))
    assert pod["containers"][0]["image"] == "wsim-gateway:local"
    assert "nvidia.com/gpu" not in pod["containers"][0]["resources"]["limits"]
    assert "runtimeClassName" not in pod
    assert record(rig.output / "install.record")["VARIANT"] == "cpu"
    # Nothing asked a cluster that offers no GPU for the device plugin.
    assert not [call for call in rig.calls() if "nvidia-device-plugin" in " ".join(call)]


def test_an_owner_who_wants_no_gpu_stack_gets_the_variant_without_it_even_with_a_gpu(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)

    run = rig.install("install", "--dry-run", settings=write_settings(rig, VARIANT="cpu"))

    assert run.status == 0, run.text
    pod = gateway_pod(documents(rig.output / "kubernetes.yaml"))
    assert pod["containers"][0]["image"] == "wsim-gateway:local"
    assert "nvidia.com/gpu" not in pod["containers"][0]["resources"]["limits"]


def test_the_gpu_variant_is_refused_where_the_precheck_found_no_gpu_at_all(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    server_without_a_gpu(rig)

    run = rig.install("install", settings=write_settings(rig, VARIANT="gpu"))

    assert run.status != 0, run.text
    assert "没有 GPU" in run.text and "VARIANT=cpu" in run.text
    assert rig.changing_calls() == [], rig.changing_calls()


def test_one_settings_file_gives_the_objects_of_kubernetes_and_the_file_of_compose(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    certificate, key = tmp_path / "tls.crt", tmp_path / "tls.key"
    certificate.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    key.write_text("-----BEGIN PRIVATE KEY-----\n", encoding="utf-8")
    digest = f"sha256:{'a1' * 32}"
    settings = write_settings(
        rig,
        REGISTRY="registry.internal:5000",
        ENGINE_IMAGE=f"wsim/ns3-lena:5.4@{digest}",
        CONSOLE="Ingress",
        INGRESS_HOST="wsim.example.org",
        INGRESS_CLASS="nginx",
        TLS_CERT=str(certificate),
        TLS_KEY=str(key),
    )

    run = rig.install("install", "--dry-run", settings=settings)

    assert run.status == 0, run.text
    assert rig.changing_calls() == [], rig.changing_calls()
    objects = documents(rig.output / "kubernetes.yaml")
    compose = yaml.safe_load((rig.output / "compose.yaml").read_text(encoding="utf-8"))
    image = "registry.internal:5000/wsim-gateway:gpu"
    # Both ways run the same image, named with the registry the settings give, and start the
    # gateway with the same certificate and the same engine work directory.
    pod = gateway_pod(objects)
    assert pod["containers"][0]["image"] == image
    assert pod["containers"][0]["args"][-6:] == [
        "--tls-certfile",
        "/etc/wsim/tls/tls.crt",
        "--tls-keyfile",
        "/etc/wsim/tls/tls.key",
        "--engine-work-dir",
        "/var/lib/wsim/engine-work",
    ]
    assert {mount["name"] for mount in pod["containers"][0]["volumeMounts"]} == {
        "store",
        "tls",
        "engine-work",
    }
    gateway = compose["services"]["gateway"]
    assert gateway["image"] == image
    assert gateway["command"][12:] == [
        "--tls-certfile",
        "/etc/wsim/tls/tls.crt",
        "--tls-keyfile",
        "/etc/wsim/tls/tls.key",
        "--engine-work-dir",
        "/var/lib/wsim/engine-work",
    ]
    assert gateway["volumes"][-2:] == [
        f"{certificate}:/etc/wsim/tls/tls.crt:ro",
        f"{key}:/etc/wsim/tls/tls.key:ro",
    ]
    ingress = object_named(objects, "Ingress", "wsim-gateway")
    assert ingress["spec"]["rules"][0]["host"] == "wsim.example.org"
    tls = object_named(
        documents(rig.output / "certificate.secret.yaml"), "Secret", "wsim-gateway-tls"
    )
    assert tls["type"] == "kubernetes.io/tls"
    assert base64.b64decode(tls["data"]["tls.key"]) == b"-----BEGIN PRIVATE KEY-----\n"
    installation = record(rig.output / "install.record")
    assert installation["IMAGES"] == "registry"
    assert installation["ENGINE_IMAGE_DIGEST"] == digest
    assert installation["INSTALLED"] == "no"
    assert "控制台地址：https://wsim.example.org" in run.text
    assert_never_builds(rig)


def test_the_second_engine_is_a_deployment_without_a_network_or_a_service_account_token(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    image = f"wsim/ns3-lena:5.4@sha256:{'b2' * 32}"

    run = rig.install("install", "--dry-run", settings=write_settings(rig, ENGINE_IMAGE=image))

    assert run.status == 0, run.text
    objects = documents(rig.output / "kubernetes.yaml")
    engine = object_named(objects, "Deployment", "wsim-engine")["spec"]["template"]["spec"]
    assert engine["automountServiceAccountToken"] is False
    assert engine["containers"][0]["image"] == image
    assert engine["containers"][0]["volumeMounts"][0]["mountPath"] == "/work"
    policy = object_named(objects, "NetworkPolicy", "wsim-engine")["spec"]
    assert policy["policyTypes"] == ["Ingress", "Egress"]
    assert "ingress" not in policy and "egress" not in policy
    work = object_named(objects, "PersistentVolumeClaim", "wsim-engine-work")
    assert work["spec"]["accessModes"] == ["ReadWriteMany"]
    assert "engine-work" in {
        mount["name"] for mount in gateway_pod(objects)["containers"][0]["volumeMounts"]
    }
    compose = yaml.safe_load((rig.output / "compose.yaml").read_text(encoding="utf-8"))
    assert compose["services"]["engine"]["image"] == image
    assert compose["services"]["engine"]["network_mode"] == "none"
    assert "ports" not in compose["services"]["engine"]
    assert not calls_matching(rig.calls(), "kubectl", "apply")


def test_an_engine_image_without_its_digest_is_refused_before_anything_runs(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)

    run = rig.install("check", settings=write_settings(rig, ENGINE_IMAGE="wsim/ns3-lena:5.4"))

    assert run.status == 2, run.text
    assert "ENGINE_IMAGE" in run.text and "sha256" in run.text
    assert rig.calls() == [], "the settings are read before the precheck runs"


@pytest.mark.parametrize("answer", [(), ("--yes",)])
def test_nothing_is_installed_for_the_gpu_without_the_answer_that_allows_it(
    tmp_path: Path, answer: tuple[str, ...]
) -> None:
    rig = Installer(tmp_path)
    # A cluster with a GPU node on which the device plugin does not run.
    precheck.linux_host(rig)
    precheck.docker_with_the_toolkit(rig)
    precheck.answering_cluster(
        rig, nodes=precheck.NODES_WITH_A_GPU_NODE, pods=precheck.PODS_WITHOUT_THE_DEVICE_PLUGIN
    )
    precheck.reachable_network(rig)
    answer_the_cluster(rig)

    run = rig.install("install", *answer, settings=write_settings(rig, VARIANT="gpu"))

    assert run.status != 0, run.text
    applied = [call[2:] for call in calls_matching(rig.calls(), "kubectl", "apply")]
    if not answer:
        # Without a terminal to answer on, nothing is installed and nothing else is changed.
        assert applied == [], applied
        assert "NVIDIA 设备插件" in run.text and "没有安装" in run.text
    else:
        # With the answer, only the device plugin's manifest is applied, and the owner is asked
        # to run the command again once its pods run.
        assert applied == [["-f", SETTINGS["DEVICE_PLUGIN_MANIFEST"]]], applied
        assert "重新运行" in run.text
    asked = [" ".join(call).lower() for call in rig.calls()]
    assert not [call for call in asked if "gpu-operator" in call], asked


def test_the_container_toolkit_is_installed_only_with_the_answer_and_as_root(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    server_with_compose(rig, toolkit=False)
    # The toolkit's own tool answers its version with a failure, as a half-installed one would:
    # the precheck then reports the toolkit as missing. The machine is an Ubuntu one.
    rig.system_file("/etc/os-release", 'ID=ubuntu\nPRETTY_NAME="Ubuntu 24.04.1 LTS"\n')
    rig.stub("gpg", [], "")
    rig.stub("apt-get", [], "Reading package lists... Done")
    rig.stub("nvidia-ctk", ["--version"], "", status=1)
    rig.stub("nvidia-ctk", ["runtime"], "")
    rig.stub("systemctl", [], "")
    settings = write_settings(rig)

    refused = rig.install("install", settings=settings)

    assert refused.status != 0, refused.text
    assert installations(rig.calls()) == [], installations(rig.calls())
    assert "NVIDIA 容器工具包" in refused.text and "没有安装" in refused.text
    assert not calls_matching(rig.calls(), "docker", "compose", "up")

    # With the answer but not as root, still nothing is installed.
    before = len(rig.calls())
    not_root = rig.install("install", "--yes", settings=settings)
    assert not_root.status != 0, not_root.text
    assert "root" in not_root.text
    assert installations(rig.calls()[before:]) == []

    # With the answer, as root: the toolkit is installed the way NVIDIA documents it for Debian,
    # Docker is told of the NVIDIA runtime and started again, and nothing else is started.
    rig.stub("id", ["-u"], "0")
    before = len(rig.calls())
    as_root = rig.install("install", "--yes", settings=settings)
    assert as_root.status != 0, as_root.text
    assert "重新运行" in as_root.text
    installed = [" ".join(call) for call in installations(rig.calls()[before:]) if call[0] != "gpg"]
    assert installed == [
        "apt-get update",
        "apt-get install -y nvidia-container-toolkit",
        "nvidia-ctk runtime configure --runtime=docker",
        "systemctl restart docker",
    ], installed
    assert [call[:2] for call in rig.calls()[before:] if call[0] == "gpg"] == [["gpg", "--dearmor"]]
    started = [
        call for call in calls_matching(rig.calls()[before:], "docker", "compose") if "up" in call
    ]
    assert started == [], f"the platform was started before the toolkit was confirmed: {started}"


def test_a_driver_that_is_too_old_stops_the_installation_before_anything_is_changed(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig, driver="535.183.06")

    run = rig.install("install", settings=write_settings(rig), password=GIVEN_PASSWORD)

    assert run.status != 0, run.text
    assert "535.183.06" in run.text and "595.45.04" in run.text
    assert "安装程序不代为安装驱动" in run.text and "下一步" in run.text
    assert rig.changing_calls() == [], rig.changing_calls()
    assert not (rig.output / "kubernetes.yaml").exists()
    assert_password_is_private(run, rig, GIVEN_PASSWORD)


def test_the_secret_holds_the_administrators_password_and_a_given_password_is_never_printed(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)

    run = rig.install("install", "--dry-run", settings=write_settings(rig), password=GIVEN_PASSWORD)

    assert run.status == 0, run.text
    secret = administrator_secret(rig)
    assert base64.b64decode(secret["data"]["password"]).decode("utf-8") == GIVEN_PASSWORD
    assert base64.b64decode(secret["data"]["username"]).decode("utf-8") == "admin"
    assert_password_is_private(run, rig, GIVEN_PASSWORD)
    assert (rig.output / "administrator.secret.yaml").stat().st_mode & 0o777 == 0o600


def test_a_generated_password_is_printed_once_and_reaches_the_gateway_through_its_input(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)

    run = rig.install("install", settings=write_settings(rig))

    assert run.status == 0, run.text
    marked = "管理员口令（只显示这一次，请立即保存）："
    assert run.text.count(marked) == 1, run.text
    password = run.text.split(marked, 1)[1].splitlines()[0]
    assert len(password) >= 16 and password.isalnum(), password
    assert run.text.count(password) == 1, "the generated password is printed exactly once"
    # It is given to the gateway twice, through what the command reads: the password and its
    # confirmation. Nothing else read anything.
    fed = rig.fed()
    creation = [call for call in fed if "create-administrator" in call]
    assert len(creation) == 1, fed
    assert creation[0][-2:] == [password, password]
    assert password not in creation[0][:-2]
    # Once the installation is done, the file that held the password is gone.
    assert not (rig.output / "administrator.secret.yaml").exists()


def test_check_stops_when_something_the_installation_needs_is_missing(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    precheck.linux_host(rig)

    run = rig.install("check", settings=write_settings(rig))

    assert run.status == 1, run.text
    assert "kubectl" in run.text and "Docker" in run.text and "下一步" in run.text
    assert rig.changing_calls() == [], rig.changing_calls()


def test_a_server_without_kubernetes_is_installed_with_docker_compose(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    server_with_compose(rig)

    run = rig.install("install", settings=write_settings(rig), password=GIVEN_PASSWORD)

    assert run.status == 0, run.text
    compose = yaml.safe_load((rig.output / "compose.yaml").read_text(encoding="utf-8"))
    gateway = compose["services"]["gateway"]
    assert gateway["image"] == "wsim-gateway:gpu"
    devices = gateway["deploy"]["resources"]["reservations"]["devices"]
    assert devices[0]["driver"] == "nvidia" and devices[0]["count"] == 1
    assert "build" not in gateway
    assert gateway["ports"] == ["8443:8443"]
    # The volumes have names of their own, apart from the project's: the copy of the store
    # mounts the store by its name, and a deployment made by hand before keeps its data.
    assert compose["volumes"]["wsim-store"]["name"] == "wsim-store"
    started = [call for call in calls_matching(rig.calls(), "docker", "compose") if "up" in call]
    assert [call[4:] for call in started] == [["up", "-d", "--wait"]], started
    assert record(rig.output / "install.record")["TARGET"] == "compose"
    assert "控制台地址：https://<这台服务器的地址>:8443" in run.text
    assert_password_is_private(run, rig, GIVEN_PASSWORD)
    assert_never_builds(rig)


def test_the_installation_registers_the_bundles_the_image_ships_and_confirms_the_gpu(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)

    run = rig.install("install", settings=write_settings(rig), password=GIVEN_PASSWORD)

    assert run.status == 0, run.text
    assert "控制台地址：https://<任意一个节点的地址>:30443" in run.text
    assert "访问令牌（只显示这一次，请立即保存）：t0ken-of-the-first-administrator" in run.text
    registration = running(calls_matching(rig.calls(), "kubectl"), REGISTRATION_PROGRAM)
    assert len(registration) == 1, registration
    # The program is told where the gateway is, by which certificate to trust it, who signs in
    # and where the bundles are; the password reaches it through what it reads.
    assert registration[0][1:4] == ["-n", "wsim", "exec"] and registration[0][4] == "-i"
    assert registration[0][-4:] == [
        "https://127.0.0.1:8443",
        "/var/lib/wsim/tls/cert.pem",
        "admin",
        "/srv/examples/presets",
    ]
    fed = running(rig.fed(), REGISTRATION_PROGRAM)
    assert len(fed) == 1 and fed[0][-1] == GIVEN_PASSWORD
    # Where the GPU variant is installed, the installation confirms the GPU and Sionna RT.
    probe = running(rig.calls(), GPU_PROGRAM)
    assert len(probe) == 1 and probe[0][1:4] == ["-n", "wsim", "exec"], probe


def test_an_upgrade_copies_the_store_first_and_keeps_the_administrator(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    settings = write_settings(rig)
    assert rig.install("install", settings=settings, password=GIVEN_PASSWORD).status == 0
    answer_the_cluster(rig, administrator_exists=True)
    answer_the_store_copy(rig)
    installed = len(rig.calls())

    backup = rig.install("backup")
    after_backup = len(rig.calls())
    upgrade = rig.install("upgrade", settings=settings)

    assert backup.status == 0, backup.text
    assert upgrade.status == 0, upgrade.text
    for run, calls in (
        (backup, rig.calls()[installed:after_backup]),
        (upgrade, rig.calls()[after_backup:]),
    ):
        written = run.text.split("数据目录的副本：", 1)[1].splitlines()[0]
        assert Path(written).read_text(encoding="utf-8") == f"{TAR_STREAM}\n", written
        asked = [" ".join(call[1:]) for call in calls_matching(calls, "kubectl")]
        # The gateway stops first, so that the store is copied as it lies; a pod that mounts
        # the claim reads it out; only then is anything else changed.
        stopped = asked.index("-n wsim scale deployment/wsim-gateway --replicas=0")
        copied = asked.index("-n wsim exec wsim-store-copy -- tar cf - -C /var/lib/wsim .")
        assert stopped < copied
        assert not [entry for entry in asked[:stopped] if entry.startswith("apply")]
    # The pod that copies mounts the claim and runs the gateway's own image, which has tar.
    run_call = next(
        call for call in calls_matching(rig.calls()[after_backup:], "kubectl") if "run" in call
    )
    assert run_call[run_call.index("--image") + 1] == "wsim-gateway:gpu"
    overrides = json.loads(run_call[run_call.index("--overrides") + 1])
    assert overrides["spec"]["volumes"] == [
        {"name": "store", "persistentVolumeClaim": {"claimName": "wsim-store"}}
    ]
    assert overrides["spec"]["containers"][0]["command"] == [
        "tar",
        "cf",
        "-",
        "-C",
        "/var/lib/wsim",
        ".",
    ]
    # After a backup the gateway runs again; after an upgrade the new one does.
    backup_asked = [
        " ".join(call[1:])
        for call in calls_matching(rig.calls()[installed:after_backup], "kubectl")
    ]
    assert backup_asked[-1] == "-n wsim scale deployment/wsim-gateway --replicas=1"
    # The administrator stays as it was: no password is generated, none is printed.
    assert "管理员口令" not in upgrade.text
    assert GIVEN_PASSWORD not in upgrade.text
    installation = record(rig.output / "install.record")
    assert installation["PREVIOUS_IMAGE"] == "wsim-gateway:gpu"
    assert installation["INSTALLED"] == "yes"


def test_a_failure_says_what_failed_and_what_to_do_next(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    rig.stub(
        "kubectl",
        [*IN_NAMESPACE, "rollout", "status"],
        "error: timed out waiting for the condition",
        status=1,
    )
    rig.stub(
        "kubectl",
        [*IN_NAMESPACE, "get", "pods"],
        "NAME                       READY   STATUS             RESTARTS   AGE\n"
        "wsim-gateway-7d9f6c-x2p4k  0/1     ImagePullBackOff   0          5m",
    )

    run = rig.install("install", settings=write_settings(rig))

    assert run.status != 0, run.text
    for expected in (
        "安装没有完成",
        "失败的一步：",
        "下一步：",
        "ImagePullBackOff",
        "wsim-gateway:gpu",
    ):
        assert expected in run.text, expected
    assert "导入" in run.text or "镜像仓库" in run.text
    # The file that held the generated password does not outlive the failed installation.
    assert not (rig.output / "administrator.secret.yaml").exists()


def test_an_upgrade_without_an_installation_record_changes_nothing(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)

    run = rig.install("upgrade", settings=write_settings(rig))

    assert run.status != 0, run.text
    assert "安装记录" in run.text
    assert rig.changing_calls() == [], rig.changing_calls()


def test_a_dry_run_leaves_the_record_of_the_installation_as_it_is(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    settings = write_settings(rig)
    assert rig.install("install", settings=settings).status == 0
    installed = len(rig.calls())

    run = rig.install("install", "--dry-run", settings=settings)

    assert run.status == 0, run.text
    # What a dry run writes is kept apart from the record of the installation, so that upgrade,
    # backup and selfcheck still find a platform that was installed.
    assert record(rig.output / "install.record")["INSTALLED"] == "yes"
    assert record(rig.output / "install.dry-run.record")["INSTALLED"] == "no"
    assert not [
        call for call in rig.calls()[installed:] if CHANGING_COMMANDS.intersection(call[1:])
    ]


def test_restore_backup_and_selfcheck_have_their_entrances_in_the_one_command(
    tmp_path: Path,
) -> None:
    # Without a record of an installation, the three say what the owner has to do first.
    empty = Installer(tmp_path / "empty")
    for subcommand in ("backup", "selfcheck"):
        run = empty.install(subcommand)
        assert run.status != 0, run.text
        assert "安装记录" in run.text
    restore = empty.install("restore", "--to", "later")
    assert restore.status != 0, restore.text
    assert "恢复" in restore.text and "后面的任务" in restore.text
    # A script beside the installer completes a sub-command: it is called with what the owner
    # gave, and its exit status is the installer's.
    completed = Installer(tmp_path / "completed")
    deploy = completed.root / "deploy"
    deploy.mkdir()
    shutil.copy(INSTALLER, deploy / "install.sh")
    shutil.copy(DEPLOY / "precheck.sh", deploy / "precheck.sh")
    (deploy / "restore.sh").write_text('#!/bin/bash\necho "restore.sh was given: $*"\nexit 7\n')
    run = completed.install("restore", "--to", "later", installer=deploy / "install.sh")
    assert run.status == 7, run.text
    assert "restore.sh was given: --to later --output" in run.text


def test_settings_that_cannot_be_used_are_refused_before_anything_runs(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)

    run = rig.install("install", settings=write_settings(rig, CONSOLE="bogus"))

    assert run.status == 2, run.text
    assert "CONSOLE" in run.text
    assert rig.calls() == []
    example = EXAMPLE.read_text(encoding="utf-8")
    for key in SETTINGS:
        assert f"\n{key}=" in f"\n{example}", f"the example does not give {key}"
