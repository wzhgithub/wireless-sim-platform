"""The runner's sources, the two images and the Compose file they are deployed from.

Building an image compiles ns-3 and 5G-LENA or downloads several gigabytes, which takes longer
than a test run may. What these tests do instead:

* they hold the engine's Dockerfile to what makes the container safe to run — built in stages,
  pinned to two commits, holding one program with the libraries it links, the engine service and
  Python for it, run as a user that is not root;
* they hold the gateway's Dockerfile to its two variants (ADR-0016): one build argument chooses
  one, an image says which it is, neither carries the development tools, and only the variant
  with the GPU stack gets the sionna extra and the LLVM library. What each variant installs is
  read from the lock file with the Dockerfile's own export command;
* they hold the Compose file to asking for a GPU for the gateway only where the variant with the
  GPU stack is chosen, to starting the gateway with the same settings in both variants and
  under Kubernetes, and to running the engine as a service of its own beside the gateway, chosen
  by a profile, without a network or a port, locked down, and sharing one work directory with
  the gateway (ADR-0016);
* they hold the runner's sources to the protocol the Python side speaks — all nine commands, the
  handover algorithm, the schedulers and the channel the engine is asked for;
* they keep the traces the runner writes in step with the platform: the Arrow schemas embedded
  in its sources are compared with the platform's own definitions, and the parts of the runner
  that need no ns-3 are compiled and what they write is read back with the platform's readers.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
import yaml

from wsim.contracts import (
    CapabilityMismatchError,
    EngineCapabilityManifest,
    EngineExecutionError,
    FailureReasonCode,
    PacketEventRecord,
    PacketLineage,
)
from wsim.contracts.twin import PrbAllocationEntry
from wsim.engine_lena.protocol import (
    COMMANDS,
    checked_manifest,
    decode_frame,
    error_from_envelope,
)
from wsim.engine_lena.results import read_prb_trace_parquet
from wsim.engine_ref import reference_capability_manifest
from wsim.runtime.trace import TraceEvent, read_event_trace_parquet, read_packet_trace_parquet

HERE = Path(__file__).parent
REPOSITORY = HERE.parents[1]
RUNNER = REPOSITORY / "engine_lena" / "src"
DOCKERFILE = REPOSITORY / "deploy" / "Dockerfile.ns3-lena"
GATEWAY_DOCKERFILE = REPOSITORY / "deploy" / "Dockerfile"
COMPOSE_FILE = REPOSITORY / "deploy" / "compose.yaml"
KUBERNETES_FILE = REPOSITORY / "deploy" / "kubernetes" / "gateway.yaml"

#: The two variants of the gateway's image (ADR-0016): without and with the GPU stack.
CPU, GPU = "cpu", "gpu"

COMMIT = re.compile(r"^[0-9a-f]{40}$")
RAW_JSON = re.compile(r'R"JSON\((.*?)\)JSON"', re.DOTALL)
BASE64 = re.compile(r'"([A-Za-z0-9+/=]+)"')


# ---------------------------------------------------------------------------
# The engine's image
# ---------------------------------------------------------------------------


def instructions(dockerfile: Path = DOCKERFILE) -> list[tuple[str, str]]:
    """Every instruction of a Dockerfile as (keyword, arguments), its continuations joined."""
    statements: list[str] = []
    for line in dockerfile.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0].isspace() and statements:
            statements[-1] += " " + line.strip()
        else:
            statements.append(line.strip())
    parsed = []
    for statement in statements:
        keyword, _, arguments = statement.partition(" ")
        parsed.append((keyword.upper(), arguments.strip()))
    return parsed


def test_the_image_is_built_in_two_stages_on_a_named_release_of_ubuntu() -> None:
    bases = [rest.split()[0] for keyword, rest in instructions() if keyword == "FROM"]

    assert bases == ["ubuntu:24.04", "ubuntu:24.04"]
    assert not any("latest" in base for base in bases)


def test_the_runner_is_pinned_to_two_commits_and_the_build_stops_at_any_other_source() -> None:
    defaults = dict(
        re.findall(r"^ARG\s+(\w+)=(\S+)\s*$", DOCKERFILE.read_text(encoding="utf-8"), re.MULTILINE)
    )

    assert COMMIT.fullmatch(defaults["NS3_COMMIT"])
    assert COMMIT.fullmatch(defaults["NR_COMMIT"])
    assert (defaults["NS3_TAG"], defaults["NR_TAG"]) == ("ns-3.49", "v5.4")
    text = DOCKERFILE.read_text(encoding="utf-8")
    for source, tag in (("nsnam/ns-3-dev.git", "NS3_TAG"), ("cttc-lena/nr.git", "NR_TAG")):
        clone = next(line for line in text.splitlines() if source in line)
        assert f'--branch "${{{tag}}}"' in clone and "--depth 1" in clone
    # Each checkout is compared with the commit it must be at.
    assert text.count('test "$(git -C ') == 2
    assert 'rev-parse HEAD)" = "${NS3_COMMIT}"' in text
    assert 'rev-parse HEAD)" = "${NR_COMMIT}"' in text


def test_the_runner_is_built_by_the_build_system_of_ns3_from_the_repository_s_own_sources() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")

    assert "COPY engine_lena/ ns-3/scratch/wsim-lena-runner/" in text
    assert "./ns3 configure" in text
    # Only the runner is built, by the target the build system of ns-3 gives it. The script of
    # ns-3 cannot be asked for it by that name: it takes the path of a built program instead and
    # stops ("Target to build does not exist"), which is what an earlier build of this image did.
    build = next(arguments for keyword, arguments in instructions() if "cmake --build" in arguments)
    assert (
        'cmake --build cmake-cache --target scratch_wsim-lena-runner_wsim-lena-runner -j "${JOBS}"'
        in build
    )
    assert "./ns3 build" not in text
    assert "--enable-modules=" in text and ";nr" in text  # only what the engine needs is compiled
    assert "-DWSIM_CPU_ARCH=" in text  # the engine says which architecture it was built for
    # The switches are those the script of ns-3 takes: it has no --no-... switches, and the
    # definitions it passes on to CMake have to follow a "--".
    configure = next(
        arguments for keyword, arguments in instructions() if "ns3 configure" in arguments
    )
    assert "--disable-examples --disable-tests" in configure
    assert "--no-" not in configure
    assert "-- -DWSIM_NS3_VERSION=" in configure
    assert "-DWSIM_LENA_VERSION=" in text and "-DWSIM_NS3_VERSION=" in text


def test_the_image_that_runs_holds_the_runner_and_the_libraries_it_links_and_nothing_else() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    lines = instructions()
    runtime_start = max(index for index, (keyword, _) in enumerate(lines) if keyword == "FROM")
    runtime = lines[runtime_start:]

    # ns-3 names a program it builds after its own release: the target it builds for the runner
    # comes out of ./ns3 build as ns3.<release>-wsim-lena-runner, not under the target's name.
    tag = re.search(r"^ARG NS3_TAG=(\S+)", text, re.MULTILINE)
    assert tag is not None
    built_as = f"ns{tag.group(1).removeprefix('ns-').replace('-', '.')}-wsim-lena-runner"
    supervisor = (REPOSITORY / "engine_lena" / "src" / "wsim_lena_supervisor.py").read_text(
        encoding="utf-8"
    )
    copied = [rest for keyword, rest in runtime if keyword == "COPY"]
    assert copied == [
        f"--from=build /opt/ns-3/build/wsim-lena-runner/{built_as} /usr/local/bin/wsim-lena-runner",
        # The runner links the shared libraries of ns-3 and 5G-LENA. They stay where they were
        # built, and the runner is told to look there.
        "--from=build /opt/ns-3/build/lib/ /opt/ns-3/build/lib/",
        # The engine service (ADR-0016): the repository's program, whole.
        "engine_lena/src/wsim_lena_supervisor.py /usr/local/lib/wsim/wsim_lena_supervisor.py",
    ]
    assert "class Supervisor" in supervisor and "def main(" in supervisor  # and not a stub
    assert [
        rest for keyword, rest in runtime if keyword == "ENV" and "LD_LIBRARY_PATH" in rest
    ] == ["LD_LIBRARY_PATH=/opt/ns-3/build/lib"]
    installed = " ".join(rest for keyword, rest in runtime if keyword == "RUN")
    assert "libstdc++6" in installed
    assert "--no-install-recommends" in installed and "rm -rf /var/lib/apt/lists/*" in installed
    for tool in ("build-essential", "cmake", "git", "g++", "pip", "python3-venv"):
        assert tool not in installed
    # The runner's C++ runtime, and Python for the engine service (ADR-0016); nothing more.
    assert "apt-get install -y --no-install-recommends libstdc++6 python3" in installed


def test_the_engine_runs_as_a_user_that_is_not_root() -> None:
    lines = instructions()
    runtime_start = max(index for index, (keyword, _) in enumerate(lines) if keyword == "FROM")
    runtime = lines[runtime_start:]
    users = [rest for keyword, rest in runtime if keyword == "USER"]

    assert len(users) == 1
    assert users[0] not in {"root", "0", "0:0"}
    created = " ".join(rest for keyword, rest in runtime if keyword == "RUN")
    assert "useradd" in created and "--uid 10001" in created and "--system" in created
    assert "--shell /usr/sbin/nologin" in created


def test_the_image_s_entry_point_is_the_engine_service_which_becomes_the_runner_when_asked() -> (
    None
):
    """The image starts the engine service (ADR-0016), in Python and isolated from the work
    directory; started with the runner's arguments, the service becomes the runner, so that one
    container per run still works from this image. Never through a shell."""
    entrypoints = [rest for keyword, rest in instructions() if keyword == "ENTRYPOINT"]

    assert entrypoints == ['["python3", "-I", "/usr/local/lib/wsim/wsim_lena_supervisor.py"]']
    assert not any(keyword in {"CMD", "SHELL"} for keyword, _ in instructions())
    service = (REPOSITORY / "engine_lena" / "src" / "wsim_lena_supervisor.py").read_text(
        encoding="utf-8"
    )
    assert "os.execv(DEFAULT_RUNNER, [DEFAULT_RUNNER, *arguments])" in service
    assert service.count("DEFAULT_RUNNER = ") == 1


def test_the_image_gives_the_engine_service_a_work_directory_that_is_the_engine_user_s_own() -> (
    None
):
    """The gateway and the engine service exchange the files of a run through a work directory
    both mount (ADR-0016). A new volume takes the ownership of the directory it is mounted over,
    so the directory is the engine user's own in the image."""
    lines = instructions()
    runtime_start = max(index for index, (keyword, _) in enumerate(lines) if keyword == "FROM")
    runtime = lines[runtime_start:]
    created = " ".join(rest for keyword, rest in runtime if keyword == "RUN")

    assert "mkdir -p /work/in /work/out /var/lib/wsim-engine" in created
    assert "chown -R wsim:wsim /work /var/lib/wsim-engine" in created


