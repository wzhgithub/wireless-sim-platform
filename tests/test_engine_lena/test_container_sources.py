"""The runner's sources and the image it is built into.

Building the image compiles ns-3 and 5G-LENA, which takes longer than a test run may. What these
tests do instead:

* they hold the Dockerfile to what makes the container safe to run — built in stages, pinned to
  two commits, holding one program, run as a user that is not root;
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

import pyarrow as pa
import pytest

from wsim.contracts import (
    CapabilityMismatchError,
    EngineCapabilityManifest,
    FailureReasonCode,
    PacketEventRecord,
    PacketLineage,
)
from wsim.contracts.twin import PrbAllocationEntry
from wsim.engine_lena.protocol import COMMANDS, error_from_envelope
from wsim.engine_lena.results import read_prb_trace_parquet
from wsim.engine_ref import reference_capability_manifest
from wsim.runtime.trace import TraceEvent, read_event_trace_parquet, read_packet_trace_parquet

HERE = Path(__file__).parent
REPOSITORY = HERE.parents[1]
RUNNER = REPOSITORY / "engine_lena" / "src"
DOCKERFILE = REPOSITORY / "deploy" / "Dockerfile.ns3-lena"

COMMIT = re.compile(r"^[0-9a-f]{40}$")
RAW_JSON = re.compile(r'R"JSON\((.*?)\)JSON"', re.DOTALL)
BASE64 = re.compile(r'"([A-Za-z0-9+/=]+)"')


# ---------------------------------------------------------------------------
# The image
# ---------------------------------------------------------------------------


def instructions() -> list[tuple[str, str]]:
    """Every instruction of the Dockerfile as (keyword, arguments), its continuations joined."""
    statements: list[str] = []
    for line in DOCKERFILE.read_text(encoding="utf-8").splitlines():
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
    assert "./ns3 build scratch_wsim-lena-runner_wsim-lena-runner" in text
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


def test_the_image_that_runs_holds_the_runner_and_the_c_runtime_and_nothing_of_the_build() -> None:
    lines = instructions()
    runtime_start = max(index for index, (keyword, _) in enumerate(lines) if keyword == "FROM")
    runtime = lines[runtime_start:]

    copied = [rest for keyword, rest in runtime if keyword == "COPY"]
    assert copied == [
        "--from=build /opt/ns-3/build/wsim-lena-runner/wsim-lena-runner"
        " /usr/local/bin/wsim-lena-runner"
    ]
    installed = " ".join(rest for keyword, rest in runtime if keyword == "RUN")
    assert "libstdc++6" in installed
    assert "--no-install-recommends" in installed and "rm -rf /var/lib/apt/lists/*" in installed
    for tool in ("build-essential", "cmake", "git", "g++", "python3"):
        assert tool not in installed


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


def test_the_engine_is_started_through_the_entry_point_and_never_through_a_shell() -> None:
    entrypoints = [rest for keyword, rest in instructions() if keyword == "ENTRYPOINT"]

    assert entrypoints == ['["/usr/local/bin/wsim-lena-runner"]']
    assert not any(keyword in {"CMD", "SHELL"} for keyword, _ in instructions())


def test_the_image_says_which_license_its_engine_is_under() -> None:
    labels = " ".join(rest for keyword, rest in instructions() if keyword == "LABEL")

    assert "GPL-2.0-only" in labels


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
        "runner.hpp",
        "sha256.hpp",
        "wsim_lena_runner.cpp",
    ]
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
