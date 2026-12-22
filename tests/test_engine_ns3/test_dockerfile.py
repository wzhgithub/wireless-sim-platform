"""The multi-arch engine image: the structure of ``engine/Dockerfile``.

A full image build compiles ns-3 for about half an hour and belongs on a build host, not in a
test suite. What the suite checks is everything a build would otherwise reveal too late: the
base image and the ns-3 baseline are pinned (the latter by version, URL and checksum), both
architectures are declared and recorded as labels, the engine runs as a non-root user, ns-3 is
linked by default, and the build flags are the ones the engine's reproducibility needs.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from wsim.engine_ns3 import load_bundled_capability_manifest

from . import support

DOCKERFILE: Path = support.DOCKERFILE
TEXT = DOCKERFILE.read_text(encoding="utf-8")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def instructions(stage: str | None = None) -> list[str]:
    """The Dockerfile's instructions with their continuations joined, in order.

    Only those of the stage named `stage` are returned when a name is given.
    """
    result: list[str] = []
    current = "<before the first stage>"
    buffer = ""
    for raw in TEXT.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("FROM "):
            current = line.rsplit(" AS ", 1)[-1]
        buffer = f"{buffer} {line}".strip()
        if buffer.endswith("\\"):
            buffer = buffer[:-1]
            continue
        if stage is None or current == stage:
            result.append(buffer)
        buffer = ""
    return result


def build_arguments() -> dict[str, str]:
    """The top-level ``ARG`` declarations with their default values."""
    return {
        match[1]: match[2]
        for match in re.finditer(r"^ARG\s+(\w+)(?:=([^\s#]+))?", TEXT, flags=re.MULTILINE)
    }


def sources_copied_from_context() -> list[str]:
    """What the build stage copies out of the build context."""
    sources = []
    for instruction in instructions("build"):
        if instruction.startswith("COPY "):
            sources += instruction.split()[1].split()
    return sources


def test_the_image_is_built_in_stages_and_ends_in_a_runtime_stage() -> None:
    stages = [line.split()[-1] for line in TEXT.splitlines() if line.startswith("FROM ")]
    assert stages == ["build", "runtime"]
    runtime = instructions("runtime")
    # Nothing is compiled or installed in the runtime image: it only receives files.
    assert not any(
        instruction.startswith(("RUN cmake", "RUN apt-get install", "RUN make"))
        for instruction in runtime
    )
    assert TEXT.rstrip().endswith('ENTRYPOINT ["/opt/wsim/bin/wsim_engine"]')


def test_the_base_image_is_pinned_by_digest() -> None:
    base = build_arguments()["BASE_IMAGE"]
    assert base.startswith("debian:bookworm-slim@sha256:")
    assert _SHA256.match(base.split("sha256:", 1)[1])
    from_lines = [line for line in TEXT.splitlines() if line.startswith("FROM ")]
    assert all(line.startswith("FROM ${BASE_IMAGE} ") for line in from_lines)


def test_the_ns3_baseline_is_pinned_by_version_url_and_checksum() -> None:
    arguments = build_arguments()
    assert arguments["NS3_VERSION"] == "ns-3.43"
    assert _SHA256.match(arguments["NS3_SHA256"])
    assert arguments["NS3_SOURCE_URL"] == (
        "https://gitlab.com/nsnam/ns-3-dev/-/archive/${NS3_VERSION}/ns-3-dev-${NS3_VERSION}.tar.gz"
    )
    build = " ".join(instructions("build"))
    # The archive is checked against the checksum before anything is built from it.
    download = build.index('curl -fsSL -o /opt/src/ns3.tar.gz "${NS3_SOURCE_URL}"')
    verified = build.index('echo "${NS3_SHA256}  /opt/src/ns3.tar.gz" | sha256sum -c -')
    extracted = build.index("tar -xzf /opt/src/ns3.tar.gz")
    assert download < verified < extracted
    # ... and the manifest the platform bundles names that same baseline.
    baseline = load_bundled_capability_manifest().ns3_baseline_id
    assert baseline.startswith("ns3-3.43")


def test_only_the_ns3_modules_the_engine_uses_are_built() -> None:
    assert build_arguments()["NS3_MODULES"] == (
        "core,network,propagation,antenna,mobility,spectrum"
    )
    assert '-DNS3_ENABLED_MODULES="${NS3_MODULES}"' in " ".join(instructions("build"))


def test_the_engine_runs_as_a_non_root_user() -> None:
    runtime = instructions("runtime")
    users = [instruction for instruction in runtime if instruction.startswith("USER ")]
    assert users == ["USER wsim"]
    # The user is created without a home or a shell, under a fixed id.
    assert "groupadd --system --gid 10001 wsim" in " ".join(runtime)
    assert "useradd --system --uid 10001 --gid wsim" in " ".join(runtime)
    assert "--no-create-home" in " ".join(runtime) and "--shell /usr/sbin/nologin" in " ".join(
        runtime
    )


def test_the_engine_is_linked_against_ns3_by_default() -> None:
    arguments = build_arguments()
    assert arguments["WSIM_WITH_NS3"] == "ON"
    assert arguments["WSIM_WITH_PARQUET"] == "OFF"  # optional: it needs Apache Arrow
    build = " ".join(instructions("build"))
    assert '-DWSIM_WITH_NS3="${WSIM_WITH_NS3}"' in build
    assert '-DWSIM_WITH_PARQUET="${WSIM_WITH_PARQUET}"' in build
    assert "-DNS3_DIR=/opt/ns3/lib/cmake/ns3" in build


def test_both_architectures_are_declared_and_recorded_as_labels() -> None:
    runtime = " ".join(instructions("runtime"))
    assert 'io.wsim.buildarch="${BUILDARCH}"' in runtime
    assert 'io.wsim.targetarch="${TARGETARCH}"' in runtime
    assert 'io.wsim.ns3-baseline="${NS3_VERSION}"' in runtime
    # The manifest exported into the image describes the image's own architecture...
    assert '--cpu-arch "linux/${TARGETARCH}"' in " ".join(instructions("build"))
    # ... and both arguments have defaults, so the labels are never empty.
    for name in ("TARGETARCH", "BUILDARCH", "NS3_VERSION"):
        assert re.search(rf"^ARG\s+{name}(=\S+)?$", TEXT, flags=re.MULTILINE), name


def test_runtime_argument_defaults_match_the_build_stage() -> None:
    """A stage sees an argument's default, not the value another stage was given."""
    declared = re.findall(r"^ARG\s+(\w+)(?:=([^\s#]+))?", TEXT, flags=re.MULTILINE)
    defaults: dict[str, set[str]] = {}
    for name, value in declared:
        defaults.setdefault(name, set()).add(value)
    for name in ("NS3_VERSION", "WSIM_WITH_NS3", "WSIM_WITH_PARQUET"):
        assert len(defaults[name]) == 1, f"{name} has different defaults in different stages"