def test_the_image_says_which_license_its_engine_is_under() -> None:
    labels = " ".join(rest for keyword, rest in instructions() if keyword == "LABEL")

    assert "GPL-2.0-only" in labels


# ---------------------------------------------------------------------------
# The gateway's image
# ---------------------------------------------------------------------------

#: The development tools of the repository's lock file, which belong to no image.
DEVELOPMENT_TOOLS = {
    "pytest",
    "pytest-asyncio",
    "pytest-repeat",
    "mypy",
    "mypy-extensions",
    "ruff",
    "types-jsonschema",
    "types-pyyaml",
}

#: What the GPU stack is made of (ADR-0016).
GPU_STACK = {"sionna", "sionna-rt", "mitsuba", "drjit", "torch"}


def gateway_installation() -> str:
    """The one instruction of the gateway's Dockerfile that installs the packages."""
    return next(
        rest
        for keyword, rest in instructions(GATEWAY_DOCKERFILE)
        if keyword == "RUN" and "uv export" in rest
    )


def gateway_variants() -> dict[str, dict[str, str]]:
    """What the choice of the variant sets for each of them: the packages of Debian and the
    extras of the export, as the case statement of the installation names them."""
    choice = re.search(r"case .*? in (.*) esac", gateway_installation(), re.DOTALL)
    assert choice is not None
    return {
        variant: dict(re.findall(r'(\w+)="([^"]*)"', body))
        for variant, body in re.findall(rf"({CPU}|{GPU})\)(.*?);;", choice.group(1), re.DOTALL)
    }


