"""Builders shared by the engine tests: real BuildPlans, real Materialized IR, executable stubs.

Nothing here stands in for the code under test. BuildPlans come from the real Scenario Compiler
(``wsim.compiler.compile_scenario``) against the bundled manifest, Materialized IR comes from the
real codec (``wsim.materializer.write_ir_parquet``), and the engine stand-ins are executable
programs that the adapter starts exactly as it starts a real engine.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple

import pyarrow as pa

from wsim.compiler import build_plan_digest_payload, compile_scenario
from wsim.contracts import (
    ApplyBoundary,
    BuildPlan,
    DirtyGraphKind,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    LinkRole,
    LogicalLinkSpec,
    MaterializedIrArtifact,
    MaterializedIrKind,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    RadioInterfaceSpec,
    ScenarioSpec,
    ScheduledKnobCommit,
    TrafficFlowSpec,
    sha256_canonical,
)
from wsim.engine_ns3 import load_bundled_capability_manifest
from wsim.engine_ns3.manifest import BUNDLED_MANIFEST_PATH
from wsim.materializer import ir_arrow_schema, write_ir_parquet
from wsim.store.artifacts import sha256_of_file

REPO_ROOT = Path(__file__).resolve().parents[2]
#: The engine scaffold: its sources, the multi-arch Dockerfile and the bundled manifest.
ENGINE_DIR = REPO_ROOT / "engine"
ENGINE_SOURCE_DIR = ENGINE_DIR / "src"
DOCKERFILE = ENGINE_DIR / "Dockerfile"
STUB_SOURCE = Path(__file__).with_name("stub_engine.py")

PRIMITIVE_VERSION = "1.0.0"
#: The interface id every test profile mounts.
INTERFACE = "rf0"
#: The ``per_table_ref`` the tests bind a PER table under.
PER_TABLE_IR_ID = "per_lookup_table:0123456789abcdef"

TX_POWER_KNOB = "radio.tx_power_dbm"

#: Environment variable an engine stub reads its behaviour file from, and the file's name
#: inside the directory the stub was installed in.
STUB_CONFIG_VARIABLE = "WSIM_STUB_ENGINE_CONFIG"
STUB_CONFIG_NAME = "stub_config.json"


def model(model_type: str, **params: Any) -> ModelSpecRef:
    """A model slot naming a built-in engine primitive."""
    return ModelSpecRef(type=model_type, version=PRIMITIVE_VERSION, params=params)


def line_scenario(*, per_table_ref: str | None = None, duration_s: float = 0.2) -> ScenarioSpec:
    """Three terminals in a line, ``a -> b -> c``, carrying one flow from ``a`` to ``c``.

    ``a`` belongs to subnet ``alpha`` and ``c`` to ``bravo``, so subnet targets exist too.
    """
    profile = NodeProfile(
        profile_id="terminal",
        role=NodeRole.TERMINAL,
        mobility=model("mob.static.v1"),
        interfaces=(
            RadioInterfaceSpec(
                interface_id=INTERFACE,
                band_center_hz=2.4e9,
                bandwidth_hz=20.0e6,
                tx_power_dbm=20.0,
                antenna=model("ant.isotropic.v1"),
                protocol_stack=model("mac.tdma.v1"),
                per_table_ref=per_table_ref,
            ),
        ),
    )
    link: dict[str, Any] = dict(
        src_interface_id=INTERFACE, dst_interface_id=INTERFACE, link_role=LinkRole.ACCESS
    )
    return ScenarioSpec(
        scenario_id="ns3-engine-line",
        duration_s=duration_s,
        environment=EnvironmentSpec(propagation=model("prop.log_distance.v1", exponent=3.0)),
        node_profiles={"terminal": profile},
        nodes={
            "a": HeterogeneousNodeSpec(node_id="a", profile_id="terminal", subnet_ids=("alpha",)),
            "b": HeterogeneousNodeSpec(
                node_id="b", profile_id="terminal", position_m=(300.0, 0.0, 1.0)
            ),
            "c": HeterogeneousNodeSpec(
                node_id="c",
                profile_id="terminal",
                position_m=(600.0, 0.0, 1.0),
                subnet_ids=("bravo",),
            ),
        },
        logical_links={
            "ab": LogicalLinkSpec(link_id="ab", src_node_id="a", dst_node_id="b", **link),
            "bc": LogicalLinkSpec(link_id="bc", src_node_id="b", dst_node_id="c", **link),
        },
        traffic_flows={
            "f": TrafficFlowSpec(
                flow_id="f",
                src_node_id="a",
                dst_node_id="c",
                model=model("traffic.cbr.v1", rate_pps=50.0),
                start_s=0.0,
                stop_s=duration_s,
            )
        },
    )


def compiled_plan(*, per_table_ref: str | None = None, duration_s: float = 0.2) -> BuildPlan:
    """Compile the line scenario with the real compiler against the bundled manifest."""
    scenario = line_scenario(per_table_ref=per_table_ref, duration_s=duration_s)
    return compile_scenario(scenario, load_bundled_capability_manifest())


def per_table(directory: Path) -> tuple[MaterializedIrArtifact, Path]:
    """Write a small, valid PER_LOOKUP_TABLE and describe it as a plan would."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "per_lookup_table.parquet"
    rows = [
        {"mcs": mcs, "snr_db": snr, "per": max(0.0, min(1.0, (12.0 - 3.0 * mcs - snr) / 15.0))}
        for mcs in (0, 1, 2)
        for snr in (-5.0, 0.0, 10.0, 20.0)
    ]
    table = pa.Table.from_pylist(rows, schema=ir_arrow_schema(MaterializedIrKind.PER_LOOKUP_TABLE))
    digest = write_ir_parquet(MaterializedIrKind.PER_LOOKUP_TABLE, table, path)
    return MaterializedIrArtifact(
        ir_id=PER_TABLE_IR_ID,
        kind=MaterializedIrKind.PER_LOOKUP_TABLE,
        cache_key_sha256="a" * 64,
        artifact_sha256=digest,
        uri="memory://ir/per-lookup-table",
    ), path


