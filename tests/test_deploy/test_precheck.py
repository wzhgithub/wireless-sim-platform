"""The precheck of the deployment: ``deploy/precheck.sh`` reads, changes nothing, and reports.

The script is run with a ``PATH`` that holds nothing but stubs. A stub records how it was
called and prints the answer the test left for it; the system files the script reads come
from a directory of the test's instead of the system's (``PRECHECK_SYSROOT``); and the
directory it would put temporary files in is watched. Nothing here reaches the network, a
container runtime or a cluster.

The answers are what ``uname``, ``nvidia-smi``, ``docker``, ``kubectl`` and ``curl`` print on
the machines the decision names: an x86_64 server with an RTX 5090 that runs Kubernetes
(ADR-0016), and a machine where none of it is installed.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

HERE = Path(__file__).parent
REPOSITORY = HERE.parents[1]
SCRIPT = REPOSITORY / "deploy" / "precheck.sh"
BASH = shutil.which("bash") or "/bin/bash"

#: The words by which ``kubectl`` and ``docker`` change something. The precheck may run neither.
CHANGING_COMMANDS = frozenset({"apply", "create", "delete", "run", "install", "start", "stop"})

#: Separates the arguments of one call in a stub's record.
ARGUMENT_SEPARATOR = "\x1f"

HEADINGS = ["## 主机", "## NVIDIA", "## 容器运行时", "## Kubernetes", "## 网络", "## 总结"]

CLIENT_VERSION_JSON = """{
  "clientVersion": {
    "major": "1",
    "minor": "31",
    "gitVersion": "v1.31.2",
    "gitCommit": "9fe5958a",
    "platform": "linux/amd64"
  }
}"""

SERVER_VERSION_JSON = """{
  "major": "1",
  "minor": "31",
  "gitVersion": "v1.31.2",
  "gitCommit": "9fe5958a",
  "platform": "linux/amd64"
}"""

#: One line a node: name, architecture, runtime, CPUs, memory, Ready, ``nvidia.com/gpu``, taints.
#: One node without a GPU and one with two, which carries the taint of the NVIDIA GPU Operator.
NODES_WITH_A_GPU_NODE = (
    "node-1|amd64|containerd://1.7.22|32|128Gi|True||\n"
    "gpu-1|amd64|containerd://1.7.22|64|256Gi|True|2|nvidia.com/gpu=:NoSchedule \n"
)

#: One line a pod: namespace, name, phase, node.
PODS_WITHOUT_THE_DEVICE_PLUGIN = "kube-system|coredns-5d78c|Running|node-1\n"
PODS_WITH_THE_DEVICE_PLUGIN = (
    PODS_WITHOUT_THE_DEVICE_PLUGIN
    + "kube-system|nvidia-device-plugin-daemonset-abcde|Running|gpu-1\n"
)

STUB = r"""#!/bin/bash
# A stub of one command the precheck runs. It records how it was called in PRECHECK_STUB_LOG, one
# line a call with the arguments separated by \037, then prints the answer the test left for it
# in PRECHECK_STUB_ANSWERS: the file named after the command and the first words of its
# arguments, the longest such name that exists. <name>.rc is the exit status it ends with,
# <name>.err what it writes to its error output and <name>.hang the seconds it waits first.
# When <name>.again exists, the first call is answered from <name> and every later one from
# <name>.again, with its own .rc and .err: what a tool answers once it has changed its mind.
name=${0##*/}
answers=$PRECHECK_STUB_ANSWERS
printf '%s' "$name" >> "$PRECHECK_STUB_LOG"
tokens=()
for arg in "$@"; do
    printf '\037%s' "$arg" >> "$PRECHECK_STUB_LOG"
    token=${arg//[^A-Za-z0-9._-]/_}
    tokens[${#tokens[@]}]=${token:0:40}
done
printf '\n' >> "$PRECHECK_STUB_LOG"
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
[ ! -f "$answers/$answer.hang" ] || sleep "$(<"$answers/$answer.hang")"
[ ! -f "$answers/$answer.err" ] || printf '%s\n' "$(<"$answers/$answer.err")" >&2
[ ! -f "$answers/$answer.rc" ] || exit "$(<"$answers/$answer.rc")"
printf '%s\n' "$(<"$answers/$answer")"
"""

ARGUMENT_TOKEN = re.compile(r"[^A-Za-z0-9._-]")


def answer_name(tool: str, *arguments: str) -> str:
    """The name a stub looks an answer under: its command and the first words of its arguments."""
    tokens = (ARGUMENT_TOKEN.sub("_", argument)[:40] for argument in arguments)
    return ".".join([tool, *tokens])


class Rig:
    """One run of the precheck: its stubs, the files it reads and the report it wrote."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.bin = root / "bin"
        self.answers = root / "answers"
        self.system = root / "system"
        self.temporary = root / "temporary"
        self.home = root / "home"
        self.log = root / "calls.log"
        for directory in (self.bin, self.answers, self.system, self.temporary, self.home):
            directory.mkdir()
        stub = self.bin / "stub"
        stub.write_text(STUB, encoding="utf-8")
        stub.chmod(0o755)
        # The one real program on the PATH: the precheck keeps its time limits with sleep.
        sleep = shutil.which("sleep")
        assert sleep is not None, "the precheck keeps its time limits with sleep"
        (self.bin / "sleep").symlink_to(sleep)

    def stub(
        self,
        tool: str,
        arguments: Sequence[str],
        output: str = "",
        *,
        status: int = 0,
        error: str = "",
        hang_s: float | None = None,
        again: str | None = None,
    ) -> None:
        """Make ``tool`` exist, answering the calls that begin with ``arguments`` this way.

        ``again`` is what every call after the first is answered, where a tool answers one way
        once and another way afterwards.
        """
        if not (self.bin / tool).exists():
            (self.bin / tool).symlink_to("stub")
        name = answer_name(tool, *arguments)
        (self.answers / name).write_text(output + "\n", encoding="utf-8")
        if status:
            (self.answers / f"{name}.rc").write_text(f"{status}\n", encoding="utf-8")
        if error:
            (self.answers / f"{name}.err").write_text(error + "\n", encoding="utf-8")
        if hang_s is not None:
            (self.answers / f"{name}.hang").write_text(f"{hang_s}\n", encoding="utf-8")
        if again is not None:
            (self.answers / f"{name}.again").write_text(again + "\n", encoding="utf-8")

    def system_file(self, path: str, text: str) -> None:
        """Put a file where the precheck reads the system's."""
        target = self.system / path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def execute(self, *arguments: str) -> subprocess.CompletedProcess[bytes]:
        """Run the precheck once, with nothing on its PATH but the stubs."""
        environment = {
            "PATH": str(self.bin),
            "HOME": str(self.home),
            "TMPDIR": str(self.temporary),
            "PRECHECK_STUB_LOG": str(self.log),
            "PRECHECK_STUB_ANSWERS": str(self.answers),
            "PRECHECK_SYSROOT": str(self.system),
        }
        return subprocess.run(
            [BASH, str(SCRIPT), *arguments],
            env=environment,
            capture_output=True,
            timeout=120,
            check=False,
        )

    def run(self, *arguments: str) -> str:
        """The report of one run: it is written, ends in its summary, and changed nothing."""
        result = self.execute(*arguments)
        assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
        report = result.stdout.decode("utf-8")
        headings = [line for line in report.splitlines() if line.startswith("## ")]
        assert headings == HEADINGS, report
        assert_no_changing_command(self.calls())
        created = [path.name for path in self.temporary.iterdir()]
        assert created == [], f"the precheck created {created}"
        return report

    def calls(self) -> list[list[str]]:
        """Every call every stub received: its command and its arguments, in order."""
        if not self.log.exists():
            return []
        return [
            line.split(ARGUMENT_SEPARATOR)
            for line in self.log.read_text(encoding="utf-8").splitlines()
        ]


def assert_no_changing_command(calls: Sequence[Sequence[str]]) -> None:
    """No stub was asked to apply, create, delete, run, install, start or stop anything."""
    changing = [call for call in calls if CHANGING_COMMANDS.intersection(call[1:])]
    assert changing == [], f"the precheck asked a tool to change something: {changing}"


def part(summary: str, name: str) -> str:
    """One list of the summary: what follows its name up to the next list or the end."""
    assert f"{name}：" in summary, summary
    rest = summary.split(f"{name}：", 1)[1]
    return rest.split("\n\n", 1)[0]


def entries(list_text: str) -> list[str]:
    """The entries of one list of the summary, each a line that starts with a dash."""
    return [line for line in list_text.splitlines() if line.startswith("- ")]


def linux_host(rig: Rig) -> None:
    """The host as an x86_64 server answers: 128 processors, 251.8 GiB of memory, two disks."""
    rig.system_file(
        "/etc/os-release", 'NAME="Ubuntu"\nPRETTY_NAME="Ubuntu 24.04.1 LTS"\nVERSION_ID="24.04"\n'
    )
    rig.system_file(
        "/proc/cpuinfo", "processor\t: 0\nmodel name\t: Intel(R) Xeon(R) Platinum 8480\n"
    )
    rig.system_file(
        "/proc/meminfo",
        "MemTotal:       264032768 kB\nMemFree:         12345678 kB\n"
        "MemAvailable:   251658240 kB\n",
    )
    rig.stub("uname", ["-srm"], "Linux 6.8.0-45-generic x86_64")
    rig.stub("getconf", ["_NPROCESSORS_ONLN"], "128")
    rig.stub(
        "df",
        ["-Pk", "/"],
        "Filesystem     1024-blocks       Used  Available Capacity Mounted on\n"
        "/dev/mapper/vg-root 3841294336 2500000000 1341294336  66% /\n",
    )
    rig.stub(
        "df",
        ["-Pk", "/var"],
        "Filesystem 1024-blocks Used Available Capacity Mounted on\n"
        "/dev/vdb   1073741824 200000000 873741824  19% /var\n",
    )


def gpu_on_the_host(rig: Rig, driver: str) -> None:
    """One RTX 5090 behind the given driver, as ``nvidia-smi`` reports it."""
    rig.stub("nvidia-smi", ["--query-gpu=driver_version"], driver)
    rig.stub(
        "nvidia-smi",
        ["--query-gpu=index,name,memory.total,compute_cap"],
        "0, NVIDIA GeForce RTX 5090, 32607 MiB, 12.0\n",
    )


def docker_with_the_toolkit(rig: Rig) -> None:
    """Docker 27 with its daemon answering, the Compose plugin and the NVIDIA runtime."""
    rig.stub("docker", ["--version"], "Docker version 27.3.1, build ce12230")
    rig.stub("docker", ["info"], "27.3.1|nvidia runc")
    rig.stub("docker", ["compose", "version"], "Docker Compose version v2.29.7")
    rig.stub("nvidia-ctk", ["--version"], "NVIDIA Container Toolkit CLI version 1.17.5")


def kubectl_on_the_server(rig: Rig) -> None:
    """kubectl 1.31 for a cluster the current context names."""
    rig.stub("kubectl", ["version", "--client"], CLIENT_VERSION_JSON)
    rig.stub("kubectl", ["config", "current-context"], "kubernetes-admin@kubernetes")


def answering_cluster(rig: Rig, *, nodes: str, pods: str) -> None:
    """A cluster that answers: its version, its nodes, its pods, one class of each kind."""
    kubectl_on_the_server(rig)
    rig.stub("kubectl", ["get", "--raw"], SERVER_VERSION_JSON)
    rig.stub("kubectl", ["get", "nodes"], nodes)
    rig.stub("kubectl", ["get", "pods"], pods)
    rig.stub(
        "kubectl",
        ["get", "storageclass"],
        "NAME                          PROVISIONER               RECLAIMPOLICY   "
        "VOLUMEBINDINGMODE      ALLOWVOLUMEEXPANSION   AGE\n"
        "local-path (default)          rancher.io/local-path     Delete          "
        "Immediate              false                  5d\n"
        "longhorn                      driver.longhorn.io        Delete          "
        "Immediate              true                   5d\n",
    )
    rig.stub(
        "kubectl",
        ["get", "runtimeclass"],
        "NAME     HANDLER    AGE\nnvidia   nvidia     5d\n",
    )


def reachable_network(rig: Rig) -> None:
    """``curl`` exists, and every address it is asked about answers."""
    rig.stub("curl", [], "200")


def complete_server(rig: Rig) -> None:
    """Everything the installation needs, on the machine and in the cluster."""
    linux_host(rig)
    gpu_on_the_host(rig, "595.45.04")
    docker_with_the_toolkit(rig)
    answering_cluster(rig, nodes=NODES_WITH_A_GPU_NODE, pods=PODS_WITH_THE_DEVICE_PLUGIN)
    reachable_network(rig)


def test_everything_present_is_reported_and_nothing_is_missing(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    complete_server(rig)

    report = rig.run("--registry", "https://registry.example.com:5000")

    for line in (
        "- 操作系统：Ubuntu 24.04.1 LTS",
        "- 内核：6.8.0-45-generic",
        "- 架构：x86_64",
        "- 处理器：128 个逻辑处理器，Intel(R) Xeon(R) Platinum 8480",
        "- 内存：总计 251.8 GiB，可用 240.0 GiB",
        "- 磁盘 /：剩余 1279.1 GiB，共 3663.3 GiB",
        "- 磁盘 /var：剩余 833.2 GiB，共 1024.0 GiB",
        "- nvidia-smi：可以用",
        "- 驱动版本：595.45.04",
        "- GPU 0：NVIDIA GeForce RTX 5090，显存 32607 MiB，计算能力 12.0",
        "- 驱动要求：满足。GPU 依赖需要 595.45.04 或更新的驱动。",
        "- docker：Docker version 27.3.1, build ce12230",
        "- Docker 守护进程：服务器版本 27.3.1；运行时：nvidia runc",
        "- Docker Compose 插件：Docker Compose version v2.29.7",
        "- NVIDIA 容器工具包（nvidia-ctk）：NVIDIA Container Toolkit CLI version 1.17.5",
        "- containerd：没有安装",
        "- kubectl 客户端：v1.31.2",
        "- 当前上下文：kubernetes-admin@kubernetes",
        "- 集群：可以访问，服务器版本 v1.31.2",
        "  - node-1：amd64，Ready，containerd://1.7.22，CPU 32，内存 128Gi",
        "  - gpu-1：amd64，Ready，containerd://1.7.22，CPU 64，内存 256Gi，nvidia.com/gpu = 2，"
        "污点 nvidia.com/gpu=:NoSchedule",
        "- 提供 nvidia.com/gpu 的节点：1 个",
        "- NVIDIA 设备插件的 Pod：正在运行",
        "  - kube-system / nvidia-device-plugin-daemonset-abcde：Running，在节点 gpu-1 上",
        "local-path (default)",
        "- 运行时类别：1 个（nvidia）",
        "- ghcr.io：可以访问（HTTP 200）",
        "- pypi.org：可以访问（HTTP 200）",
        "- files.pythonhosted.org：可以访问（HTTP 200）",
        "- registry-1.docker.io：可以访问（HTTP 200）",
        "- gitlab.com：可以访问（HTTP 200）",
        "- 镜像仓库 https://registry.example.com:5000/v2/：可以访问（HTTP 200）",
    ):
        assert line in report, line
    summary = report[report.index("## 总结") :]
    assert entries(part(summary, "已有的"))
    assert part(summary, "需要注意的").strip() == "- （无）"
    assert part(summary, "缺少的").strip() == "- （无）"
    called = {call[0] for call in rig.calls()}
    assert called == {
        "uname",
        "getconf",
        "df",
        "nvidia-smi",
        "docker",
        "nvidia-ctk",
        "kubectl",
        "curl",
    }
    probed = [" ".join(call) for call in rig.calls() if call[0] == "curl"]
    assert any("https://registry.example.com:5000/v2/" in call for call in probed), probed


def test_nothing_present_is_reported_with_the_next_step_of_each_missing_thing(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)

    report = rig.run()

    for line in (
        "- 架构：无法确定（没有 uname）",
        "- 处理器：无法确定（没有 getconf）",
        "- 内存：无法确定（没有 /proc/meminfo）",
        "- 磁盘 /：无法确定（没有 df）",
        "- nvidia-smi：没有安装",
        "- docker：没有安装",
        "- kubectl：没有安装",
        "- 集群：无法检查（没有 kubectl）",
        "- curl：没有安装，无法检查网络",
        "- 镜像仓库：没有指定（--registry），没有检查",
    ):
        assert line in report, line
    summary = report[report.index("## 总结") :]
    assert part(summary, "已有的").strip() == "- （无）"
    assert part(summary, "需要注意的").strip() == "- （无）"
    missing = entries(part(summary, "缺少的"))
    assert missing, summary
    assert all("下一步：" in entry for entry in missing), missing
    assert any(entry.startswith("- GPU：") for entry in missing), missing
    assert any(entry.startswith("- 容器运行时：") for entry in missing), missing
    assert any(entry.startswith("- kubectl：") for entry in missing), missing
    assert any(entry.startswith("- curl：") for entry in missing), missing
    # Without curl the network is not probed at all, and without kubectl neither is the cluster.
    assert rig.calls() == [], rig.calls()


@pytest.mark.parametrize(
    ("driver", "verdict", "list_name"),
    [
        ("535.183.06", "低于 580", "缺少的"),
        ("580.65.06", "兼容模式", "需要注意的"),
    ],
)
def test_the_driver_is_held_against_the_two_versions_of_the_decision(
    tmp_path: Path, driver: str, verdict: str, list_name: str
) -> None:
    rig = Rig(tmp_path)
    rig.stub("nvidia-smi", ["--query-gpu=driver_version"], driver)
    rig.stub(
        "nvidia-smi",
        ["--query-gpu=index,name,memory.total,compute_cap"],
        "0, NVIDIA GeForce RTX 4090, 24564 MiB, 8.9\n",
    )

    report = rig.run()

    assert {call[0] for call in rig.calls()} == {"nvidia-smi"}
    assert f"- 驱动版本：{driver}" in report
    assert verdict in report.split("## NVIDIA", 1)[1].split("## 容器运行时", 1)[0]
    summary = report[report.index("## 总结") :]
    about_the_driver = [entry for entry in entries(part(summary, list_name)) if "驱动" in entry]
    assert about_the_driver, summary
    assert all("下一步：" in entry for entry in about_the_driver), about_the_driver
    other_lists = [name for name in ("已有的", "需要注意的", "缺少的") if name != list_name]
    for name in other_lists:
        assert not [entry for entry in entries(part(summary, name)) if "驱动" in entry], summary


def test_each_gpu_of_several_is_named_with_its_own_memory_and_capability(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.stub("nvidia-smi", ["--query-gpu=driver_version"], "595.45.04\n")
    rig.stub(
        "nvidia-smi",
        ["--query-gpu=index,name,memory.total,compute_cap"],
        "0, NVIDIA GeForce RTX 5090, 32607 MiB, 12.0\n1, NVIDIA RTX 6000 Ada, 49140 MiB, 8.9\n",
    )

    report = rig.run()

    assert "- GPU 0：NVIDIA GeForce RTX 5090，显存 32607 MiB，计算能力 12.0" in report
    assert "- GPU 1：NVIDIA RTX 6000 Ada，显存 49140 MiB，计算能力 8.9" in report


def test_a_driver_that_cannot_tell_the_compute_capability_still_lists_the_gpus(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)
    rig.stub("nvidia-smi", ["--query-gpu=driver_version"], "535.183.06\n")
    rig.stub(
        "nvidia-smi",
        ["--query-gpu=index,name,memory.total,compute_cap"],
        "",
        status=1,
        error='Field "compute_cap" is not a valid field to query.',
    )
    rig.stub(
        "nvidia-smi",
        ["--query-gpu=index,name,memory.total"],
        "0, NVIDIA Tesla T4, 15109 MiB\n",
    )

    report = rig.run()

    assert "- GPU 0：NVIDIA Tesla T4，显存 15109 MiB，计算能力 无法读取" in report


def test_an_address_that_does_not_answer_is_reported_with_the_next_step(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    linux_host(rig)
    rig.stub("curl", [], "", status=7, error="curl: (7) Failed to connect to pypi.org port 443")

    report = rig.run("--registry", "registry.internal:5000")

    assert "- ghcr.io：无法访问（无法连接）" in report
    assert "- 镜像仓库 https://registry.internal:5000/v2/：无法访问（无法连接）" in report
    summary = report[report.index("## 总结") :]
    missing = entries(part(summary, "缺少的"))
    assert any(
        entry.startswith("- 外网：无法访问 ghcr.io、pypi.org") and "下一步：" in entry
        for entry in missing
    ), missing
    assert any(
        entry.startswith(
            "- 镜像仓库 https://registry.internal:5000/v2/：无法访问（无法连接）。下一步："
        )
        for entry in missing
    ), missing


def test_a_gpu_node_without_the_device_plugin_is_reported_with_the_next_step(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)
    answering_cluster(rig, nodes=NODES_WITH_A_GPU_NODE, pods=PODS_WITHOUT_THE_DEVICE_PLUGIN)

    report = rig.run()

    asked = [" ".join(call) for call in rig.calls()]
    assert any(" get nodes " in f" {call} " for call in asked), asked
    assert any(" get pods " in f" {call} " for call in asked), asked
    assert "- 提供 nvidia.com/gpu 的节点：1 个" in report
    assert "- NVIDIA 设备插件的 Pod：没有找到" in report
    summary = report[report.index("## 总结") :]
    missing = [entry for entry in entries(part(summary, "缺少的")) if "设备插件" in entry]
    assert len(missing) == 1, summary
    assert "下一步：" in missing[0], missing[0]


def test_a_cluster_that_does_not_answer_is_reported_and_not_asked_further(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    kubectl_on_the_server(rig)
    rig.stub(
        "kubectl",
        ["get", "--raw"],
        "",
        status=1,
        error="Unable to connect to the server: dial tcp 10.0.0.1:6443: "
        "connect: connection refused",
    )

    report = rig.run()

    assert "- kubectl 客户端：v1.31.2" in report
    assert "- 集群：没有响应（Unable to connect to the server" in report
    assert "connection refused" in report
    assert "集群没有响应，无法检查" in report
    asked = [" ".join(call) for call in rig.calls()]
    assert any(call.startswith("kubectl version --client") for call in asked), asked
    assert not [call for call in asked if " get nodes " in f" {call} "], asked
    summary = report[report.index("## 总结") :]
    missing = [
        entry for entry in entries(part(summary, "缺少的")) if entry.startswith("- Kubernetes")
    ]
    assert len(missing) == 1, summary
    assert "下一步：" in missing[0], missing[0]


def test_a_command_that_does_not_answer_is_cut_off_at_its_limit(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.stub("getconf", ["_NPROCESSORS_ONLN"], "128", hang_s=90)

    started = time.monotonic()
    report = rig.run()
    elapsed = time.monotonic() - started

    assert elapsed < 30, elapsed
    assert [call[0] for call in rig.calls()] == ["getconf"]
    assert "- 处理器：getconf 超过 5 秒没有返回" in report, report


def test_an_unknown_option_writes_no_report_and_fails(tmp_path: Path) -> None:
    rig = Rig(tmp_path)

    result = rig.execute("--bogus")

    assert result.returncode != 0
    assert result.stdout == b""
    assert b"--registry" in result.stderr


def test_the_report_says_what_it_is_and_that_nothing_was_changed(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    complete_server(rig)

    report = rig.run()

    assert report.startswith("无线仿真平台安装预检报告\n")
    assert "只读取信息，没有改动" in report