def test_the_gateway_image_comes_in_two_variants_and_one_build_argument_chooses_between_them() -> (
    None
):
    text = GATEWAY_DOCKERFILE.read_text(encoding="utf-8")
    arguments = dict(re.findall(r"^ARG\s+(\w+)(?:=(\S+))?\s*$", text, re.MULTILINE))

    assert arguments["WSIM_VARIANT"] == CPU  # built without the GPU stack unless asked otherwise
    labels = " ".join(
        rest for keyword, rest in instructions(GATEWAY_DOCKERFILE) if keyword == "LABEL"
    )
    assert 'io.wsim.variant="${WSIM_VARIANT}"' in labels  # an image says which variant it is
    choice = re.search(r"case .*? in (.*) esac", gateway_installation(), re.DOTALL)
    assert choice is not None
    assert set(gateway_variants()) == {CPU, GPU}
    refused = re.search(r"\*\)(.*?);;", choice.group(1), re.DOTALL)
    assert refused is not None and "exit 1" in refused.group(1)  # any other value stops the build


def test_only_the_variant_with_the_gpu_stack_gets_the_sionna_extra_and_dr_jit_s_libraries() -> None:
    variants = gateway_variants()

    assert variants[CPU] == {"system_packages": "", "extra": ""}  # nothing beyond the platform
    assert variants[GPU]["extra"] == "--extra sionna"
    packages = set(variants[GPU]["system_packages"].split())
    # Dr.Jit loads the LLVM library to trace on a CPU: version 15 or later (ADR-0016).
    llvm = [package for package in packages if package.startswith("libllvm")]
    assert len(llvm) == 1 and int(llvm[0].removeprefix("libllvm")) >= 15
    # Dr.Jit's thread library is linked to libatomic, which the image of Python does not hold:
    # without it Dr.Jit, and with it Sionna RT, does not import at all.
    assert "libatomic1" in packages


def test_no_variant_of_the_gateway_installs_the_development_tools() -> None:
    export = re.search(r"uv export ([^>]*)>", gateway_installation())
    assert export is not None
    flags = export.group(1).split()

    assert {"--frozen", "--no-emit-project", "--no-dev"} <= set(flags)
    assert not {"--all-groups", "--all-extras", "--group"} & set(flags)
    assert "${extra}" in flags  # the one extra is the variant's, and no other is named


def shell_words(flag: str, extra: str) -> list[str]:
    """The words a flag of the export stands for once the variant's extra is put in its place."""
    return extra.split() if flag == "${extra}" else [flag]


