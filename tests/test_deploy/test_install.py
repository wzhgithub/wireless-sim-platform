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
import hashlib
import json
import os
import pty
import re
import select
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import uvicorn
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from wsim.compiler import load_preset_file
from wsim.gateway import create_gateway_app
from wsim.gateway.identity import bootstrap_administrator
from wsim.gateway.tls import ensure_certificate
from wsim.store import SqliteArtifactStore

from . import test_precheck as precheck

HERE = Path(__file__).parent
REPOSITORY = HERE.parents[1]
DEPLOY = REPOSITORY / "deploy"
INSTALLER = DEPLOY / "install.sh"
EXAMPLE = DEPLOY / "install.settings.example"
#: The Scenario Preset bundles the image ships with, in the repository.
BUNDLES = REPOSITORY / "presets_examples"

#: Separates the arguments of one call, and the lines it read, in what the stubs record.
ARGUMENT_SEPARATOR = "\x1f"
INPUT_SEPARATOR = "\x1e"

#: The words by which kubectl, docker and the package manager change something. The precheck runs
#: none of them; an installation that stops before it changes anything runs none either.
CHANGING_COMMANDS = frozenset(
    {
        "apply",
        "create",
        "delete",
        "scale",
        "run",
        "up",
        "install",
        "restart",
        "load",
        "import",
        "push",
    }
)

#: How the program the installer runs in the gateway's container to register the bundles begins,
#: and the one that confirms the GPU and Sionna RT: its first line. A stub tells the two apart by
#: the first words of that line.
REGISTRATION_PROGRAM = "# registers the Scenario Preset bundles the image ships with"
GPU_PROGRAM = "# confirms the GPU and Sionna RT can be used in the gateway"
STORE_PROGRAM = "# confirms the gateway answers and the store opens"

#: How one run of the installer is given a terminal, as the one the owner runs it from is: the
#: program is started with the name of a pseudo-terminal of the test's, makes that terminal the
#: controlling one of a session of its own, and puts the output back where the test sent it, a
#: file, before it runs the installer. The terminal is then the installer's standard input and
#: what /dev/tty opens on, and the output goes to the file: the README's command leaves it so.
LAUNCHER = """\
import os, sys
output, errors = os.dup(1), os.dup(2)
terminal = os.open(sys.argv[1], os.O_RDWR)
os.setsid()
os.login_tty(terminal)
os.dup2(output, 1)
os.dup2(errors, 2)
os.execvp(sys.argv[2], sys.argv[2:])
"""

#: The programs on the PATH that are the system's own, as on any Linux: the scripts keep their
#: time limits with sleep, write the files of the installation, encode the secrets, digest the
#: settings into the pod template and hold the image files of a package against their record.
REAL_TOOLS = (
    "sleep",
    "cat",
    "mkdir",
    "rm",
    "chmod",
    "base64",
    "od",
    "tr",
    "date",
    "cksum",
    "sha256sum",
)

STUB = r"""#!/bin/bash
# A stub of one command the installer or the precheck runs. It records how it was called in
# PRECHECK_STUB_LOG, one line a call with the arguments separated by \037, and what it was given
# to read in PRECHECK_STUB_STDIN, one line a call that read anything: the command, its arguments,
# then the lines it read, separated by \036. It prints the answer the test left for it in
# PRECHECK_STUB_ANSWERS: the file named after the command and the first words of its arguments,
# the longest such name that exists; <name>.rc is the exit status it ends with and <name>.err what
# it writes to its error output. When <name>.again exists, the first call is answered from <name>
# and every later one from <name>.again, with its own .rc and .err.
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
# A test may have a program that is given to python run for real, by the interpreter
# PRECHECK_STUB_PYTHON names and with the lines the call read: the programs the installer runs in
# the gateway's container are tried against a gateway of this repository this way. The paths
# inside the gateway's container are given their counterparts on this machine by
# PRECHECK_STUB_PATHS, as "inside=here" pairs separated by spaces.
if [ -n "${PRECHECK_STUB_PYTHON:-}" ] && [ "$name" = kubectl ]; then
    all=("$@")
    index=0
    previous=
    for arg in "$@"; do
        if [ "$previous" = python ] && [ "$arg" = -c ]; then
            program=${all[$((index + 1))]}
            arguments=()
            for argument in "${all[@]:$((index + 2))}"; do
                for pair in ${PRECHECK_STUB_PATHS:-}; do
                    [ "${pair%%=*}" != "$argument" ] || argument=${pair#*=}
                done
                arguments[${#arguments[@]}]=$argument
            done
            { [ ${#read_lines[@]} -eq 0 ] || printf '%s\n' "${read_lines[@]}"; } \
                | "$PRECHECK_STUB_PYTHON" -c "$program" "${arguments[@]+"${arguments[@]}"}"
            exit $?
        fi
        previous=$arg
        index=$((index + 1))
    done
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
if [ -f "$answers/$answer.again" ]; then
    seen=0
    [ ! -f "$answers/$answer.seen" ] || seen=$(<"$answers/$answer.seen")
    printf '%s\n' "$((seen + 1))" >"$answers/$answer.seen"
    [ "$seen" -eq 0 ] || answer=$answer.again
fi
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
    "IMAGE_ARCHIVES": "",
    "NODE_SSH_USER": "",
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

#: The store, as the pod that copies it reads it out: the store's own filesystem alone, so that
#: nothing mounted within it is carried along.
TAR_COMMAND = ["tar", "--one-file-system", "cf", "-", "-C", "/var/lib/wsim", "."]
TAR_STREAM = "the store, as a tar stream"
COPY_POD = "wsim-store-copy"

#: Where the gateway and the engine service both mount the work directory they exchange the
#: files of a run through, at the same path in both: outside the store, which is another volume,
#: so that the store holds none of the engine's work. The service's socket file is in it.
WORK_DIRECTORY = "/var/lib/wsim-engine"
WORK_SOCKET = f"{WORK_DIRECTORY}/engine.sock"
#: How the gateway is told where the engine service is: two options given together.
ENGINE_OPTIONS = ["--lena-socket", WORK_SOCKET, "--lena-work-dir", WORK_DIRECTORY]


class Terminal:
    """The terminal a run of the installer has: what it wrote there, and what the owner types."""

    def __init__(self) -> None:
        self.master, slave = pty.openpty()
        # A terminal says it is ready to be read before its other end is open, and again for
        # good once that end is closed, and a read then gives nothing: the reads do not wait.
        os.set_blocking(self.master, False)
        self.name = os.ttyname(slave)
        os.close(slave)
        #: Everything the terminal has been read so far.
        self.shown = b""

    def drain(self, seconds: float = 0.0) -> bool:
        """Reads what the terminal was given since it was last read, waiting up to ``seconds``
        for something: whether anything came."""
        ready, _, _ = select.select([self.master], [], [], seconds)
        if not ready:
            return False
        try:
            given = os.read(self.master, 4096)
        except OSError:
            return False  # nothing to read after all, or the terminal is closed
        self.shown += given
        return bool(given)

    def read_until(self, marker: bytes, timeout: float = 60.0) -> bytes:
        """What the terminal was given, up to and including ``marker``; without ``marker`` in
        time, what there is when the time is up."""
        deadline = time.monotonic() + timeout
        while marker not in self.shown and time.monotonic() < deadline:
            self.drain(0.1)
        return self.shown

    def write(self, text: str) -> None:
        """What the owner types on the terminal."""
        os.write(self.master, text.encode("utf-8"))

    def close(self) -> None:
        os.close(self.master)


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
        self.launcher = root / "launcher.py"
        self.launcher.write_text(LAUNCHER, encoding="utf-8")
        #: Where a run with a terminal sends its output and its errors, as the README's command
        #: sends them: to files. ``terminal_process`` is that run, while it runs.
        self.sent_output = root / "install.out"
        self.sent_errors = root / "install.err"
        self.terminal_process: subprocess.Popen[bytes] | None = None

    def install(
        self,
        *arguments: str,
        settings: Path | None = None,
        password: str | None = None,
        installer: Path = INSTALLER,
        cwd: Path | None = None,
        python: str | None = None,
        paths: dict[str, str] | None = None,
        umask: int | None = None,
        on_terminal: Callable[[Terminal], None] | None = None,
    ) -> Run:
        """Run the installer once, with nothing on its PATH but the stubs and the system's tools.

        ``installer`` and ``cwd`` let the installer be run the way its README tells the owner to
        run it: by its own name, from the directory that holds it. ``python`` makes a program the
        installer gives to python in the gateway's container run for real by that interpreter,
        with the paths inside the container given their counterparts by ``paths``. ``umask`` is
        the mask of permissions the run starts with, where a test cares what the installer
        decides on its own.

        A run has no controlling terminal whatever the terminal pytest itself was started from,
        so that whether the installer can ask a question is never left to the machine: its
        standard input is nothing. ``on_terminal`` gives the run a terminal instead, the one the
        owner runs the installer from, with the output sent to files as the README's command sends
        it; it is called with the terminal while the installer runs, to read what the installer
        asked there and to type the answer.
        """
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
        if python is not None:
            environment["PRECHECK_STUB_PYTHON"] = python
            environment["PRECHECK_STUB_PATHS"] = " ".join(
                f"{inside}={here}" for inside, here in (paths or {}).items()
            )
        options: dict[str, Any] = {}
        if umask is not None:
            options["umask"] = umask
        if on_terminal is None:
            result = subprocess.run(
                command,
                env=environment,
                cwd=cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                stdin=subprocess.DEVNULL,
                timeout=180,
                check=False,
                start_new_session=True,
                **options,
            )
            return Run(result)
        terminal = Terminal()
        with (
            self.sent_output.open("w", encoding="utf-8") as output,
            self.sent_errors.open("w", encoding="utf-8") as errors,
        ):
            process = subprocess.Popen(
                [sys.executable, str(self.launcher), terminal.name, *command],
                env=environment,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=errors,
                **options,
            )
            self.terminal_process = process
            try:
                on_terminal(terminal)
                self.wait_while_reading(terminal, process, 180)
            finally:
                # A test that stopped early, by a failed assertion, does not leave the installer
                # waiting on its terminal.
                if process.poll() is None:
                    process.kill()
                self.wait_while_reading(terminal, process, 10)
                terminal.close()
                self.terminal_process = None
        return Run(
            subprocess.CompletedProcess(
                command,
                process.returncode,
                self.sent_output.read_text(encoding="utf-8"),
                self.sent_errors.read_text(encoding="utf-8"),
            )
        )

    @staticmethod
    def wait_while_reading(
        terminal: Terminal, process: subprocess.Popen[bytes], seconds: float
    ) -> None:
        """Wait for the installer to end, reading its terminal while waiting: on some systems
        (macOS among them) a process whose terminal still holds what it wrote there does not
        finish ending until that is read."""
        deadline = time.monotonic() + seconds
        while process.poll() is None:
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(process.args, seconds)
            terminal.drain(0.2)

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


def cluster_whose_machine_lacks_the_toolkit(rig: Installer) -> None:
    """A cluster with a GPU node and the device plugin running; this machine has a GPU and Docker
    but no NVIDIA container toolkit. The installation does not need it here: the GPU pods run
    on the cluster's GPU nodes, so the offer of the toolkit is one the owner may decline."""
    server_with_compose(rig, toolkit=False)
    precheck.answering_cluster(
        rig, nodes=precheck.NODES_WITH_A_GPU_NODE, pods=precheck.PODS_WITH_THE_DEVICE_PLUGIN
    )
    answer_the_cluster(rig)