def test_native_optimizations_are_off_so_one_image_behaves_the_same_everywhere() -> None:
    build = " ".join(instructions("build"))
    assert "-DNS3_NATIVE_OPTIMIZATIONS=OFF" in build
    for unused in ("NS3_TESTS", "NS3_EXAMPLES", "NS3_PYTHON_BINDINGS"):
        assert f"-D{unused}=OFF" in build


def test_the_image_is_only_produced_when_the_engine_self_tests_pass() -> None:
    build = instructions("build")
    tested = next(index for index, item in enumerate(build) if "ctest --test-dir build" in item)
    # The engine is packaged and its manifest exported only after its self-tests ran.
    packaged = next(index for index, item in enumerate(build) if "cp build/wsim_engine" in item)
    assert tested < packaged


def test_the_manifest_inside_the_image_is_the_one_the_platform_bundles() -> None:
    build = " ".join(instructions("build"))
    assert (
        "diff /opt/wsim/share/wsim_engine/capability_manifest.json capability_manifest.json"
        in build
    )
    runtime = " ".join(instructions("runtime"))
    assert "COPY --from=build /opt/wsim/share/wsim_engine/ /opt/wsim/share/wsim_engine/" in runtime
    assert "WSIM_ENGINE_MANIFEST=/opt/wsim/share/wsim_engine/capability_manifest.json" in runtime


def test_the_build_context_is_the_engine_directory_without_build_products() -> None:
    """The image is built from ``engine/`` itself; what that contains is all the build needs."""
    # Exactly one ignore file. A `Dockerfile.dockerignore` next to the Dockerfile would take
    # precedence under BuildKit, whatever the `.dockerignore` says.
    ignore_files = sorted(path.name for path in support.ENGINE_DIR.glob("*dockerignore"))
    assert ignore_files == [".dockerignore"]
    ignore = (support.ENGINE_DIR / ".dockerignore").read_text(encoding="utf-8")
    excluded = [line for line in ignore.splitlines() if line and not line.startswith("#")]
    assert "build/" in excluded and "**/*.o" in excluded
    for source in sources_copied_from_context():
        assert (support.ENGINE_DIR / source).exists(), source
    # The optional backends travel with the sources: they are selected by a build argument.
    assert (support.ENGINE_DIR / "src" / "ns3" / "ns3_runtime.cpp").exists()
    assert (support.ENGINE_DIR / "src" / "parquet" / "ir_parquet.cpp").exists()


@pytest.mark.parametrize("stage", ["build", "runtime"])
def test_no_stage_leaves_a_package_manager_cache_behind(stage: str) -> None:
    installs = [item for item in instructions(stage) if "apt-get install" in item]
    if stage == "runtime":
        assert installs == []  # the runtime image installs nothing
    for instruction in installs:
        assert "rm -rf /var/lib/apt/lists/*" in instruction


def test_the_build_stage_installs_a_cxx20_toolchain() -> None:
    build = " ".join(instructions("build"))
    for package in ("g++", "cmake", "ninja-build", "curl", "ca-certificates"):
        assert re.search(rf"apt-get install.*\b{package}\b", build), package


def test_the_build_stage_installs_python_for_the_ns3_configure_step() -> None:
    """ns-3's CMake scripts need a Python 3 interpreter even with the bindings turned off.

    Without one the configure of the ns-3 baseline stops with "Python3 was not found", so no image
    with ns-3 linked can be built.
    """
    build = " ".join(instructions("build"))
    assert re.search(r"apt-get install.*\bpython3\b", build)