def test_what_each_variant_of_the_gateway_installs_is_what_the_lock_file_pins_for_it() -> None:
    """The export command of the Dockerfile, run for each variant on the repository's lock file:
    what the image installs is exactly what comes out of it."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on this host: the image's packages are checked by its build")
    export = re.search(r"uv export ([^>]*)>", gateway_installation())
    assert export is not None
    flags = export.group(1).split()
    variants = gateway_variants()

    installed: dict[str, set[str]] = {}
    for variant in (CPU, GPU):
        command = [
            uv,
            "export",
            # The extra stands for its words, as an unquoted expansion does to the shell: none
            # at all where the variant has none.
            *(word for flag in flags for word in shell_words(flag, variants[variant]["extra"])),
            "--no-hashes",
            "--no-annotate",
            "--no-header",
        ]
        done = subprocess.run(
            command, cwd=REPOSITORY, capture_output=True, text=True, timeout=120, check=True
        )
        installed[variant] = {line.split("==")[0].strip() for line in done.stdout.splitlines()}

    platform = {"fastapi", "uvicorn", "pyarrow", "numpy", "pydantic", "typer", "websockets"}
    assert platform <= installed[CPU]
    assert not installed[CPU] & DEVELOPMENT_TOOLS  # what the platform needs, and no tool of ours
    assert not installed[CPU] & GPU_STACK
    assert DEVELOPMENT_TOOLS.isdisjoint(installed[GPU])
    assert installed[GPU] >= GPU_STACK  # Sionna RT, Mitsuba, Dr.Jit and PyTorch
    assert installed[CPU] <= installed[GPU]  # the gpu variant is the other one and the GPU stack


def test_nothing_of_the_installation_is_left_in_either_variant_of_the_gateway() -> None:
    installation = gateway_installation()

    # Removed in the layer that installed them, so that no variant carries them at all.
    for removal in (
        "rm -rf wsim plugins_examples presets_examples pyproject.toml uv.lock README.md",
        "rm -f /usr/local/bin/uv",
        "rm -rf /root/.cache/uv",
    ):
        assert removal in installation


# ---------------------------------------------------------------------------
# The Compose file
# ---------------------------------------------------------------------------

#: What sets one variant of the gateway apart from the other in the Compose file.
VARIANT_KEYS = {"profiles", "image", "build", "deploy"}

#: The profile that chooses the engine service (ADR-0016), and nothing else does.
ENGINE = "engine"

#: Where the gateway and the engine service both mount the work directory they exchange the
#: files of a run through, and the service's socket file in it.
ENGINE_WORK_DIR = "/var/lib/wsim-engine"
ENGINE_SOCKET = ENGINE_WORK_DIR + "/engine.sock"


def compose_services() -> dict[str, dict[str, Any]]:
    document: dict[str, Any] = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    services: dict[str, dict[str, Any]] = document["services"]
    return services


def gateways(services: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The two variants of the gateway, by their profiles; the engine service is neither."""
    return {
        name: service
        for name, service in services.items()
        if {CPU, GPU} & set(service.get("profiles", []))
    }