def cluster_without_the_device_plugin(rig: Installer) -> None:
    """A cluster with a GPU node on which the NVIDIA device plugin does not run: installing the
    variant with the GPU stack needs it, and the installer offers to install it."""
    precheck.linux_host(rig)
    precheck.docker_with_the_toolkit(rig)
    precheck.answering_cluster(
        rig, nodes=precheck.NODES_WITH_A_GPU_NODE, pods=precheck.PODS_WITHOUT_THE_DEVICE_PLUGIN
    )
    precheck.reachable_network(rig)
    answer_the_cluster(rig)


#: How the installer asks the cluster for its nodes when it imports the images into each of
#: them, one line a node: its name, its address, its architecture, whether it is Ready, and the
#: container runtime it runs.
NODES_WITH_ADDRESSES = (
    "node-1|10.0.0.11|amd64|True|containerd://1.7.22\n"
    "gpu-1|10.0.0.12|amd64|True|containerd://1.7.22\n"
)


def answer_the_nodes(rig: Installer, nodes: str = NODES_WITH_ADDRESSES) -> None:
    """What kubectl answers when the installer asks for the cluster's nodes and their addresses:
    the precheck's own question about the nodes is answered as it always is."""
    rig.stub("kubectl", ["get", "nodes", "-o"], nodes)


def digest_of(name: str) -> str:
    """The digest of an image as a package records it: made from its name, so that a test knows
    it without asking Docker."""
    return f"sha256:{hashlib.sha256(name.encode()).hexdigest()}"


def a_package(rig: Installer, **images: bytes) -> Path:
    """The images directory of an offline package: each image as a file, and the record of them
    the builder writes (name, digest, file and the file's checksum)."""
    directory = rig.root / "package" / "images"
    directory.mkdir(parents=True)
    lines = []
    for name, content in images.items():
        file = f"{name.replace('/', '-').replace(':', '-')}.tar"
        (directory / file).write_bytes(content)
        lines.append(f"{name} {digest_of(name)} {file} {hashlib.sha256(content).hexdigest()}\n")
    (directory / "images.txt").write_text(
        "# 离线包的镜像清单：镜像名 摘要 镜像文件 文件的 sha256\n" + "".join(lines),
        encoding="utf-8",
    )
    return directory


def imports_into_nodes(calls: Sequence[Sequence[str]]) -> list[Sequence[str]]:
    """The calls by which a node's runtime was given an image, through ssh or on this machine."""
    return [
        call
        for call in calls
        if call[0] == "ssh" or (call[0] in {"ctr", "docker"} and {"load", "import"} & set(call[1:]))
    ]


def when(calls: Sequence[Sequence[str]], *commands: Sequence[str]) -> dict[str, list[int]]:
    """Where in the record of the calls each of these commands is: by the command and its words,
    the places of the calls that begin with them."""
    places: dict[str, list[int]] = {" ".join(command): [] for command in commands}
    for index, call in enumerate(calls):
        for command in commands:
            if call[: len(command)] == list(command):
                places[" ".join(command)].append(index)
    return places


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


def sleeping_answers_at_once(rig: Installer) -> None:
    """Make ``sleep`` on the rig's PATH return at once, and record that it was asked: where the
    installer waits, it waits with sleep, and a test that waited with it would take as long as the
    owner does. Only for runs that do not run the precheck, which keeps its own time limits with
    the real sleep."""
    (rig.bin / "sleep").unlink()
    (rig.bin / "sleep").symlink_to("stub")


def assert_store_is_copied_out_of_an_idling_pod(calls: Sequence[Sequence[str]]) -> None:
    """The store is read out of a pod that mounts its claim and keeps running. The gateway is
    stopped first; the pod is created and waited for until it runs; only then does kubectl run
    the tar in it. A pod that ran the tar as its own command would write the store to its own log
    and end at once, and nothing was applied before the gateway was stopped."""
    asked = calls_matching(calls, "kubectl")

    def position(*prefix: str) -> int:
        found = [
            index for index, call in enumerate(asked) if call[1 : len(prefix) + 1] == list(prefix)
        ]
        assert found, f"kubectl was not asked to {' '.join(prefix)}: {asked}"
        return found[0]

    stopped = position("-n", "wsim", "scale", "deployment/wsim-gateway", "--replicas=0")
    created = position("-n", "wsim", "run", COPY_POD)
    running = position("-n", "wsim", "wait", "--for=condition=Ready", f"pod/{COPY_POD}")
    read_out = position("-n", "wsim", "exec", COPY_POD)
    assert stopped < created < running < read_out, [call[1:] for call in asked]
    # What runs in the pod comes after the separator of kubectl exec.
    command = asked[read_out]
    assert command[command.index("--") + 1 :] == TAR_COMMAND, command
    assert not [call for call in asked[:stopped] if "apply" in call]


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