def with_per_table(plan: BuildPlan, artifact: MaterializedIrArtifact) -> BuildPlan:
    """Attach `artifact` to a compiled plan and bind it on every Radio Interface."""
    scenario = plan.expanded_scenario
    profiles = {
        profile_id: profile.model_copy(
            update={
                "interfaces": tuple(
                    interface.model_copy(update={"per_table_ref": artifact.ir_id})
                    for interface in profile.interfaces
                )
            }
        )
        for profile_id, profile in scenario.node_profiles.items()
    }
    updated = plan.model_copy(
        update={
            "expanded_scenario": scenario.model_copy(update={"node_profiles": profiles}),
            "materialized_irs": (artifact,),
        }
    )
    return updated.model_copy(
        update={"build_plan_digest": sha256_canonical(build_plan_digest_payload(updated))}
    )


def tx_power_commit(
    *, apply_at_s: float = 0.05, tx_power_dbm: float = 10.0, instance: str = "power-control"
) -> ScheduledKnobCommit:
    """A commit of the transmit-power knob on ``a``'s radio."""
    return ScheduledKnobCommit(
        apply_at_s=apply_at_s,
        target_id=f"iface:a:{INTERFACE}",
        knob_id=TX_POWER_KNOB,
        value=tx_power_dbm,
        apply_boundary=ApplyBoundary.NEXT_TX_BOUNDARY,
        dirty_graphs=(DirtyGraphKind.INTERFERENCE_GRAPH,),
        source_instance_id=instance,
    )


def make_executable(path: Path, source: str) -> Path:
    """Write `source` as a program the current interpreter runs directly."""
    path.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def install_stub(directory: Path) -> Path:
    """Install the executable engine stub in `directory` and return its path.

    Its behaviour is read from ``directory/stub_config.json`` when it starts; rewriting that
    file (``stub_config_file``) changes what the stub does the next time.
    """
    return make_executable(directory / "wsim_engine_stub", STUB_SOURCE.read_text(encoding="utf-8"))