def engine_service(services: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return services["engine"]


def devices_asked_for(service: dict[str, Any]) -> list[dict[str, Any]]:
    """The devices a service reserves or hands in, wherever in its definition they are."""
    resources = service.get("deploy", {}).get("resources", {})
    reserved = resources.get("reservations", {}).get("devices", [])
    return [*reserved, *service.get("devices", [])]


def mounts_of(service: dict[str, Any]) -> dict[str, str]:
    """A service's volumes by the path they are mounted at, with each setting at its default."""
    return {item.split(":")[1]: item.split(":")[0] for item in with_defaults(service["volumes"])}


def test_the_gateway_asks_for_a_gpu_only_where_the_variant_with_the_gpu_stack_is_chosen() -> None:
    services = compose_services()
    variants = gateways(services)

    with_gpu = [name for name, service in variants.items() if devices_asked_for(service)]
    without = [name for name, service in variants.items() if not devices_asked_for(service)]
    assert len(variants) == 2 and len(with_gpu) == 1 and len(without) == 1
    reservation = devices_asked_for(variants[with_gpu[0]])
    assert [device["driver"] for device in reservation] == ["nvidia"]
    assert ["gpu"] in [device["capabilities"] for device in reservation]
    for service in services.values():
        assert "nvidia" not in service.get("runtime", "")  # a runtime is another way to ask
    for name in without:
        assert "deploy" not in variants[name]  # the other variant reserves nothing at all
    assert not devices_asked_for(engine_service(services))  # and the engine reserves none


def test_each_variant_of_the_gateway_is_chosen_by_a_profile_of_its_own_and_never_both() -> None:
    variants = gateways(compose_services())

    profiles = {name: service["profiles"] for name, service in variants.items()}
    assert sorted(profiles.values()) == [[CPU], [GPU]]  # no variant runs unless it is chosen
    for service in variants.values():
        assert service["profiles"] == [GPU if devices_asked_for(service) else CPU]


def test_each_variant_of_the_gateway_runs_the_image_of_that_variant() -> None:
    for service in gateways(compose_services()).values():
        variant = service["profiles"][0]
        # Without WSIM_IMAGE, each variant runs the image the README builds for it.
        tag = "local" if variant == CPU else GPU
        assert service["image"] == "${WSIM_IMAGE:-wsim-gateway:" + tag + "}"
        build = service["build"]
        assert (build["context"], build["dockerfile"]) == ("..", "deploy/Dockerfile")
        assert build["args"]["WSIM_VARIANT"] == variant  # built as the variant that runs
        assert (build["args"]["TARGETARCH"], build["args"]["BUILDARCH"]) == ("amd64", "amd64")


def with_defaults(value: Any) -> Any:
    """A setting of the Compose file with each variable replaced by its default, as a server
    that has no .env gets it."""
    if isinstance(value, list):
        return [with_defaults(item) for item in value]
    if isinstance(value, dict):
        return {key: with_defaults(item) for key, item in value.items()}
    if isinstance(value, str):
        return re.sub(r"\$\{\w+:-([^}]*)\}", r"\1", value)
    return value


def kubernetes_command() -> list[str]:
    """The command line the gateway is started with under Kubernetes: the arguments of its
    container, with the settings of the ConfigMap put in place of their names."""
    documents = list(yaml.safe_load_all(KUBERNETES_FILE.read_text(encoding="utf-8")))
    settings = next(doc["data"] for doc in documents if doc["kind"] == "ConfigMap")
    deployment = next(doc for doc in documents if doc["kind"] == "Deployment")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    return [
        re.sub(r"\$\((\w+)\)", lambda match: settings[match.group(1)], arg)
        for arg in container["args"]
    ]


def engine_service_settings(command: list[str]) -> tuple[list[str], list[str]]:
    """A gateway's command line without the two settings that name the engine service, and those
    two settings as they were given."""
    kept: list[str] = []
    named: list[str] = []
    index = 0
    while index < len(command):
        if (
            command[index] == "--lena-socket"
            and index + 2 < len(command)
            and command[index + 2] == "--lena-work-dir"
        ):
            named = command[index : index + 4]
            index += 4
            continue
        kept.append(command[index])
        index += 1
    return kept, named


def test_the_gateway_is_started_with_the_same_settings_in_both_variants_and_under_kubernetes() -> (
    None
):
    variants = gateways(compose_services())

    settings = {
        name: {key: item for key, item in service.items() if key not in VARIANT_KEYS}
        for name, service in variants.items()
    }
    assert len({json.dumps(value, sort_keys=True) for value in settings.values()}) == 1
    line = with_defaults(next(iter(settings.values()))["command"])
    composed, named = engine_service_settings(line)
    # The gateway always names the engine service (ADR-0016): the service is what may be absent,
    # and then jobs that ask for the engine are refused. What the installer renders for
    # Kubernetes names it the same way, or names nothing until the engine is installed there.
    under_kubernetes, kubernetes_named = engine_service_settings(kubernetes_command())
    assert composed == under_kubernetes
    assert named == ["--lena-socket", ENGINE_SOCKET, "--lena-work-dir", ENGINE_WORK_DIR]
    assert kubernetes_named in ([], named)


# The engine as a service of its own (ADR-0016)


def test_the_engine_is_a_service_of_its_own_chosen_by_a_profile_of_its_own() -> None:
    services = compose_services()

    assert set(services) == {"gateway", "gateway-gpu", "engine"}
    engine = engine_service(services)
    assert engine["profiles"] == [ENGINE]
    assert all(ENGINE not in service.get("profiles", []) for service in gateways(services).values())
    # Without WSIM_ENGINE_IMAGE it runs the image the README builds; the image is built for the
    # server's architecture, as the gateway's are.
    assert engine["image"] == "${WSIM_ENGINE_IMAGE:-wsim/ns3-lena:5.4}"
    assert (engine["build"]["context"], engine["build"]["dockerfile"]) == (
        "..",
        "deploy/Dockerfile.ns3-lena",
    )
    assert engine["build"]["args"]["TARGETARCH"] == "amd64"
    # The gateway starts after it where it is chosen, and does not wait for it where it is not.
    for service in gateways(services).values():
        assert service["depends_on"]["engine"] == {
            "condition": "service_started",
            "required": False,
        }


def test_the_engine_service_has_no_network_and_publishes_no_port() -> None:
    engine = engine_service(compose_services())

    assert engine["network_mode"] == "none"
    assert "ports" not in engine and "networks" not in engine and "expose" not in engine


def test_the_engine_service_and_the_gateway_share_one_work_directory_and_nothing_else() -> None:
    services = compose_services()
    engine_mounts = mounts_of(engine_service(services))

    assert engine_mounts == {ENGINE_WORK_DIR: "wsim-engine-work"}
    for service in gateways(services).values():
        mounts = mounts_of(service)
        # The gateway mounts the work directory at the same path, beside its own store; the
        # engine sees nothing of the store.
        assert mounts == {"/var/lib/wsim": "wsim-store", ENGINE_WORK_DIR: "wsim-engine-work"}
    # The service's socket is in that directory, which is how the gateway reaches the engine.
    command = with_defaults(engine_service(services)["command"])
    assert command == ["serve", "--work-dir", ENGINE_WORK_DIR]


def test_the_engine_service_is_locked_down_and_runs_as_the_gateway_does() -> None:
    engine = engine_service(compose_services())
    gateway = next(iter(gateways(compose_services()).values()))

    # The user the gateway's image runs as: each must read what the other writes in the work
    # directory (deploy/Dockerfile, ``useradd --uid 10001``).
    assert engine["user"] == "10001:10001"
    assert engine["read_only"] is True
    assert engine["cap_drop"] == ["ALL"]
    assert engine["security_opt"] == ["no-new-privileges:true"]
    assert engine["security_opt"] == gateway["security_opt"]
    assert "privileged" not in engine
    # Whether it answers is asked on its socket; no port is opened for it.
    assert engine["healthcheck"]["test"][1:4] == ["python3", "-I", "-c"]
    assert ENGINE_SOCKET in engine["healthcheck"]["test"][-1]
    # The work directory holds nothing that must survive: it is not the store.
    document = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))
    assert set(document["volumes"]) == {"wsim-store", "wsim-engine-work"}


# ---------------------------------------------------------------------------
# The runner's sources
# ---------------------------------------------------------------------------


def source(name: str) -> str:
    return (RUNNER / name).read_text(encoding="utf-8")


def test_the_runner_has_the_files_the_build_and_the_bridge_are_made_of() -> None:
    assert sorted(path.name for path in RUNNER.iterdir()) == [
        "canonical_traces.hpp",
        "manifest.hpp",
        "nr_bridge.cpp",
        "nr_bridge.hpp",
        "parquet_writer.hpp",
        "protocol.hpp",
        "run_parameters.hpp",
        "runner.hpp",
        "sha256.hpp",
        "sinr.hpp",
        "wsim_lena_runner.cpp",
        "wsim_lena_supervisor.py",
    ]
    build_file = (REPOSITORY / "engine_lena" / "CMakeLists.txt").read_text(encoding="utf-8")
    for name in ("protocol.hpp", "run_parameters.hpp", "sinr.hpp", "nr_bridge.hpp", "runner.hpp"):
        assert f"${{wsim_lena_src}}/{name}" in build_file  # every header is part of the build
    # The supervisor is the engine service (ADR-0016), a program of Python that the image starts;
    # it is copied into the image whole and is nothing for the compiler.
    assert "wsim_lena_supervisor" not in build_file
    assert (REPOSITORY / "engine_lena" / "CMakeLists.txt").is_file()
    assert not (REPOSITORY / "engine_lena" / "src" / "CMakeLists.txt").exists()


