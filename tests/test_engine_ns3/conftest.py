"""Fixtures of the engine tests: the engine built from ``engine/src`` with the host compiler."""

from __future__ import annotations

import concurrent.futures
import os
import re
import shutil
import subprocess
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from wsim.engine_ns3.manifest import BUNDLED_MANIFEST_PATH

from .support import ENGINE_SOURCE_DIR, STUB_CONFIG_NAME, STUB_CONFIG_VARIABLE

#: Set this to a prebuilt ``wsim_engine`` to use it instead of compiling one for the tests.
ENGINE_OVERRIDE_VARIABLE = "WSIM_ENGINE_BINARY"

# Every translation unit of the dependency-free core; nothing under src/ns3 or src/parquet.
_CORE_SOURCES = sorted(ENGINE_SOURCE_DIR.glob("*.cpp")) + sorted(
    (ENGINE_SOURCE_DIR / "primitives").glob("*.cpp")
)
_TEST_SOURCES = sorted((ENGINE_SOURCE_DIR.parent / "tests").glob("*.cpp"))
_WARNINGS = ("-Wall", "-Wextra", "-Wpedantic", "-Werror")


@dataclass(frozen=True)
class EngineBuild:
    """What building ``engine/`` on this host produced."""

    #: The ``wsim_engine`` executable.
    binary: Path
    #: Object files of the core, ready to be linked into something else (the self-tests).
    objects: tuple[Path, ...]
    compiler: str


def host_compiler() -> str | None:
    """The first C++ compiler on this host's path, if there is one."""
    for name in ("c++", "clang++", "g++"):
        found = shutil.which(name)
        if found is not None:
            return found
    return None


def run_compiler(compiler: str, arguments: Sequence[str], what: str) -> None:
    completed = subprocess.run([compiler, *arguments], capture_output=True, text=True, check=False)
    assert completed.returncode == 0, f"{what} failed:\n{completed.stderr}"


def compile_unit(compiler: str, source: Path, directory: Path) -> Path:
    """Compile one translation unit as plain C++20, every warning treated as an error."""
    obj = directory / f"{source.parent.name}-{source.stem}.o"
    run_compiler(
        compiler,
        [
            "-std=c++20",
            *_WARNINGS,
            "-O1",
            "-I",
            str(ENGINE_SOURCE_DIR),
            "-c",
            str(source),
            "-o",
            str(obj),
        ],
        f"compiling {source.name} as standalone C++20",
    )
    return obj


def compile_units(compiler: str, sources: Sequence[Path], directory: Path) -> list[Path]:
    """Compile `sources` in parallel, one compiler process each."""
    workers = min(len(sources), os.cpu_count() or 1)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda source: compile_unit(compiler, source, directory), sources))


def link(compiler: str, objects: Sequence[Path], output: Path) -> Path:
    run_compiler(compiler, [*map(str, objects), "-o", str(output)], f"linking {output.name}")
    return output


def build_engine(compiler: str, directory: Path) -> EngineBuild:
    """Build ``wsim_engine`` from the core sources alone: no ns-3, no third-party library."""
    objects = compile_units(compiler, _CORE_SOURCES, directory)
    return EngineBuild(
        binary=link(compiler, objects, directory / "wsim_engine"),
        objects=tuple(objects),
        compiler=compiler,
    )


def build_self_tests(build: EngineBuild, directory: Path) -> Path:
    """Link the engine's C++ self-tests (``engine/tests``) against the built core."""
    tests = compile_units(build.compiler, _TEST_SOURCES, directory)
    # The engine's own `main` (src/main.cpp) is not part of the test program.
    core = [obj for obj in build.objects if obj.name != "src-main.o"]

    return link(build.compiler, [*core, *tests], directory / "wsim_engine_tests")


def skip_without_engine(value: object) -> None:
    if value is None:
        pytest.skip(f"no host C++ compiler; set {ENGINE_OVERRIDE_VARIABLE} to test a built engine")


@pytest.fixture(scope="session")
def engine_build(tmp_path_factory: pytest.TempPathFactory) -> Iterator[EngineBuild | None]:
    """The engine built from ``engine/src``, or ``None`` when the host has no C++ compiler."""
    override = os.environ.get(ENGINE_OVERRIDE_VARIABLE)
    if override:
        yield EngineBuild(binary=Path(override), objects=(), compiler="c++")
        return
    compiler = host_compiler()
    if compiler is None:
        yield None
        return
    yield build_engine(compiler, tmp_path_factory.mktemp("wsim-engine-build"))


@pytest.fixture(scope="session")
def self_test_program(
    engine_build: EngineBuild | None, tmp_path_factory: pytest.TempPathFactory
) -> Path | None:
    """The engine's own C++ test program; ``None`` when it cannot be built here."""
    if engine_build is None or not engine_build.objects:
        return None
    return build_self_tests(engine_build, tmp_path_factory.mktemp("wsim-engine-tests"))


@pytest.fixture
def compiled_engine(engine_build: EngineBuild | None) -> Path:
    """The host-built engine; the test is skipped when the host cannot build one."""
    skip_without_engine(engine_build)
    assert engine_build is not None
    return engine_build.binary


@pytest.fixture
def engine_tests(self_test_program: Path | None) -> Path:
    """The engine's C++ self-test program; skipped when it cannot be built here."""
    skip_without_engine(self_test_program)
    assert self_test_program is not None
    return self_test_program


@pytest.fixture(autouse=True)
def stub_behaviour(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where an engine stub installed by ``support.make_stub(tmp_path, ...)`` reads its behaviour.

    The adapter starts an engine with the test process's own environment, so the stub finds its
    configuration through the environment.
    """
    config = tmp_path / STUB_CONFIG_NAME
    monkeypatch.setenv(STUB_CONFIG_VARIABLE, str(config))
    monkeypatch.setenv("WSIM_STUB_BUNDLED_MANIFEST", str(BUNDLED_MANIFEST_PATH))
    return config


def summary_of(output: str) -> tuple[int, int]:
    """``(tests, failures)`` from the self-test program's closing summary line."""
    match = re.search(r"(\d+) tests, (\d+) failures", output)
    assert match is not None, output[-2000:]
    return int(match[1]), int(match[2])