def test_the_record_of_the_installation_gives_the_cluster_version_as_the_precheck_did(
    tmp_path: Path,
) -> None:
    # What the precheck found about the cluster is written into the record of the installation
    # for the runs that follow (ADR-0016): the server's version as the precheck gave it, with no
    # blank carried over from the report's line.
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)

    run = rig.install("install", settings=write_settings(rig))

    assert run.status == 0, run.text
    assert record(rig.output / "install.record")["CLUSTER_VERSION"] == "v1.31.2"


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
    # The engine's image comes from the same registry as the gateway's: the nodes fetch both.
    engine_image = f"registry.internal:5000/wsim/ns3-lena:5.4@{digest}"
    # Both ways run the same image, named with the registry the settings give, and start the
    # gateway with the same certificate and the same two options that name the engine service.
    pod = gateway_pod(objects)
    assert pod["containers"][0]["image"] == image
    assert pod["containers"][0]["args"][-8:] == [
        "--tls-certfile",
        "/etc/wsim/tls/tls.crt",
        "--tls-keyfile",
        "/etc/wsim/tls/tls.key",
        *ENGINE_OPTIONS,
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
        *ENGINE_OPTIONS,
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
    assert installation["ENGINE_IMAGE"] == engine_image
    assert installation["ENGINE_IMAGE_DIGEST"] == digest
    assert installation["CLUSTER_VERSION"] == "v1.31.2"
    assert installation["INSTALLED"] == "no"
    assert "控制台地址：https://wsim.example.org" in run.text
    assert_never_builds(rig)


def test_the_engine_is_installed_under_the_registry_the_settings_name(tmp_path: Path) -> None:
    # Images come from a registry: the nodes fetch the engine's image from it as they fetch the
    # gateway's, so it is named under the registry in everything the installer writes.
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    image = f"wsim/ns3-lena:5.4@sha256:{'b2' * 32}"

    run = rig.install(
        "install",
        "--dry-run",
        settings=write_settings(rig, REGISTRY="registry.internal:5000", ENGINE_IMAGE=image),
    )

    assert run.status == 0, run.text
    named = f"registry.internal:5000/{image}"
    objects = documents(rig.output / "kubernetes.yaml")
    engine = object_named(objects, "Deployment", "wsim-engine")["spec"]["template"]["spec"]
    assert engine["containers"][0]["image"] == named
    compose = yaml.safe_load((rig.output / "compose.yaml").read_text(encoding="utf-8"))
    assert compose["services"]["engine"]["image"] == named
    assert record(rig.output / "install.record")["ENGINE_IMAGE"] == named


def test_a_selfcheck_of_an_installation_with_the_engine_waits_for_the_engine_too(
    tmp_path: Path,
) -> None:
    # The record of the installation names the engine; a selfcheck, which reads the record and
    # not the settings, waits for the engine's rollout as an installation does.
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    image = f"wsim/ns3-lena:5.4@sha256:{'e5' * 32}"
    assert rig.install("install", settings=write_settings(rig, ENGINE_IMAGE=image)).status == 0
    before = len(rig.calls())

    check = rig.install("selfcheck")

    assert check.status == 0, check.text
    waited = calls_matching(rig.calls()[before:], "kubectl", *IN_NAMESPACE, "rollout", "status")
    assert [call[-2] for call in waited] == [
        "deployment/wsim-gateway",
        "deployment/wsim-engine",
    ], waited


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
    # The engine mounts the work directory where the gateway mounts it, and starts its service
    # on it: the socket the gateway is told of is in that directory.
    assert engine["containers"][0]["args"] == ["serve", "--work-dir", WORK_DIRECTORY]
    assert engine["containers"][0]["volumeMounts"][0]["mountPath"] == WORK_DIRECTORY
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


def test_the_work_directory_the_gateway_shares_with_the_engine_is_outside_the_store(
    tmp_path: Path,
) -> None:
    # The copy of the store, made before an upgrade and by backup, is the store's volume alone.
    # The work directory the engine and the gateway exchange files through is another volume. The
    # gateway mounts it outside the store, so that nothing of the engine's work lies in the store
    # and no copy of the store carries any of it; the tar that reads the store stays on the store's
    # own filesystem, so nothing mounted within it would be carried along either.
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    image = f"wsim/ns3-lena:5.4@sha256:{'d4' * 32}"

    run = rig.install("install", "--dry-run", settings=write_settings(rig, ENGINE_IMAGE=image))

    assert run.status == 0, run.text
    assert not WORK_DIRECTORY.startswith("/var/lib/wsim/"), WORK_DIRECTORY
    container = gateway_pod(documents(rig.output / "kubernetes.yaml"))["containers"][0]
    assert container["args"][-4:] == ENGINE_OPTIONS
    assert {mount["name"]: mount["mountPath"] for mount in container["volumeMounts"]} == {
        "store": "/var/lib/wsim",
        "engine-work": WORK_DIRECTORY,
    }
    compose = yaml.safe_load((rig.output / "compose.yaml").read_text(encoding="utf-8"))
    gateway = compose["services"]["gateway"]
    assert gateway["command"][-4:] == ENGINE_OPTIONS
    assert gateway["volumes"] == ["wsim-store:/var/lib/wsim", f"wsim-engine-work:{WORK_DIRECTORY}"]
    assert compose["services"]["engine"]["volumes"] == [f"wsim-engine-work:{WORK_DIRECTORY}"]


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
    cluster_without_the_device_plugin(rig)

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


#: How the installer asks for an answer on a terminal.
THE_PROMPT = "输入 y 安装，其他任何回答都不安装 [y/N] "


@pytest.mark.parametrize("typed", ["y\n", "n\n"])
def test_the_question_for_consent_is_asked_on_the_terminal_when_the_output_goes_to_a_file(
    tmp_path: Path, typed: str
) -> None:
    # The README's command sends the output to a file. The prompt by which the installer asks
    # consent to install the NVIDIA device plugin is not written there, where nobody would see it
    # while the installer waits for an answer: it is written to the terminal, the answer is typed
    # on the terminal, and the file says what was asked and what was answered.
    rig = Installer(tmp_path)
    cluster_without_the_device_plugin(rig)
    while_waiting: dict[str, object] = {}

    def answer(terminal: Terminal) -> None:
        while_waiting["on the terminal"] = terminal.read_until(THE_PROMPT.encode()).decode(
            "utf-8", "replace"
        )
        # The installer waits for the answer: nothing was changed before it.
        while_waiting["changed"] = rig.changing_calls()
        while_waiting["in the file"] = rig.sent_output.read_text(encoding="utf-8")
        # There is a question to answer only if it reached the terminal.
        assert THE_PROMPT in str(while_waiting["on the terminal"]), while_waiting
        terminal.write(typed)

    run = rig.install("install", settings=write_settings(rig, VARIANT="gpu"), on_terminal=answer)

    assert THE_PROMPT in str(while_waiting["on the terminal"]), while_waiting
    assert "NVIDIA 设备插件" in str(while_waiting["on the terminal"]), while_waiting
    assert while_waiting["changed"] == [], while_waiting
    # The prompt is the terminal's alone: the owner is asked there. The question itself is in the
    # file too, before the answer, so that whoever reads the file knows what was consented to.
    assert THE_PROMPT not in str(while_waiting["in the file"]), while_waiting
    assert "是否由安装程序现在安装" in str(while_waiting["in the file"]), while_waiting
    assert THE_PROMPT not in run.text, run.text
    applied = [call[2:] for call in calls_matching(rig.calls(), "kubectl", "apply")]
    if typed.startswith("y"):
        assert "回答：是" in run.text, run.text
        assert "设备插件已经安装" in run.text and "重新运行" in run.text, run.text
        assert applied == [["-f", SETTINGS["DEVICE_PLUGIN_MANIFEST"]]], applied
    else:
        assert "回答：否" in run.text, run.text
        assert "没有安装" in run.text and "NVIDIA 设备插件" in run.text, run.text
        assert applied == [], applied
    assert run.status != 0, run.text


def test_an_offer_the_installation_does_not_need_is_declined_on_the_terminal_and_it_goes_on(
    tmp_path: Path,
) -> None:
    # The owner says no on the terminal to an offer the installation does not need: nothing is
    # installed for the GPU, and the installation goes on to its end.
    rig = Installer(tmp_path)
    cluster_whose_machine_lacks_the_toolkit(rig)

    def decline(terminal: Terminal) -> None:
        assert THE_PROMPT.encode() in terminal.read_until(THE_PROMPT.encode()), terminal.shown
        terminal.write("n\n")

    run = rig.install("install", settings=write_settings(rig), on_terminal=decline)

    assert run.status == 0, run.text
    assert "回答：否" in run.text and "没有安装" in run.text, run.text
    assert installations(rig.calls()) == [], installations(rig.calls())
    assert record(rig.output / "install.record")["INSTALLED"] == "yes"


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


def test_an_old_driver_does_not_stop_an_installation_of_the_variant_without_the_gpu_stack(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig, driver="535.183.06")

    run = rig.install("install", settings=write_settings(rig, VARIANT="cpu"))

    # The variant without the GPU stack uses no NVIDIA driver, so an old one is no reason to stop.
    assert run.status == 0, run.text
    assert record(rig.output / "install.record")["VARIANT"] == "cpu"
    assert gateway_pod(documents(rig.output / "kubernetes.yaml"))["containers"][0]["image"] == (
        "wsim-gateway:local"
    )
    # The driver is still reported, as a note and not as a stop.
    assert "535.183.06" in run.text and "安装没有完成" not in run.text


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


def test_check_says_the_installation_can_start_when_only_an_offer_remains_that_it_does_not_need(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    cluster_whose_machine_lacks_the_toolkit(rig)

    run = rig.install("check", settings=write_settings(rig))

    # The toolkit is something the installer may install with the owner's answer, not something
    # the installation needs here: check ends well and says the installer will ask about it.
    assert run.status == 0, run.text
    assert "NVIDIA 容器工具包" in run.text
    assert "安装可以开始" in run.text and "安装还不能开始" not in run.text
    assert rig.changing_calls() == [], rig.changing_calls()


def test_an_offer_the_installation_does_not_need_is_passed_over_when_it_cannot_be_honoured(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    cluster_whose_machine_lacks_the_toolkit(rig)
    # The owner answers yes beforehand, but is not root: the toolkit cannot be installed.
    rig.stub("id", ["-u"], "1000")

    run = rig.install("install", "--yes", settings=write_settings(rig))

    assert run.status == 0, run.text
    assert "警告" in run.text and "root" in run.text and "NVIDIA 容器工具包" in run.text
    assert installations(rig.calls()) == [], installations(rig.calls())
    assert [call[2:] for call in calls_matching(rig.calls(), "kubectl", "apply")] == [
        ["-f", str(rig.output / "kubernetes.yaml")],
        ["-f", str(rig.output / "administrator.secret.yaml")],
    ]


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
    # Compose never reads the secret, so the file that holds the password in clear is not left
    # behind once the installation ends.
    assert not (rig.output / "administrator.secret.yaml").exists()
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


def test_a_change_of_the_settings_carried_by_the_config_map_replaces_the_gateway_pod(
    tmp_path: Path,
) -> None:
    # The gateway reads these settings from its ConfigMap when it starts. The pod template
    # carries a digest of the map, so that a change of one setting replaces the pod: without it,
    # applying the map alone leaves the running gateway on its old settings, and an upgrade that
    # changes only a setting would be reported as done without taking effect.
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)

    def deployment() -> dict[str, Any]:
        return object_named(documents(rig.output / "kubernetes.yaml"), "Deployment", "wsim-gateway")

    settings = write_settings(rig, MAX_JOB_WORKERS="4", LOG_LEVEL="info")
    assert rig.install("install", "--dry-run", settings=settings).status == 0
    before = deployment()
    # The same settings give the same template: the pod is not replaced for nothing.
    assert rig.install("install", "--dry-run", settings=settings).status == 0
    assert deployment() == before

    assert (
        rig.install(
            "install", "--dry-run", settings=write_settings(rig, MAX_JOB_WORKERS="8")
        ).status
        == 0
    )

    after = deployment()
    annotations = after["spec"]["template"]["metadata"]["annotations"]
    assert annotations != before["spec"]["template"]["metadata"]["annotations"]
    # Nothing else in the deployment differs: the digest is what makes the change visible to the
    # cluster, and the ConfigMap holds the new value.
    del after["spec"]["template"]["metadata"]["annotations"]
    del before["spec"]["template"]["metadata"]["annotations"]
    assert after == before
    config_map = object_named(
        documents(rig.output / "kubernetes.yaml"), "ConfigMap", "wsim-gateway"
    )
    assert config_map["data"]["WSIM_MAX_JOB_WORKERS"] == "8"


def test_every_pod_template_carries_the_labels_its_selectors_find_it_by(tmp_path: Path) -> None:
    # A deployment whose selector matches no label on its pod template is refused by the cluster;
    # a service or a network policy that selects pods by a label then finds none.
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    image = f"wsim/ns3-lena:5.4@sha256:{'c3' * 32}"

    run = rig.install("install", "--dry-run", settings=write_settings(rig, ENGINE_IMAGE=image))

    assert run.status == 0, run.text
    objects = documents(rig.output / "kubernetes.yaml")
    template_labels: dict[str, dict[str, str]] = {}
    for name in ("wsim-gateway", "wsim-engine"):
        deployment = object_named(objects, "Deployment", name)
        template = deployment["spec"]["template"]
        template_labels[name] = template["metadata"]["labels"]
        assert template_labels[name] == {
            **deployment["spec"]["selector"]["matchLabels"],
            "app.kubernetes.io/part-of": "wsim",
        }
        assert set(template) == {"metadata", "spec"}, list(template)
    assert object_named(objects, "Service", "wsim-gateway")["spec"]["selector"] == {
        key: template_labels["wsim-gateway"][key] for key in ("app.kubernetes.io/name",)
    }
    assert object_named(objects, "NetworkPolicy", "wsim-engine")["spec"]["podSelector"] == {
        "matchLabels": {
            "app.kubernetes.io/name": template_labels["wsim-engine"]["app.kubernetes.io/name"]
        }
    }


def test_image_archives_are_imported_into_this_machines_runtime_before_anything_is_applied(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    server_with_compose(rig)
    archives = tmp_path / "images"
    archives.mkdir()
    names = ("wsim-gateway-gpu.tar", "wsim-engine.tar.gz")
    for name in names:
        (archives / name).write_text("an image, as an archive\n", encoding="utf-8")
    rig.stub("docker", ["load"], "Loaded image: wsim-gateway:gpu")
    settings = write_settings(rig, IMAGE_ARCHIVES=str(archives))

    # A dry run imports nothing.
    dry = rig.install("install", "--dry-run", settings=settings)
    assert dry.status == 0, dry.text
    assert not calls_matching(rig.calls(), "docker", "load")

    run = rig.install("install", settings=settings)

    assert run.status == 0, run.text
    calls = rig.calls()
    loaded = [call for call in calls if call[0] == "docker" and "load" in call]
    assert [call[3] for call in loaded] == [str(archives / name) for name in names], loaded
    assert all(call[2] == "-i" for call in loaded), loaded
    # Every archive is imported into this machine's Docker before the platform is started, and
    # nothing is built or pulled.
    started = [
        index
        for index, call in enumerate(calls)
        if call[:2] == ["docker", "compose"] and "up" in call
    ]
    assert max(calls.index(call) for call in loaded) < started[0]
    assert not [call for call in calls if "pull" in call[1:]]
    assert record(rig.output / "install.record")["IMAGES"] == "archives"
    assert_never_builds(rig)


def test_image_archives_are_imported_into_a_nodes_containerd_and_the_other_nodes_are_named(
    tmp_path: Path,
) -> None:
    # A machine that is a node of the cluster: containerd with its tool ctr, and no Docker.
    rig = Installer(tmp_path)
    precheck.linux_host(rig)
    precheck.gpu_on_the_host(rig, "595.45.04")
    rig.stub("containerd", ["--version"], "containerd github.com/containerd/containerd/v2 2.0.0")
    rig.stub("nvidia-ctk", ["--version"], "NVIDIA Container Toolkit CLI version 1.17.5")
    precheck.answering_cluster(
        rig, nodes=precheck.NODES_WITH_A_GPU_NODE, pods=precheck.PODS_WITH_THE_DEVICE_PLUGIN
    )
    precheck.reachable_network(rig)
    answer_the_cluster(rig)
    archives = tmp_path / "images"
    archives.mkdir()
    (archives / "wsim-gateway-gpu.tar").write_text("an image, as an archive\n", encoding="utf-8")
    settings = write_settings(rig, IMAGE_ARCHIVES=str(archives))

    # Without a runtime to import into, the check says so and nothing can start.
    refused = rig.install("check", settings=settings)
    assert refused.status == 1, refused.text
    assert "导入" in refused.text and rig.changing_calls() == []

    rig.stub("ctr", ["--version"], "ctr github.com/containerd/containerd/v2 2.0.0")
    rig.stub("ctr", ["-n", "k8s.io", "images", "import"], "unpacking wsim-gateway:gpu...done")
    run = rig.install("install", settings=settings)

    assert run.status == 0, run.text
    imported = [call for call in rig.calls() if call[0] == "ctr" and "import" in call]
    assert imported == [
        ["ctr", "-n", "k8s.io", "images", "import", str(archives / "wsim-gateway-gpu.tar")]
    ]
    applied = next(
        index for index, call in enumerate(rig.calls()) if call[:2] == ["kubectl", "apply"]
    )
    assert rig.calls().index(imported[0]) < applied
    # The installer reaches this machine alone: the owner is told to import the same archives
    # into every other node, by the same command.
    assert "ctr -n k8s.io images import" in run.text and "其他每一个节点" in run.text


def test_image_archives_that_cannot_be_read_are_refused_before_anything_runs(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)

    missing = rig.install("install", settings=write_settings(rig, IMAGE_ARCHIVES="/no/such/dir"))
    assert missing.status == 2, missing.text
    assert "IMAGE_ARCHIVES" in missing.text
    empty = tmp_path / "empty"
    empty.mkdir()
    nothing = rig.install("install", settings=write_settings(rig, IMAGE_ARCHIVES=str(empty)))
    assert nothing.status == 2, nothing.text
    assert "镜像文件" in nothing.text
    # The archives bring the images in by import or, with a registry, by push: a directory
    # without an image file is refused either way, before the precheck runs.
    both = rig.install(
        "install", settings=write_settings(rig, IMAGE_ARCHIVES=str(empty), REGISTRY="r:5000")
    )
    assert both.status == 2, both.text
    assert rig.calls() == [], "the settings are read before the precheck runs"


def test_images_are_imported_into_the_runtime_of_each_node_and_no_registry(tmp_path: Path) -> None:
    # A server without the internet whose cluster has two nodes, one with containerd and one
    # with Docker. The owner names the user by which the nodes are reached, and the installer
    # gives the runtime of each node every image file of the package (Q41). No registry is in it.
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    gateway, engine = b"the gateway with the GPU stack\n", b"the engine\n"
    images = a_package(rig, **{"wsim-gateway:gpu": gateway, "wsim/ns3-lena:5.4": engine})
    answer_the_nodes(
        rig,
        "node-1|10.0.0.11|amd64|True|containerd://1.7.22\n"
        "gpu-1|10.0.0.12|amd64|True|docker://24.0.9\n",
    )
    rig.stub("ssh", ["-o", "BatchMode=yes"], "unpacking wsim-gateway:gpu...done")
    settings = write_settings(rig, IMAGE_ARCHIVES=str(images), NODE_SSH_USER="root")

    run = rig.install("install", settings=settings)

    assert run.status == 0, run.text
    asked = calls_matching(rig.calls(), "ssh")
    assert [(call[4], call[5]) for call in asked] == [
        ("root@10.0.0.11", "ctr -n k8s.io images import -"),
        ("root@10.0.0.11", "ctr -n k8s.io images import -"),
        ("root@10.0.0.12", "docker load"),
        ("root@10.0.0.12", "docker load"),
    ], asked
    # ssh is never asked for a password: the image file is what the node reads.
    assert all(call[1:4] == ["-o", "BatchMode=yes", "-T"] for call in asked), asked
    assert [call[-1] for call in rig.fed() if call[0] == "ssh"] == [
        "the gateway with the GPU stack",
        "the engine",
        "the gateway with the GPU stack",
        "the engine",
    ], rig.fed()
    # No registry is called, and nothing is imported into this machine: the nodes alone.
    assert not [call for call in rig.calls() if "push" in call[1:] or "pull" in call[1:]]
    assert imports_into_nodes(rig.calls()) == asked
    # All of it before anything is applied to the cluster.
    positions = when(rig.calls(), ["ssh"], ["kubectl", "apply"])
    assert (
        positions["ssh"]
        and positions["kubectl apply"]
        and max(positions["ssh"]) < min(positions["kubectl apply"])
    )
    for node in ("node-1", "10.0.0.11", "gpu-1", "10.0.0.12"):
        assert node in run.text, node
    assert record(rig.output / "install.record")["IMAGES"] == "archives"
    assert_never_builds(rig)


def test_nodes_that_cannot_run_the_platform_are_passed_over_and_named(tmp_path: Path) -> None:
    # The platform's images are built for x86_64, and a pod is placed on a node that is Ready
    # only: the others are given nothing, and the owner is told.
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    images = a_package(rig, **{"wsim-gateway:gpu": b"the gateway with the GPU stack\n"})
    answer_the_nodes(
        rig,
        "node-1|10.0.0.11|amd64|True|containerd://1.7.22\n"
        "arm-1|10.0.0.13|arm64|True|containerd://1.7.22\n"
        "old-1|10.0.0.14|amd64|False|containerd://1.7.22\n",
    )
    rig.stub("ssh", ["-o", "BatchMode=yes"], "")
    settings = write_settings(rig, IMAGE_ARCHIVES=str(images), NODE_SSH_USER="root")

    run = rig.install("install", settings=settings)

    assert run.status == 0, run.text
    assert [call[4] for call in calls_matching(rig.calls(), "ssh")] == ["root@10.0.0.11"]
    assert "arm-1" in run.text and "old-1" in run.text and "跳过" in run.text


def test_a_node_that_cannot_be_reached_is_named_and_nothing_is_applied(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    images = a_package(rig, **{"wsim-gateway:gpu": b"the gateway with the GPU stack\n"})
    answer_the_nodes(rig)
    rig.stub(
        "ssh",
        ["-o", "BatchMode=yes", "-T", "root@10.0.0.12"],
        "",
        status=255,
        error="ssh: connect to host 10.0.0.12 port 22: No route to host",
    )
    settings = write_settings(rig, IMAGE_ARCHIVES=str(images), NODE_SSH_USER="root")

    run = rig.install("install", settings=settings)

    assert run.status == 1, run.text
    # The node that could not be reached is named, with what ssh said and what to do next.
    assert "gpu-1" in run.text and "10.0.0.12" in run.text and "No route to host" in run.text
    assert "下一步：" in run.text
    assert not [call for call in rig.calls() if call[:2] == ["kubectl", "apply"]]


def test_images_are_pushed_to_the_registry_and_no_node_is_imported(tmp_path: Path) -> None:
    # The other way of an offline server (Q41): a registry the cluster reaches. The installer
    # loads each image file into this machine's Docker to push it from there; the nodes fetch
    # the images from the registry, and none of them is imported into.
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    images = a_package(rig, **{"wsim-gateway:gpu": b"the gateway with the GPU stack\n"})
    rig.stub("docker", ["load"], "Loaded image: wsim-gateway:gpu")
    rig.stub(
        "docker",
        ["image", "inspect", "--format", "{{.Id}}", "wsim-gateway:gpu"],
        digest_of("wsim-gateway:gpu"),
    )
    rig.stub("docker", ["tag"], "")
    rig.stub("docker", ["push"], "digest: sha256:7b1c size: 5295")
    settings = write_settings(rig, IMAGE_ARCHIVES=str(images), REGISTRY="registry.internal:5000")

    run = rig.install("install", settings=settings)

    assert run.status == 0, run.text
    assert calls_matching(rig.calls(), "docker", "load") == [
        ["docker", "load", "-i", str(images / "wsim-gateway-gpu.tar")]
    ]
    assert calls_matching(rig.calls(), "docker", "tag") == [
        ["docker", "tag", "wsim-gateway:gpu", "registry.internal:5000/wsim-gateway:gpu"]
    ]
    assert calls_matching(rig.calls(), "docker", "push") == [
        ["docker", "push", "registry.internal:5000/wsim-gateway:gpu"]
    ]
    # No node's runtime is given the images, and nothing is pulled here.
    assert imports_into_nodes(rig.calls()) == [
        ["docker", "load", "-i", str(images / "wsim-gateway-gpu.tar")]
    ]
    assert not [call for call in rig.calls() if "pull" in call[1:]]
    pod = gateway_pod(documents(rig.output / "kubernetes.yaml"))
    assert pod["containers"][0]["image"] == "registry.internal:5000/wsim-gateway:gpu"
    assert record(rig.output / "install.record")["IMAGES"] == "pushed"
    # The images are in the registry before the cluster is applied, to fetch them from it.
    positions = when(rig.calls(), ["docker", "push"], ["kubectl", "apply"])
    assert positions["docker push"] and positions["kubectl apply"]
    assert max(positions["docker push"]) < min(positions["kubectl apply"])
    assert_never_builds(rig)


def test_an_image_the_settings_name_that_the_package_does_not_hold_is_named_and_nothing_is_imported(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    images = a_package(rig, **{"wsim-gateway:gpu": b"the gateway with the GPU stack\n"})
    answer_the_nodes(rig)
    rig.stub("ssh", ["-o", "BatchMode=yes"], "")
    # The variant without the GPU stack is asked for, and the package holds the other one only.
    settings = write_settings(rig, VARIANT="cpu", IMAGE_ARCHIVES=str(images), NODE_SSH_USER="root")

    checked = rig.install("check", settings=settings)
    refused = rig.install("install", settings=settings)

    for run in (checked, refused):
        assert run.status == 1, run.text
        assert "wsim-gateway:local" in run.text and "离线包" in run.text
    assert imports_into_nodes(rig.calls()) == []
    assert rig.changing_calls() == [], rig.changing_calls()


def test_an_image_file_that_does_not_match_its_record_is_named_and_nothing_is_imported(
    tmp_path: Path,
) -> None:
    # The package was damaged on its way to the server: the file is not what the builder
    # recorded, and nothing is imported from it.
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    images = a_package(rig, **{"wsim-gateway:gpu": b"the image file as it was made\n"})
    (images / "wsim-gateway-gpu.tar").write_bytes(b"the image file, damaged on its way\n")
    answer_the_nodes(rig)
    rig.stub("ssh", ["-o", "BatchMode=yes"], "")
    settings = write_settings(rig, IMAGE_ARCHIVES=str(images), NODE_SSH_USER="root")

    run = rig.install("install", settings=settings)

    assert run.status == 1, run.text
    assert "wsim-gateway-gpu.tar" in run.text and "下一步：" in run.text
    assert imports_into_nodes(rig.calls()) == []
    assert rig.changing_calls() == [], rig.changing_calls()


def test_an_image_imported_into_this_machines_docker_is_held_against_the_digest_the_package_records(
    tmp_path: Path,
) -> None:
    # Without a user for the nodes the images are imported into this machine alone; where that
    # is Docker, what was loaded is held against the digest the package records.
    rig = Installer(tmp_path)
    server_with_compose(rig)
    images = a_package(rig, **{"wsim-gateway:gpu": b"the gateway with the GPU stack\n"})
    rig.stub("docker", ["load"], "Loaded image: wsim-gateway:gpu")
    rig.stub(
        "docker",
        ["image", "inspect", "--format", "{{.Id}}", "wsim-gateway:gpu"],
        "sha256:" + "0" * 64,
    )
    settings = write_settings(rig, IMAGE_ARCHIVES=str(images))

    other = rig.install("install", settings=settings)

    assert other.status == 1, other.text
    assert "wsim-gateway:gpu" in other.text and digest_of("wsim-gateway:gpu") in other.text
    assert not [call for call in rig.calls() if call[:3] == ["docker", "compose", "up"]]

    rig.stub(
        "docker",
        ["image", "inspect", "--format", "{{.Id}}", "wsim-gateway:gpu"],
        digest_of("wsim-gateway:gpu"),
    )
    run = rig.install("install", settings=settings)

    assert run.status == 0, run.text


def test_an_image_file_that_cannot_be_imported_into_this_machine_names_that_step(
    tmp_path: Path,
) -> None:
    # The import into this machine is a step of its own in what the installer writes, as the
    # import into the nodes and the push are: when a file cannot be imported, the failure names
    # that step, and not the one before it.
    rig = Installer(tmp_path)
    server_with_compose(rig)
    images = a_package(rig, **{"wsim-gateway:gpu": b"the gateway with the GPU stack\n"})
    rig.stub("docker", ["load"], "", status=1, error="Error processing tar file: unexpected EOF")
    settings = write_settings(rig, IMAGE_ARCHIVES=str(images))

    refused = rig.install("install", settings=settings)

    assert refused.status == 1, refused.text
    assert "== 导入镜像 ==" in refused.text
    assert "失败的一步：导入镜像" in refused.text and "unexpected EOF" in refused.text
    assert not [call for call in rig.calls() if call[:3] == ["docker", "compose", "up"]]


def test_images_are_pushed_by_docker_where_the_machine_also_has_ctr(tmp_path: Path) -> None:
    # A server that is a node of the cluster as well has ctr beside Docker. ctr imports into a
    # node's runtime; the push is made by Docker alone, and it is not refused because ctr is there.
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    rig.stub("ctr", ["--version"], "ctr github.com/containerd/containerd/v2 2.0.0")
    rig.stub("ctr", ["-n", "k8s.io", "images", "import"], "unpacking wsim-gateway:gpu...done")
    images = a_package(rig, **{"wsim-gateway:gpu": b"the gateway with the GPU stack\n"})
    rig.stub("docker", ["load"], "Loaded image: wsim-gateway:gpu")
    rig.stub(
        "docker",
        ["image", "inspect", "--format", "{{.Id}}", "wsim-gateway:gpu"],
        digest_of("wsim-gateway:gpu"),
    )
    rig.stub("docker", ["tag"], "")
    rig.stub("docker", ["push"], "digest: sha256:7b1c size: 5295")
    settings = write_settings(rig, IMAGE_ARCHIVES=str(images), REGISTRY="registry.internal:5000")

    checked = rig.install("check", settings=settings)
    run = rig.install("install", settings=settings)

    assert checked.status == 0, checked.text
    assert run.status == 0, run.text
    assert calls_matching(rig.calls(), "docker", "push") == [
        ["docker", "push", "registry.internal:5000/wsim-gateway:gpu"]
    ]
    # Nothing is imported into a node's runtime, here or elsewhere: the nodes fetch from the
    # registry.
    assert not [call for call in rig.calls() if call[0] == "ctr" and "import" in call], rig.calls()
    assert not [call for call in rig.calls() if call[0] == "ssh"], rig.calls()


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
        assert_store_is_copied_out_of_an_idling_pod(calls)
        written = run.text.split("数据目录的副本：", 1)[1].splitlines()[0]
        assert Path(written).read_text(encoding="utf-8") == f"{TAR_STREAM}\n", written
    # The pod that copies mounts the claim and runs the gateway's own image, which has tar and
    # coreutils; it is given no token and runs as the gateway's user.
    run_call = next(
        call for call in calls_matching(rig.calls()[after_backup:], "kubectl") if "run" in call
    )
    assert run_call[run_call.index("--image") + 1] == "wsim-gateway:gpu"
    overrides = json.loads(run_call[run_call.index("--overrides") + 1])
    assert overrides["spec"]["volumes"] == [
        {"name": "store", "persistentVolumeClaim": {"claimName": "wsim-store"}}
    ]
    assert overrides["spec"]["containers"][0]["volumeMounts"] == [
        {"name": "store", "mountPath": "/var/lib/wsim"}
    ]
    # The pod idles: its own command keeps it running, and the store is read out of it by the
    # exec. A pod that ran the tar as its command would write the store to its own log and end
    # before the exec could reach it.
    assert overrides["spec"]["containers"][0]["command"] == ["sleep", "infinity"]
    for container in overrides["spec"]["containers"]:
        assert "tar" not in [*container.get("command", []), *container.get("args", [])]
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


def test_an_upgrade_copies_the_store_with_the_previous_image_and_says_the_gateway_is_down(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    assert (
        rig.install(
            "install", settings=write_settings(rig, IMAGE_GPU="wsim-gateway:gpu-1.0")
        ).status
        == 0
    )
    answer_the_cluster(rig, administrator_exists=True)
    answer_the_store_copy(rig)
    settings = write_settings(rig, IMAGE_GPU="wsim-gateway:gpu-1.1")

    upgrade = rig.install("upgrade", settings=settings)

    assert upgrade.status == 0, upgrade.text
    run_call = next(call for call in calls_matching(rig.calls(), "kubectl") if "run" in call)
    # The pod that copies the store runs the image that was installed before: it is on the node,
    # because the gateway ran it. The new image may not be there yet.
    assert run_call[run_call.index("--image") + 1] == "wsim-gateway:gpu-1.0"
    assert gateway_pod(documents(rig.output / "kubernetes.yaml"))["containers"][0]["image"] == (
        "wsim-gateway:gpu-1.1"
    )
    installation = record(rig.output / "install.record")
    assert installation["PREVIOUS_IMAGE"] == "wsim-gateway:gpu-1.0"
    assert installation["IMAGE"] == "wsim-gateway:gpu-1.1"

    # When the copy fails, the gateway has been stopped already: the installer says so, and how
    # to start the version that is still installed.
    rig.stub("kubectl", [*IN_NAMESPACE, "run"], "Error from server: NotFound", status=1)
    failed = rig.install("upgrade", settings=settings)
    assert failed.status != 0, failed.text
    assert "网关已经停止" in failed.text and "--replicas=1" in failed.text


def test_the_store_is_copied_under_docker_compose_for_a_backup_and_an_upgrade(
    tmp_path: Path,
) -> None:
    rig = Installer(tmp_path)
    server_with_compose(rig)
    settings = write_settings(rig)
    assert rig.install("install", settings=settings, password=GIVEN_PASSWORD).status == 0
    compose = " ".join(["docker", "compose", "-f", str(rig.output / "compose.yaml")])
    rig.stub("docker", ["compose", "-f", str(rig.output / "compose.yaml"), "stop"], "")
    rig.stub("docker", ["compose", "-f", str(rig.output / "compose.yaml"), "start"], "")
    rig.stub("docker", ["run"], TAR_STREAM)
    rig.stub(
        "docker",
        ["compose", "-f", str(rig.output / "compose.yaml"), "exec", "-T", "gateway"]
        + ["wsim", "gateway", "create-administrator"],
        "",
        status=1,
        error=ADMINISTRATOR_EXISTS,
    )
    installed = len(rig.calls())

    backup = rig.install("backup")
    after_backup = len(rig.calls())
    upgrade = rig.install("upgrade", settings=settings)

    assert backup.status == 0, backup.text
    assert upgrade.status == 0, upgrade.text
    # A container that mounts the store's volume runs the gateway's image, whose tar reads the
    # store's own filesystem out.
    copying = (
        "docker run --rm --user root --network none --volume wsim-store:/var/lib/wsim:ro "
        "--entrypoint tar wsim-gateway:gpu " + " ".join(TAR_COMMAND[1:])
    )
    for run, calls in (
        (backup, rig.calls()[installed:after_backup]),
        (upgrade, rig.calls()[after_backup:]),
    ):
        asked = [" ".join(call) for call in calls if call[0] == "docker"]
        # The gateway's container stops first, so that the store is copied as it lies; a container
        # that mounts the store's volume and runs the gateway's image reads it out.
        assert asked.index(f"{compose} stop gateway") < asked.index(copying), asked
        written = run.text.split("数据目录的副本：", 1)[1].splitlines()[0]
        assert Path(written).read_text(encoding="utf-8") == f"{TAR_STREAM}\n", written
    # After a backup the gateway's container runs again; after an upgrade the new gateway is
    # started by Compose once the copy is made, and nothing starts the old one.
    backup_asked = [
        " ".join(call) for call in rig.calls()[installed:after_backup] if call[0] == "docker"
    ]
    assert backup_asked[-1] == f"{compose} start gateway"
    upgrade_asked = [" ".join(call) for call in rig.calls()[after_backup:] if call[0] == "docker"]
    assert not [call for call in upgrade_asked if " start " in call], upgrade_asked
    assert upgrade_asked.index(f"{compose} up -d --wait") > upgrade_asked.index(copying)


def permissions(path: Path) -> int:
    """The permission bits of a file or directory, as ``chmod`` writes them."""
    return stat.S_IMODE(path.stat().st_mode)


def test_the_copies_of_the_store_are_readable_by_the_owner_alone(tmp_path: Path) -> None:
    # A copy of the store is the store entire: the gateway's private key, and every user's
    # record of a password. The directory of the copies and each copy in it are the owner's
    # alone, whatever permissions the run started with; a directory that a run before left
    # readable by every user is made the owner's alone too.
    rig = Installer(tmp_path)
    server_with_compose(rig)
    settings = write_settings(rig)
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
    backups = rig.output / "backups"
    backups.mkdir()
    backups.chmod(0o777)

    backup = rig.install("backup", umask=0)
    upgrade = rig.install("upgrade", settings=settings, umask=0)

    assert backup.status == 0, backup.text
    assert upgrade.status == 0, upgrade.text
    assert permissions(backups) == 0o700, oct(permissions(backups))
    for run in (backup, upgrade):
        written = Path(run.text.split("数据目录的副本：", 1)[1].splitlines()[0])
        assert written.parent == backups
        assert permissions(written) == 0o600, (written, oct(permissions(written)))


def test_under_docker_compose_a_run_without_the_administrators_password_does_not_sign_in(
    tmp_path: Path,
) -> None:
    # Docker Compose keeps no password between runs, as the cluster's secret does on Kubernetes.
    # When the store holds the administrator already and the owner gave no password, the one made
    # in this run is not the administrator's. The installer must not sign in with it: the sign-in
    # would be refused, and five refused sign-ins lock the account. It says which password to give,
    # and does not fail at registering the bundles with a next step about a password that was
    # changed in the console.
    rig = Installer(tmp_path)
    server_with_compose(rig)
    settings = write_settings(rig)
    assert rig.install("install", settings=settings, password=GIVEN_PASSWORD).status == 0
    compose = ["compose", "-f", str(rig.output / "compose.yaml")]
    rig.stub(
        "docker",
        [*compose, "exec", "-T", "gateway", "wsim", "gateway", "create-administrator"],
        "",
        status=1,
        error=ADMINISTRATOR_EXISTS,
    )
    rig.stub("docker", [*compose, "stop"], "")
    rig.stub("docker", ["run"], TAR_STREAM)

    def registrations(calls: Sequence[Sequence[str]]) -> list[Sequence[str]]:
        return running(calls, REGISTRATION_PROGRAM)

    # An installation run again without the password: the administrator exists, and the installer
    # has no password of it. It stops and says which password to give. It never signs in, and the
    # password it made in this run is not shown as the administrator's.
    before = len(rig.calls())
    again = rig.install("install", settings=settings)
    assert again.status != 0, again.text
    assert "已经存在" in again.text and "WSIM_ADMIN_PASSWORD" in again.text
    assert "控制台里改过" not in again.text, again.text
    assert "只显示这一次，请立即保存" not in again.text, again.text
    assert registrations(rig.calls()[before:]) == []

    # With the administrator's password, the run goes on to registering the bundles.
    before = len(rig.calls())
    with_password = rig.install("install", settings=settings, password=GIVEN_PASSWORD)
    assert with_password.status == 0, with_password.text
    assert len(registrations(rig.calls()[before:])) == 1
    assert_password_is_private(with_password, rig, GIVEN_PASSWORD)

    # An upgrade without the password is not stopped by it. Before anything is changed the
    # installer says that the bundles will not be registered; it does not sign in, warns when the
    # bundles are not registered, and still writes the record of the installation.
    before = len(rig.calls())
    upgraded = rig.install("upgrade", settings=settings)
    assert upgraded.status == 0, upgraded.text
    assert registrations(rig.calls()[before:]) == []
    note = upgraded.text.index("WSIM_ADMIN_PASSWORD")
    assert note < upgraded.text.index("== 复制数据目录 =="), upgraded.text
    assert "警告" in upgraded.text and "预设包没有注册" in upgraded.text, upgraded.text
    assert "控制台里改过" not in upgraded.text, upgraded.text
    assert record(rig.output / "install.record")["INSTALLED"] == "yes"


#: How a program the installer runs in the gateway's container is kept in the installer: read
#: into a variable from a document that ends with a line PROGRAM.
PROGRAM = re.compile(r"IFS= read -r -d '' (\w+) <<'PROGRAM' \|\| true\n(.*?)\nPROGRAM\n", re.DOTALL)


def programs_in(text: str) -> dict[str, str]:
    """The programs the installer keeps in a shell variable, by the variable's name."""
    return dict(PROGRAM.findall(text))


def test_the_programs_run_in_the_gateway_are_python_that_compiles() -> None:
    programs = programs_in(INSTALLER.read_text(encoding="utf-8"))

    assert set(programs) == {"REGISTER_PRESETS", "CONFIRM_GPU", "CONFIRM_STORE"}, list(programs)
    for name, source in programs.items():
        compile(source, name, "exec")
    # The stubs tell the programs apart by their first words.
    assert programs["REGISTER_PRESETS"].startswith(REGISTRATION_PROGRAM)
    assert programs["CONFIRM_GPU"].startswith(GPU_PROGRAM)
    assert programs["CONFIRM_STORE"].startswith(STORE_PROGRAM)


def free_port() -> int:
    """A port of this machine that nothing listens on when the test asks."""
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        return int(reserved.getsockname()[1])


def pem(certificate: x509.Certificate) -> bytes:
    return certificate.public_bytes(serialization.Encoding.PEM)


def certificate_signed_by_an_authority() -> tuple[bytes, bytes, bytes]:
    """A certificate authority and a server certificate it signs, as an owner's are: the
    authority's certificate, the server's, and the server's private key, each PEM.

    The authority is not one anybody trusts: its certificate reaches a client only by being
    given to it.
    """
    now = datetime.now(UTC)
    authority_key = ec.generate_private_key(ec.SECP256R1())
    authority_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "wsim-example-authority")])
    authority = (
        x509.CertificateBuilder()
        .subject_name(authority_name)
        .issuer_name(authority_name)
        .public_key(authority_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(authority_key, hashes.SHA256())
    )
    server_key = ec.generate_private_key(ec.SECP256R1())
    signed = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "wsim.example.org")]))
        .issuer_name(authority.subject)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("wsim.example.org")]), critical=False
        )
        .sign(authority_key, hashes.SHA256())
    )
    return (
        pem(authority),
        pem(signed),
        server_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


@pytest.mark.parametrize(
    "with_the_authority",
    [
        pytest.param(False, id="the certificate the authority signed alone"),
        pytest.param(True, id="with the authority's certificate beside it"),
    ],
)
def test_the_bundles_are_registered_on_a_gateway_that_serves_the_owners_certificate(
    tmp_path: Path, with_the_authority: bool
) -> None:
    # The owner mounts a certificate of their own, which the installer hands to the gateway and
    # to the program that registers the bundles as the one certificate to trust. The file is
    # whatever the owner mounted: the certificate an authority signed, on its own or with the
    # authority's certificate beside it. The gateway is reached at 127.0.0.1, which is in no
    # certificate of the owner's, so it is trusted for what it is, not for the name it carries
    # or for who signed it. A gateway of this repository, served over TLS on this machine with
    # that certificate, stands in for the cluster's.
    rig = Installer(tmp_path)
    server_without_a_gpu(rig)
    port = free_port()
    authority_pem, signed_pem, key_pem = certificate_signed_by_an_authority()
    certificate, key = tmp_path / "tls.crt", tmp_path / "tls.key"
    certificate.write_bytes(signed_pem + authority_pem if with_the_authority else signed_pem)
    key.write_bytes(key_pem)
    with SqliteArtifactStore(tmp_path / "store") as store:
        bootstrap_administrator(store, "admin", GIVEN_PASSWORD)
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
        serving = threading.Thread(target=gateway.run, daemon=True)
        serving.start()
        deadline = time.monotonic() + 60
        while not gateway.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert gateway.started, "the gateway did not start serving"
        try:
            run = rig.install(
                "install",
                settings=write_settings(
                    rig, PORT=str(port), TLS_CERT=str(certificate), TLS_KEY=str(key)
                ),
                password=GIVEN_PASSWORD,
                python=sys.executable,
                paths={
                    "/srv/examples/presets": str(BUNDLES),
                    "/etc/wsim/tls/tls.crt": str(certificate),
                },
            )
        finally:
            gateway.should_exit = True
            serving.join(timeout=60)
        registered = {preset_id for preset_id, _, _ in store.list_presets()}

    assert run.status == 0, run.text
    assert "安装没有完成" not in run.text, run.text
    shipped = {
        load_preset_file(bundle).preset_id
        for bundle in BUNDLES.iterdir()
        if bundle.suffix in {".yaml", ".yml", ".json"}
    }
    assert registered == shipped, run.text
    # The installation is one that was completed: its record is written, so that upgrade, backup
    # and selfcheck find a platform that was installed.
    assert record(rig.output / "install.record")["INSTALLED"] == "yes"
    # The gateway was started with the owner's certificate, and the program that registers the
    # bundles was told to trust the mounted file alone.
    registration = running(calls_matching(rig.calls(), "kubectl"), REGISTRATION_PROGRAM)
    assert len(registration) == 1, registration
    assert registration[0][-4:] == [
        f"https://127.0.0.1:{port}",
        "/etc/wsim/tls/tls.crt",
        "admin",
        "/srv/examples/presets",
    ], registration
    assert_password_is_private(run, rig, GIVEN_PASSWORD)


def test_the_bundles_are_registered_on_a_gateway_that_serves_over_tls(tmp_path: Path) -> None:
    # A gateway of this repository, served over TLS on this machine, stands in for the one the
    # cluster runs: the program the installer runs in the gateway's container signs in to it as
    # the administrator, registers the bundles the image ships with and signs out again.
    rig = Installer(tmp_path)
    server_without_a_gpu(rig)
    port = free_port()
    with SqliteArtifactStore(tmp_path / "store") as store:
        bootstrap_administrator(store, "admin", GIVEN_PASSWORD)
        certificate, key = ensure_certificate(tmp_path / "tls")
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
        serving = threading.Thread(target=gateway.run, daemon=True)
        serving.start()
        deadline = time.monotonic() + 60
        while not gateway.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert gateway.started, "the gateway did not start serving"
        try:
            run = rig.install(
                "install",
                settings=write_settings(rig, PORT=str(port)),
                password=GIVEN_PASSWORD,
                python=sys.executable,
                paths={
                    "/srv/examples/presets": str(BUNDLES),
                    "/var/lib/wsim/tls/cert.pem": str(certificate),
                },
            )
        finally:
            gateway.should_exit = True
            serving.join(timeout=60)
        registered = {preset_id for preset_id, _, _ in store.list_presets()}

    assert run.status == 0, run.text
    shipped = {
        load_preset_file(bundle).preset_id
        for bundle in BUNDLES.iterdir()
        if bundle.suffix in {".yaml", ".yml", ".json"}
    }
    assert registered == shipped, run.text
    assert_password_is_private(run, rig, GIVEN_PASSWORD)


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


def test_an_upgrade_without_an_installation_record_brings_no_image_in(tmp_path: Path) -> None:
    # The record of the installation is read before anything is changed. An upgrade with no
    # platform to upgrade does not import the images the settings name, although bringing them in
    # is the first thing an upgrade changes.
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    images = a_package(rig, **{"wsim-gateway:gpu": b"the gateway with the GPU stack\n"})

    run = rig.install("upgrade", settings=write_settings(rig, IMAGE_ARCHIVES=str(images)))

    assert run.status != 0, run.text
    assert "安装记录" in run.text
    assert imports_into_nodes(rig.calls()) == [], rig.calls()


def test_a_dry_run_leaves_the_record_of_the_installation_as_it_is(tmp_path: Path) -> None:
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    settings = write_settings(rig)
    assert rig.install("install", settings=settings).status == 0
    installed = len(rig.calls())

    installed_again = rig.install("install", "--dry-run", settings=settings)
    upgraded = rig.install("upgrade", "--dry-run", settings=settings)

    for run in (installed_again, upgraded):
        assert run.status == 0, run.text
    # What a dry run writes is kept apart from the record of the installation, so that upgrade,
    # backup and selfcheck still find a platform that was installed.
    assert record(rig.output / "install.record")["INSTALLED"] == "yes"
    assert record(rig.output / "install.dry-run.record")["INSTALLED"] == "no"
    # Neither dry run changed anything: in particular the one of an upgrade does not stop the
    # gateway to copy the store, since nothing would start it again.
    changed = [call for call in rig.calls()[installed:] if CHANGING_COMMANDS.intersection(call[1:])]
    assert changed == [], changed
    assert not (rig.output / "backups").exists()


def test_restore_backup_and_selfcheck_have_their_entrances_in_the_one_command(
    tmp_path: Path,
) -> None:
    # Without a record of an installation, the three say what the owner has to do first.
    empty = Installer(tmp_path / "empty")
    for subcommand in ("backup", "selfcheck"):
        run = empty.install(subcommand)
        assert run.status != 0, run.text
        assert "安装记录" in run.text
    restore = empty.install("restore", str(tmp_path / "a-copy.tar"))
    assert restore.status != 0, restore.text
    assert "安装记录" in restore.text
    # restore brings back the copy it is named; without one it says how it is used.
    without_a_copy = empty.install("restore")
    assert without_a_copy.status == 2, without_a_copy.text
    assert "restore" in without_a_copy.err and "副本" in without_a_copy.err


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


def test_the_installer_runs_by_its_own_name_from_the_directory_that_holds_it(
    tmp_path: Path,
) -> None:
    # The owner copies the installer, the precheck and the settings into one directory and runs
    # `bash install.sh check` there, as the README and the usage text say. The installer then
    # finds its settings and the precheck beside it, not in a directory called install.sh.
    rig = Installer(tmp_path)
    server_with_a_gpu(rig)
    copied = rig.root / "wsim"
    copied.mkdir()
    for name in ("install.sh", "precheck.sh"):
        shutil.copy(DEPLOY / name, copied / name)
    write_settings(rig).rename(copied / "install.settings")

    run = rig.install("check", installer=Path("install.sh"), cwd=copied)

    assert run.status == 0, run.text
    assert (rig.output / "precheck-report.txt").exists()
    assert "安装需要的环境都齐全" in run.text