def test_every_command_of_the_protocol_has_its_handler_in_the_runner() -> None:
    handlers = source("runner.hpp")
    dispatch = re.search(r"Json handle\(const Json& request\) \{(.*?)\n  \}", handlers, re.DOTALL)

    assert dispatch is not None
    for command in COMMANDS:
        assert f'"{command}"' in dispatch.group(1), command
    built = source("wsim_lena_runner.cpp")
    assert built.count("runner.handle(request)") == 1
    for frame in ("make_answer", "make_refusal"):
        assert frame in built


def test_the_runner_carries_the_manifest_of_its_capability_answer_under_manifest() -> None:
    """The platform reads the answer to ``capability`` through ``checked_manifest``, which takes
    the manifest from the member ``manifest`` of the answer (wsim/engine_lena/protocol.py). The
    runner once returned the manifest as the whole answer, which the platform refuses (ADR-0016)."""
    handlers = source("runner.hpp")
    dispatch = re.search(r"Json handle\(const Json& request\) \{(.*?)\n  \}", handlers, re.DOTALL)
    handler = re.search(r"Json capability\(const Json& [^)]*\) \{(.*?)\n  \}", handlers, re.DOTALL)

    assert dispatch is not None and handler is not None
    assert 'if (name == "capability") return capability(request);' in dispatch.group(1)
    assert (
        'answer.set("manifest", manifest::capability_manifest(cpu_arch_, lena_version_));'
        in handler.group(1)
    )
    assert "return manifest::capability_manifest(" not in handlers  # never the bare manifest again


def test_the_runner_is_started_as_the_platform_starts_it() -> None:
    built = source("wsim_lena_runner.cpp")

    for option in ("--serve", "--work-dir", "--seed"):
        assert f'"{option}"' in built
    assert "read_line(stdin, line)" in built and "write_frame(stdout" in built


def test_the_bridge_assembles_the_network_the_engine_is_asked_for() -> None:
    bridge = source("nr_bridge.cpp") + source("nr_bridge.hpp")
    manifest = RAW_JSON.search(source("manifest.hpp"))
    assert manifest is not None
    declared = json.loads(manifest.group(1))

    for piece in (
        "NrA3RsrpHandoverAlgorithm",  # 3GPP event A3
        '"Hysteresis"',
        '"TimeToTrigger"',
        '"HandoverMinTimeOfStay"',
        "NrMacSchedulerOfdmaRR",
        "NrMacSchedulerOfdmaPF",
        "NrMacSchedulerOfdmaMR",
        "NrChannelHelper",
        '"ThreeGpp"',  # the TR 38.901 channel model
        "AddX2Interface",  # the X2 interface between every two stations
        "HandoverStart",  # the handover traces
        "HandoverEndOk",
    ):
        assert piece in bridge, piece
    declared_knobs = {knob["knob_id"] for knob in declared["knobs"]}
    for knob in (
        "handover.hysteresis_db",
        "handover.time_to_trigger_s",
        "handover.min_time_of_stay_s",
    ):
        assert knob in declared_knobs and f'"{knob}"' in bridge
    declared_schedulers = next(
        item for item in declared["primitives"] if item["primitive_id"] == "prop.nr_38901.v1"
    )["params_json_schema"]["properties"]["scheduler"]["enum"]
    assert declared_schedulers == ["RR", "PF", "MR"]


def test_a_checkpoint_is_honored_by_running_the_same_plan_again_not_by_guessing_a_state() -> None:
    runner = source("runner.hpp")

    assert '"wsim-lena-checkpoint/1"' in runner
    assert '"deterministic_reexecution"' in runner
    assert "bridge_.replay(*commits)" in runner
    assert "RngSeedManager::SetRun(seed)" in source("nr_bridge.cpp")


def test_a_path_the_platform_gives_is_kept_inside_the_run_directory() -> None:
    runner = source("runner.hpp")

    assert runner.count("inside(") >= 3  # the plan, the checkpoint that is read, the one written
    assert 'part == ".."' in runner


def test_the_traces_the_runner_writes_are_in_the_form_the_platform_reads() -> None:
    from wsim.engine_lena.results import prb_trace_schema
    from wsim.runtime.trace import _event_schema, packet_trace_schema

    header = source("canonical_traces.hpp")

    def embedded(name: str, kind: str) -> pa.Schema:
        literal = re.search(rf"k{name}ArrowSchema\[\] =\s*((?:\"[^\"]*\"\s*)+);", header)
        assert literal is not None, name
        text = "".join(BASE64.findall(literal.group(1)))
        return pa.ipc.read_schema(pa.py_buffer(base64.b64decode(text)))

    for name, kind, schema in (
        ("PacketTrace", "packet_trace", packet_trace_schema()),
        ("EventTrace", "event_trace", _event_schema()),
        ("PrbTrace", "prb_trace", prb_trace_schema()),
    ):
        # With the file's metadata attached, as Arrow reads a table's metadata back from there.
        expected = schema.with_metadata(
            {
                "wsim.format": "wsim-run-trace",
                "wsim.trace_kind": kind,
                "wsim.trace_schema_version": "1.0",
            }
        )
        assert embedded(name, kind).equals(expected, check_metadata=True), kind
    # Each file carries the metadata the platform's readers require of a run trace.
    function = header[header.index("trace_metadata(const char* kind)") :]
    for entry in (
        '{"wsim.format", "wsim-run-trace"}',
        '{"wsim.trace_kind", kind}',
        '{"wsim.trace_schema_version", "1.0"}',
    ):
        assert entry in function