def make_stub(directory: Path, config: Mapping[str, Any] | None = None) -> Path:
    """Install the engine stub and set its behaviour to `config` at the same time."""
    program = install_stub(directory)
    stub_config_file(directory, config)
    return program


def stub_config_file(directory: Path, config: Mapping[str, Any] | None) -> Path:
    path = directory / STUB_CONFIG_NAME
    path.write_text(json.dumps(dict(config or {})), encoding="utf-8")
    return path


class Invocation(NamedTuple):
    """One command a stand-in program was started with."""

    argv: list[str]


def recorded(path: Path) -> list[Invocation]:
    """What a stub or the stand-in docker client wrote to its log, oldest first."""
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [
        Invocation([str(argument) for argument in json.loads(line)["argv"]])
        for line in lines
        if line
    ]


# A stand-in for the ``docker`` client. It validates nothing by itself. It logs what it was asked
# to do, maps the container paths of a run back to the host directories named in the ``--mount``
# options, and runs a real engine program with those host paths — so the adapter in Docker mode is
# exercised end to end, across two real processes, without a container runtime. It behaves like
# the real client where the adapter's shutdown logic depends on it: asked to terminate, it
# forwards the signal to the engine and waits for it, and ``rm -f <name>`` stops the engine that
# was started under that name.
_FAKE_DOCKER = """\
import json
import os
import signal
import subprocess
import sys

argv = sys.argv[1:]
with open(os.environ["FAKE_DOCKER_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": argv}) + "\\n")


def pid_file(name):
    return os.path.join(os.environ["FAKE_DOCKER_STATE"], name + ".pid")


if argv[:2] == ["rm", "-f"]:
    # `docker rm -f` stops the container's process, whatever state it is in.
    try:
        with open(pid_file(argv[2]), encoding="utf-8") as handle:
            os.kill(int(handle.read()), signal.SIGKILL)
        os.remove(pid_file(argv[2]))
    except (OSError, ValueError):
        pass
    sys.exit(0)
if argv[:1] != ["run"]:
    sys.exit(125)

image = next(index for index, item in enumerate(argv) if "@sha256:" in item)
mounts = {}
for item in argv:
    if item.startswith("type=bind,"):
        fields = dict(part.split("=", 1) for part in item.split(",") if "=" in part)
        mounts[fields["target"]] = fields["source"]

arguments = []
for item in argv[image + 1:]:
    for target, source in mounts.items():
        if item == target or item.startswith(target + "/"):
            item = source + item[len(target):]
            break
    arguments.append(item)

child = subprocess.Popen([os.environ["FAKE_DOCKER_ENGINE"], *arguments])
if "--name" in argv:
    with open(pid_file(argv[argv.index("--name") + 1]), "w", encoding="utf-8") as handle:
        handle.write(str(child.pid))
# Like the real client, a termination request is passed on to the container's process.
signal.signal(signal.SIGTERM, lambda *_: child.terminate())
sys.exit(child.wait())
"""


def make_fake_docker(directory: Path) -> Path:
    """A stand-in ``docker`` client; see :data:`_FAKE_DOCKER` for what it does."""
    return make_executable(directory / "docker", _FAKE_DOCKER)


def docker_environment(engine: Path, log: Path, state: Path) -> dict[str, str]:
    """The environment the stand-in docker client needs: its engine, its log and its state."""
    return {
        **os.environ,
        "FAKE_DOCKER_LOG": str(log),
        "FAKE_DOCKER_STATE": str(state),
        "FAKE_DOCKER_ENGINE": str(engine),
    }


def bundled_manifest_bytes() -> bytes:
    return BUNDLED_MANIFEST_PATH.read_bytes()


def sha256(path: Path) -> str:
    return sha256_of_file(path)