def test_the_manifest_declares_what_the_engine_has_and_nothing_more() -> None:
    literal = RAW_JSON.search(source("manifest.hpp"))
    assert literal is not None
    document = json.loads(literal.group(1))

    manifest = EngineCapabilityManifest.model_validate(
        {**document, "cpu_arch": "linux/amd64", "ns3_baseline_id": "ns3-5g-lena-v5.4"}
    )
    reference = {item.primitive_id: item for item in reference_capability_manifest().primitives}
    ids = {item.primitive_id for item in manifest.primitives}

    assert manifest.engine_capability_api == "1.1.0"  # what the Python engine asks for, or newer
    assert manifest.supported_ir_versions == {}  # the engine reads no Materialized IR
    assert ids == {
        "mob.static.v1",
        "mob.linear.v1",
        "ant.isotropic.v1",
        "prop.nr_38901.v1",
        "mac.nr_ofdma.v1",
        "traffic.cbr.v1",
        "traffic.poisson.v1",
    }
    for primitive in manifest.primitives:
        if primitive.primitive_id in reference:  # one scenario means the same on both engines
            assert (
                primitive.params_json_schema == reference[primitive.primitive_id].params_json_schema
            )
    tx_power = next(knob for knob in manifest.knobs if knob.knob_id == "radio.tx_power_dbm")
    reference_tx_power = next(
        knob
        for knob in reference_capability_manifest().knobs
        if knob.knob_id == "radio.tx_power_dbm"
    )
    assert tx_power == reference_tx_power


# ---------------------------------------------------------------------------
# The parts that need no ns-3, compiled and read back
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def runner_program(tmp_path_factory: pytest.TempPathFactory) -> Path:
    compiler = shutil.which("c++")
    if compiler is None:
        pytest.skip("no C++ compiler on this host: the runner's own code is checked elsewhere")
    program = tmp_path_factory.mktemp("runner-headers") / "runner_headers_check"
    built = subprocess.run(
        [
            compiler,
            "-std=c++17",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-I",
            str(RUNNER),
            str(HERE / "runner_headers_check.cpp"),
            "-o",
            str(program),
        ],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert built.returncode == 0, built.stderr
    return program


def test_the_runner_s_json_hashing_and_refusal_behave_as_the_platform_expects(
    runner_program: Path, tmp_path: Path
) -> None:
    run = subprocess.run(
        [str(runner_program), str(tmp_path)], capture_output=True, text=True, timeout=60, check=True
    )
    json_line, verdict, refusal, digest, done = run.stdout.splitlines()

    assert json.loads(json_line) == {"a": 0.1, "b": [1, 2.5, None, True, "x"], "c": "é"}
    assert json_line.index('"a"') < json_line.index('"b"') < json_line.index('"c"')  # sorted
    assert verdict == "refused"
    assert digest == hashlib.sha256(b"abc").hexdigest()
    assert done == "ok"
    error = error_from_envelope(json.loads(refusal), command="apply_knob")
    assert isinstance(
        error, CapabilityMismatchError
    )  # the engine's envelope maps as the platform's
    assert error.details["engine_error_code"] == "ENGINE_CAPABILITY_MISMATCH"


def test_the_traces_the_runner_writes_are_read_by_the_platform_as_what_was_written(
    runner_program: Path, tmp_path: Path
) -> None:
    subprocess.run(
        [str(runner_program), str(tmp_path)], capture_output=True, text=True, timeout=60, check=True
    )

    def lineage(packet: int) -> PacketLineage:
        """The lineage of one packet of the flow ``f``, as the platform numbers them."""
        return PacketLineage(
            flow_id="f",
            flow_packet_id=f"f#{packet:06d}",
            hop_id=0,
            transmission_id=f"f#{packet:06d}.h0",
            attempt_id=1,
        )

    delivered = PacketEventRecord(
        sim_time_s=0.1,
        lineage=lineage(1),
        src_node_id="a",
        src_interface_id="rf0",
        dst_node_id="b",
        dst_interface_id="rf0",
        delivered_hop=True,
        delivered_e2e=True,
    )
    lost = PacketEventRecord(
        sim_time_s=0.2,
        lineage=lineage(2),
        src_node_id="a",
        src_interface_id="rf0",
        dst_node_id="b",
        dst_interface_id="rf0",
        delivered_hop=False,
        delivered_e2e=False,
        rx_power_dbm=-70.5,
        interference_dbm=-100.25,
        noise_dbm=-95.0,
        effective_sinr_db=20.0,
        per=0.5,
        failure_reason=FailureReasonCode.LOW_SINR,
    )
    assert read_packet_trace_parquet(tmp_path / "packet_trace.parquet") == (delivered, lost)
    assert read_event_trace_parquet(tmp_path / "event_trace.parquet") == (
        TraceEvent(
            sim_time_s=0.5,
            event_kind="handover_start",
            target_id="node:a",
            payload={"from": "g1", "to": "g2"},
        ),
        TraceEvent(sim_time_s=1.5, event_kind="knob_commit", target_id="node:b", payload={}),
    )
    assert read_prb_trace_parquet(tmp_path / "prb_trace.parquet") == (
        PrbAllocationEntry(
            slot_index=0, node_id="a", link_direction="uplink", start_prb=0, prb_count=4
        ),
        PrbAllocationEntry(
            slot_index=1, node_id="b", link_direction="downlink", start_prb=8, prb_count=12
        ),
    )


# ---------------------------------------------------------------------------
# The runner's arithmetic and reading, compiled
# ---------------------------------------------------------------------------


def runner_units(runner_program: Path) -> dict[str, str]:
    """What the compiled probe reports about the engine's JSON, greeting, parameters and SINR."""
    run = subprocess.run(
        [str(runner_program), "units"], capture_output=True, text=True, timeout=60, check=True
    )
    return dict(line.split("=", 1) for line in run.stdout.splitlines() if "=" in line)


def test_an_integer_is_kept_exactly_over_the_whole_range_of_64_bits(runner_program: Path) -> None:
    units = runner_units(runner_program)

    # A seed of 64 bits has to survive the greeting, and no double holds 2^53 + 1.
    assert units["number_plus_one"] == "9007199254740993"  # 2^53 + 1
    assert units["number_signed_max"] == "9223372036854775807"  # 2^63 - 1
    assert units["number_unsigned_max"] == "18446744073709551615"  # 2^64 - 1
    assert units["number_negative"] == "-9007199254740993"
    assert units["number_least"] == "-9223372036854775808"  # -2^63
    assert units["number_least_as_integer"] == "-9223372036854775808"
    assert units["number_plus_one_is_integer"] == "yes"
    # A number with a fraction or an exponent is a double, read as the double it is.
    assert units["number_time"] == "1.5"
    assert units["number_time_is_integer"] == "no"
    assert units["number_exponent"] == "100000"  # 1e5 is not read digit by digit
    assert units["number_tiny"] == "0.001"
    assert units["number_small"] == "42"
    assert units["number_small_as_double"] == "42.000000"
    # More digits than 64 bits hold is a double too, and is not rounded off as an integer.
    assert units["number_beyond"] == "1.2345678901234568e+29"
    assert units["number_beyond_is_integer"] == "no"


def test_the_greeting_compares_the_seed_as_the_exact_integer_it_is(runner_program: Path) -> None:
    units = runner_units(runner_program)
    largest = 18446744073709551615  # 2^64 - 1, the largest seed the platform sends

    assert units["greeting_seed_exact"] == "accepted"
    assert units["greeting_seed_signed_limit"] == "accepted"  # 2^63 has no signed 64-bit form
    for refused in ("other", "fraction", "negative", "missing"):
        assert units[f"greeting_seed_{refused}"] == "refused:ENGINE_EXECUTION_ERROR"
    assert units["greeting_other_protocol"] == "refused:ENGINE_EXECUTION_ERROR"
    # The seed comes back as the same integer, which Python reads without loss.
    assert json.loads(units["greeting_answer"]) == {"seed": largest}
    assert units["greeting_answer"] == json.dumps({"seed": largest}, separators=(",", ":"))


def test_the_capability_answer_the_runner_writes_is_read_by_the_platform_as_its_manifest(
    runner_program: Path,
) -> None:
    """Both ends of the handshake, on one wire: the runner's answer, compiled from its own JSON
    and manifest, and the platform's reader of it."""
    units = runner_units(runner_program)

    frame = decode_frame(units["capability_answer"].encode("utf-8"))

    assert [key for key in frame if key != "manifest"] == ["ok", "req_id"]  # nothing else beside
    assert frame["req_id"] == 2 and frame["ok"] is True
    manifest = checked_manifest(frame)
    assert (manifest.engine_capability_api, manifest.cpu_arch) == ("1.1.0", "linux/amd64")
    assert manifest.ns3_baseline_id == "ns3-5g-lena-v5.4"


def test_the_bare_manifest_the_runner_once_answered_with_is_refused_by_the_platform(
    runner_program: Path,
) -> None:
    units = runner_units(runner_program)

    bare = decode_frame(units["bare_manifest_answer"].encode("utf-8"))
    assert "engine_capability_api" in bare and "manifest" not in bare

    with pytest.raises(EngineExecutionError) as refused:
        checked_manifest(bare)

    assert refused.value.details["violation"] == "manifest_not_nested"


def test_the_handover_parameters_a_scenario_declares_are_read(runner_program: Path) -> None:
    units = runner_units(runner_program)

    assert units["a3_declared"] == "3.5,0.512,1.25,UMi,PF"  # what the scenario asks for
    assert units["a3_absent"] == "3,0.256,0,UMa,RR"  # the engine's defaults
    assert units["a3_partly"] == "0,0.256"  # one declared, the others left as they were
    for refused in ("hysteresis_too_large", "hysteresis_too_small", "negative_time"):
        assert units[f"a3_{refused}"] == "refused:ENGINE_PREPARE_FAILED"
    assert units["a3_not_a_number"] == "refused:SCHEMA_VALIDATION_ERROR"
    assert units["a3_not_a_finite_number"] == "refused:NOT_JSON"  # 1e999, refused as it is read


def test_the_sinr_of_a_transport_block_is_converted_from_a_ratio_to_decibels(
    runner_program: Path,
) -> None:
    units = runner_units(runner_program)

    # 5G-LENA reports a linear ratio: 100 is 20 dB, and must not be reported as 100 dB.
    assert float(units["sinr_100"]) == pytest.approx(20.0)
    assert float(units["sinr_1"]) == pytest.approx(0.0)
    assert float(units["sinr_0.1"]) == pytest.approx(-10.0)
    for no_measurement in ("0", "-1", "nan", "infinite", "largest"):
        assert units[f"sinr_{no_measurement}"] == "no_value"
