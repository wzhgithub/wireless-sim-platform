"""The boundary tests of the execution, analysis, GPU compute and administration tools (M4-T09).

The matrix: that the six tools are among the forty-five a transport builds, each with a valid
schema that says what it takes; that ``manage_run`` reads a real gateway over a real store
and does not find another user's run, job or trace; that ``run_analysis`` and ``algorithm_lab``
answer with the gateway's own analyses and refuse a malformed request with a 400; that
``gpu_compute_kernel`` runs the seven compute kernels on NumPy with the numbers the kernels
themselves give, refuses a compute backend the platform does not compute with, never answers a
named compute backend with another, and refuses a call whose answer would be too large; that
``manage_scheduler`` is an Administrator's alone; that ``manage_gpu_host`` reads the host; and
that hostile arguments sent to any of the six are refused with a 400 and raise nothing.

Every call goes through the real :meth:`McpServer.handle_message`. Nothing of the gateway is
doubled: one ``GatewayService`` over a real ``SqliteArtifactStore``, three accounts signed in
through the gateway itself, and the reference engine for the runs the fixtures make. The one
thing that is doubled is the device probe of the host, in the tests of a compute backend that is
not there: a probe that reports no PyTorch answers the same on every host, where the real one
answers differently on a host that has CUDA.

The numbers the kernel tests expect are not written here: each kernel is called directly with
the same arguments, and what the tool answers must be what the kernel gives, to the bit.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import math
import time
import warnings
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
from jsonschema import Draft202012Validator

from wsim.adapters import adapter_for
from wsim.compiler import load_preset_file
from wsim.compute.backend import resolve_backend
from wsim.compute.kernels.coupling import (
    compute_band_overlap,
    compute_in_band_power_dbm,
    coupling_prune_mask,
    pairwise_geometry,
)
from wsim.compute.kernels.coverage_batch import compute_coverage_batch
from wsim.compute.kernels.doppler_matrix import compute_doppler_matrix
from wsim.compute.kernels.link_budget_batch import compute_link_budget_batch
from wsim.compute.kernels.monte_carlo_sweep import run_monte_carlo_sweep
from wsim.compute.kernels.orbit_visibility import (
    OrbitArrays,
    compute_inter_satellite_los,
    compute_visibility_matrix,
    compute_walker_positions,
)
from wsim.compute.kernels.ray_aabb import AabbArrays, intersect_rays_aabbs
from wsim.contracts import (
    BindingMap,
    DataAssetKind,
    EngineBackendKind,
    ExperimentSpec,
    JobKind,
    JobResponse,
    JobStatus,
    JobSubmitRequest,
    ScenarioSpec,
    SchedulerControlPatch,
    TwinVenue,
    sha256_bytes,
    sha256_canonical,
)
from wsim.contracts.enums import VenueKind
from wsim.contracts.twin import CoverageGridSpec, TwinVenueRef
from wsim.gateway import GatewayService, listings
from wsim.gateway.constellation_view import list_constellations
from wsim.gpu_pool.device import NUMPY_BACKEND, ComputeDevice
from wsim.mcp import DEFAULT_MAX_RESPONSE_BYTES, McpContext, McpServer, tools_exec_gpu
from wsim.mcp.tools_exec_gpu import (
    MAX_ANSWER_VALUES,
    MAX_EXPORT_BYTES,
    register_exec_gpu_tools,
)
from wsim.mcp.transport_stdio import build_mcp_server
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord
from wsim.twin.replay import MAX_WINDOW_MS

#: The six tools, as ``tools/list`` names them: by name.
TOOLS = (
    "algorithm_lab",
    "gpu_compute_kernel",
    "manage_gpu_host",
    "manage_run",
    "manage_scheduler",
    "run_analysis",
)
#: The three that change nothing, and say so where a client reads it.
READERS = frozenset({"algorithm_lab", "gpu_compute_kernel", "manage_gpu_host"})
#: The name each tool is asked by, and every value it takes.
CHOICE = {
    "manage_run": "action",
    "run_analysis": "action",
    "algorithm_lab": "action",
    "gpu_compute_kernel": "kernel",
    "manage_scheduler": "action",
    "manage_gpu_host": "action",
}
VALUES = {
    "manage_run": {
        "list_runs",
        "list_jobs",
        "list_experiments",
        "get_run",
        "get_metrics",
        "export_run",
        "reproduce",
        "playback_meta",
        "playback_frames",
        "playback_detail",
        "pipeline_events",
    },
    "run_analysis": {"coverage_delta", "correlation", "recommend_stations", "data_dictionary"},
    "algorithm_lab": {"list", "run", "compare"},
    "gpu_compute_kernel": {
        "link_budget",
        "monte_carlo",
        "coverage",
        "doppler",
        "coupling",
        "ray_aabb",
        "orbit_visibility",
    },
    "manage_scheduler": {"status", "control", "diagnostic_step"},
    "manage_gpu_host": {
        "health",
        "host_status",
        "engine_backends",
        "capabilities",
        "list_presets",
        "list_constellations",
    },
}
#: The operations of the two kernels that compute several things, and nothing for the others.
OPERATIONS = {
    "coupling": {"pairwise_geometry", "band_overlap", "in_band_power", "prune_mask"},
    "orbit_visibility": {"walker_positions", "visibility_matrix", "inter_satellite_los"},
}

NOT_VALID = "SCHEMA_VALIDATION_ERROR"
NOT_FOUND = "RESOURCE_NOT_FOUND"
FORBIDDEN = "FORBIDDEN"
LIVE_SITE = "SITE_BOUNDARY_LOCKED"
UNAVAILABLE = "ENGINE_UNAVAILABLE"
INTERNAL = "INTERNAL_ERROR"
#: The keys of the envelope a failed call answers with.
ENVELOPE = frozenset({"error_code", "http_status", "message", "details", "hint"})
#: The shape of every refusal that names its argument.
REFUSAL = frozenset({"argument", "reason"})
#: A job whose state will not change again.
ENDED = (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED)
#: The six stages of the job pipeline, in the order a job passes through them.
STAGES = [
    "gateway_ingest",
    "compile_validate",
    "materialize",
    "engine_run",
    "analyze_verify",
    "archive",
]

#: How every account of these tests signs in.
PASSPHRASE = "the-passphrase-of-every-account-of-these-tests"
#: The largest integer of 64 bits: the most a seed may be.
MAX_SEED = (1 << 63) - 1

REPO_ROOT = Path(__file__).resolve().parents[2]


def tiny_scenario(scenario_id: str, duration_s: float = 0.3) -> dict[str, Any]:
    """The smallest scenario with packets to play back: two nodes forty metres apart, one link
    and one flow of a hundred packets a second for ``duration_s``, as an agent would send it."""
    slot = {"frame_duration_s": 0.01, "slots_per_frame": 10, "tx_slots": [0]}
    interface = {
        "interface_id": "rf0",
        "band_center_hz": 2.4e9,
        "bandwidth_hz": 20e6,
        "tx_power_dbm": 20.0,
        "antenna": {"type": "ant.isotropic.v1", "version": "1.0.0"},
        "protocol_stack": {"type": "mac.tdma.v1", "version": "1.0.0", "params": slot},
    }
    profile = {
        "profile_id": "node",
        "role": "terminal",
        "mobility": {"type": "mob.static.v1", "version": "1.0.0"},
        "interfaces": [interface],
    }
    return {
        "scenario_id": scenario_id,
        "duration_s": duration_s,
        "environment": {"propagation": {"type": "prop.free_space.v1", "version": "1.0.0"}},
        "node_profiles": {"node": profile},
        "nodes": {
            "a": {"node_id": "a", "profile_id": "node", "position_m": [0.0, 0.0, 1.5]},
            "b": {"node_id": "b", "profile_id": "node", "position_m": [40.0, 0.0, 1.5]},
        },
        "logical_links": {
            "a>b": {
                "link_id": "a>b",
                "src_node_id": "a",
                "src_interface_id": "rf0",
                "dst_node_id": "b",
                "dst_interface_id": "rf0",
            }
        },
        "traffic_flows": {
            "f": {
                "flow_id": "f",
                "src_node_id": "a",
                "dst_node_id": "b",
                "model": {
                    "type": "traffic.cbr.v1",
                    "version": "1.0.0",
                    "params": {"rate_pps": 100.0},
                },
                "start_s": 0.0,
                "stop_s": duration_s,
                "packet_size_bytes": 64,
                "mcs": 0,
            }
        },
        "base_seed": 7,
    }


def _laboratory(venue_id: str) -> TwinVenue:
    """A plain venue over the laboratory's ground, without a Live Site, for a user to store."""
    return TwinVenue(
        venue_id=venue_id,
        version="1.0.0",
        name=f"The laboratory {venue_id}",
        kind=VenueKind.INDOOR_LAB,
        bounds_m=(0.0, 17.85, 0.0, 6.9, 0.0, 3.2),
    )


def _cycle() -> dict[str, Any]:
    """An argument that contains itself: no tree, and no structure JSON carries."""
    cyclic: dict[str, Any] = {"inside": 1}
    cyclic["itself"] = cyclic
    return cyclic


def _not_json(name: str) -> Any:
    """``json`` calls this for ``NaN``, ``Infinity`` and ``-Infinity``, which are not JSON."""
    raise ValueError(f"{name} is not a JSON value")


def _finite_everywhere(value: Any) -> None:
    """Fail if a number of ``value`` is not finite, wherever it lies."""
    if isinstance(value, float):
        assert np.isfinite(value), value
    elif isinstance(value, dict):
        for item in value.values():
            _finite_everywhere(item)
    elif isinstance(value, list):
        for item in value:
            _finite_everywhere(item)


# ---------------------------------------------------------------------------
# One real gateway, three accounts signed in through it, and how a tool is called
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Rig:
    """A gateway over a real store, the server under test, and three accounts the gateway itself
    authenticated."""

    service: GatewayService
    server: McpServer
    admin: UserRecord
    owner: UserRecord
    other: UserRecord


@dataclass(frozen=True)
class Answer:
    """What one ``tools/call`` answered: its payload, whether it is a failure, and its text."""

    payload: dict[str, Any]
    is_error: bool
    text: str


def _call(
    rig: Rig,
    user: UserRecord,
    tool: str,
    arguments: dict[str, Any],
    *,
    budget: int = DEFAULT_MAX_RESPONSE_BYTES,
) -> Answer:
    """Call ``tool`` with ``arguments`` as ``user``, through the dispatcher and no shortcut.

    What comes back is read as a client reads it: the same data as text and as
    ``structuredContent``, both strict JSON inside the context budget.
    """
    context = McpContext(service=rig.service, actor=user, max_response_bytes=budget)
    message = {
        "jsonrpc": "2.0",
        "id": 11,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    }
    response = rig.server.handle_message(context, message)
    assert response is not None and set(response) == {"jsonrpc", "id", "result"}, response
    result: dict[str, Any] = response["result"]
    assert isinstance(result, dict) and set(result) == {"content", "structuredContent", "isError"}
    assert [block["type"] for block in result["content"]] == ["text"]
    text: str = result["content"][0]["text"]
    payload = result["structuredContent"]
    assert isinstance(payload, dict)
    assert json.loads(text, parse_constant=_not_json) == payload
    assert len(text.encode("utf-8")) <= budget
    _finite_everywhere(payload)
    return Answer(payload, result["isError"] is True, text)


def _ok(
    rig: Rig,
    user: UserRecord,
    tool: str,
    arguments: dict[str, Any],
    *,
    budget: int = DEFAULT_MAX_RESPONSE_BYTES,
) -> dict[str, Any]:
    """The payload of a call that succeeded, sent whole: nothing of it was cut for the budget."""
    answer = _call(rig, user, tool, arguments, budget=budget)
    assert answer.is_error is False, answer.payload
    assert "truncated" not in answer.payload, answer.payload
    return answer.payload


def _refused(
    rig: Rig, user: UserRecord, tool: str, code: str, status: int, arguments: dict[str, Any]
) -> dict[str, Any]:
    """The envelope of a call that was refused with ``code``, at the status its code stands for."""
    answer = _call(rig, user, tool, arguments)
    assert answer.is_error is True, answer.payload
    assert set(answer.payload) == ENVELOPE, answer.payload
    assert answer.payload["error_code"] == code, answer.payload
    assert answer.payload["http_status"] == status, answer.payload
    assert answer.payload["message"] and answer.payload["hint"]
    return answer.payload


def _bad(
    rig: Rig, user: UserRecord, tool: str, arguments: dict[str, Any], argument: str
) -> dict[str, Any]:
    """The envelope of a call refused with a 400 that names ``argument``."""
    payload = _refused(rig, user, tool, NOT_VALID, 400, arguments)
    assert set(payload["details"]) >= REFUSAL, payload
    assert payload["details"]["argument"] == argument, payload
    assert argument in payload["message"], payload
    return payload


def _settled(rig: Rig, job_id: str, *, timeout_s: float = 180.0) -> JobResponse:
    """The job once the gateway records it as ended, read without the tools under test."""
    deadline = time.monotonic() + timeout_s
    job = rig.service.get_job(job_id)
    while job.status not in ENDED:
        if time.monotonic() > deadline:
            raise AssertionError(f"job {job_id} did not end within {timeout_s:g} s")
        time.sleep(0.02)
        job = rig.service.get_job(job_id)
    return job


def _run_of(rig: Rig, actor: UserRecord, scenario_id: str, duration_s: float = 0.3) -> JobResponse:
    """A single run of ``actor``'s that succeeded, submitted as the gateway's own API submits it."""
    request = JobSubmitRequest(
        job_kind=JobKind.SINGLE_RUN,
        scenario=ScenarioSpec.model_validate(tiny_scenario(scenario_id, duration_s)),
    )
    job = _settled(rig, rig.service.submit_job(request, None, actor=actor).job_id)
    assert job.status is JobStatus.SUCCEEDED, job
    return job


@pytest.fixture(scope="module")
def rig(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Rig]:
    """A gateway over a real store in a temporary directory, and the server under test.

    Its first account is the administrator the store is opened with; the two others are created
    through the gateway, and all three are then read back from a real sign-in, as a transport
    reads a caller.
    """
    with SqliteArtifactStore(tmp_path_factory.mktemp("m4-t09-tools") / "store") as store:
        service = GatewayService(store)
        try:
            admin = service.bootstrap_administrator("admin", PASSPHRASE)
            service.create_user(admin, "alice", PASSPHRASE, is_admin=False)
            service.create_user(admin, "bob", PASSPHRASE, is_admin=False)
            signed_in = []
            for username in ("admin", "alice", "bob"):
                session = service.sign_in(username, PASSPHRASE)
                user = service.authenticate(session_id=session.session_id)
                assert user is not None and user.username == username
                signed_in.append(user)
            server = McpServer()
            register_exec_gpu_tools(server)
            yield Rig(service, server, *signed_in)
        finally:
            service.close()


@pytest.fixture(scope="module")
def finished(rig: Rig) -> JobResponse:
    """A run of the owner's that succeeded, folded into three windows of 100 ms."""
    return _run_of(rig, rig.owner, "m4-t09-run")


@pytest.fixture(scope="module")
def long_run(rig: Rig) -> JobResponse:
    """A run of the owner's that succeeded, of twelve seconds: a hundred and twenty windows."""
    return _run_of(rig, rig.owner, "m4-t09-long-run", duration_s=12.0)


@pytest.fixture(scope="module")
def others_run(rig: Rig) -> JobResponse:
    """A run that belongs to another user, of a scenario named apart from the owner's."""
    return _run_of(rig, rig.other, "m4-t09-other-run")


@pytest.fixture(scope="module")
def experiment(rig: Rig) -> JobResponse:
    """An experiment of the owner's that succeeded, of one run."""
    spec = ExperimentSpec(
        experiment_id="m4-t09-experiment",
        scenario=ScenarioSpec.model_validate(tiny_scenario("m4-t09-experiment")),
        seed_list=(7,),
    )
    request = JobSubmitRequest(job_kind=JobKind.EXPERIMENT, experiment=spec)
    job = _settled(rig, rig.service.submit_job(request, None, actor=rig.owner).job_id)
    assert job.status is JobStatus.SUCCEEDED, job
    return job


@dataclass(frozen=True)
class Fields:
    """Two coverage fields of one grid over two public venues, and one over a venue of another
    user alone."""

    current: str
    baseline: str
    current_values: list[list[float]]
    baseline_values: list[list[float]]
    private: str


@pytest.fixture(scope="module")
def fields(rig: Rig) -> Fields:
    """What the coverage analyses are asked about, stored by the gateway's own services."""
    grid = CoverageGridSpec(bounds_m=(0.0, 20.0, 0.0, 10.0), step_m=10.0)
    analyses = rig.service.twin_analyses
    campus = analyses.coverage_field(rig.owner, "campus-small", grid)
    laboratory = analyses.coverage_field(rig.owner, "lab-studio", grid)
    twin = rig.service.twin
    venue = _laboratory("other-lab")
    twin.save_venue(rig.other, venue)
    scene = twin.get_scene(rig.other, "lab-studio-patrol-marked-walks").bundle
    twin.save_scene(
        rig.other,
        scene.model_copy(
            update={
                "bundle_id": "other-lab-scene",
                "venue": TwinVenueRef(
                    venue_id="other-lab", version="1.0.0", sha256=sha256_canonical(venue)
                ),
            }
        ),
    )
    private = analyses.coverage_field(
        rig.other, "other-lab", CoverageGridSpec(bounds_m=(0.0, 17.0, 0.0, 6.0), step_m=1.0)
    )
    return Fields(
        campus.field_id,
        laboratory.field_id,
        [list(row) for row in campus.values],
        [list(row) for row in laboratory.values],
        private.field_id,
    )


@pytest.fixture(scope="module")
def lab_session(rig: Rig) -> str:
    """A session of the owner's on the laboratory's scene, whose Live Site locks stations."""
    bundle = rig.service.twin.get_scene(rig.owner, "lab-studio-patrol-marked-walks").bundle
    opened = rig.service.twin.create_session(rig.owner, bundle, EngineBackendKind.PYTHON_REF, 100)
    return opened.session_id


@pytest.fixture(scope="module")
def others_session(rig: Rig) -> str:
    """A session of another user's on the same scene."""
    bundle = rig.service.twin.get_scene(rig.other, "lab-studio-patrol-marked-walks").bundle
    opened = rig.service.twin.create_session(rig.other, bundle, EngineBackendKind.PYTHON_REF, 100)
    return opened.session_id


def _no_pytorch(*_: Any, **__: Any) -> ComputeDevice:
    """A device probe as a host without PyTorch answers it: NumPy, and nothing else."""
    return ComputeDevice(backend=NUMPY_BACKEND, device="cpu", numpy_version=np.__version__)


# ---------------------------------------------------------------------------
# Registration: six tools, each with a schema that says what it needs
# ---------------------------------------------------------------------------


def test_the_six_tools_register_on_an_empty_server_and_on_the_server_a_transport_builds() -> None:
    """Exactly the six tools, each once, on a server of their own and on the server a transport
    builds, which registers them itself; and a second server is given its own copies."""
    alone = McpServer()
    register_exec_gpu_tools(alone)
    assert [tool["name"] for tool in alone.list_tools()] == sorted(TOOLS)

    # The server a transport builds holds the six already, once each, beside the thirty-nine
    # other tools: registering them on it again is refused, and changes nothing on it.
    transported = build_mcp_server()
    listed = transported.list_tools()
    names = [tool["name"] for tool in listed]
    assert len(listed) == 45 == len(set(names))
    assert [name for name in names if name in TOOLS] == sorted(TOOLS)
    with pytest.raises(ValueError, match="already registered"):
        register_exec_gpu_tools(transported)
    assert transported.list_tools() == listed
    # Nothing one server keeps of its schemas is what another server is given.
    mine = next(tool for tool in alone.list_tools() if tool["name"] == TOOLS[0])
    mine["inputSchema"]["properties"].clear()
    theirs = next(tool for tool in transported.list_tools() if tool["name"] == TOOLS[0])
    assert set(theirs["inputSchema"]["properties"]) == set(_schema_of(TOOLS[0])["properties"])

    with pytest.raises(ValueError, match="already registered"):
        register_exec_gpu_tools(alone)


def _schema_of(tool: str) -> dict[str, Any]:
    """The input schema of ``tool`` as a server of its own lists it."""
    server = McpServer()
    register_exec_gpu_tools(server)
    listed = next(item for item in server.list_tools() if item["name"] == tool)
    return cast("dict[str, Any]", listed["inputSchema"])


@pytest.mark.parametrize("tool", TOOLS)
def test_each_tool_declares_a_valid_schema_that_says_what_it_takes(tool: str) -> None:
    """The input schema is valid JSON Schema, an object whose every property has a type and says
    what it is for; the name each tool is asked by is required and lists every value it takes."""
    server = McpServer()
    register_exec_gpu_tools(server)
    described = next(item for item in server.list_tools() if item["name"] == tool)

    assert described["description"].strip()
    schema = described["inputSchema"]
    Draft202012Validator.check_schema(schema)
    assert schema["type"] == "object"
    assert schema["required"] == [CHOICE[tool]]
    assert set(schema["properties"]) >= {CHOICE[tool]}
    for name, property_ in schema["properties"].items():
        kinds = property_["type"]
        assert isinstance(kinds, str) or all(isinstance(kind, str) for kind in kinds)
        assert property_["description"].strip(), name
    assert set(schema["properties"][CHOICE[tool]]["enum"]) == VALUES[tool]
    # The schema itself refuses what the tool refuses: a name the tool does not know.
    validator = Draft202012Validator(schema)
    wrong = {CHOICE[tool]: "teleport"}
    assert not validator.is_valid(wrong), wrong
    assert validator.is_valid({CHOICE[tool]: next(iter(VALUES[tool]))})


def test_the_schema_of_the_kernels_declares_their_operations_and_compute_backends() -> None:
    """An agent learns from ``tools/list`` which kernels take an operation and which compute
    backends there are, and that an argument two kernels share is declared once."""
    properties = _schema_of("gpu_compute_kernel")["properties"]

    assert set(properties["operation"]["enum"]) == set().union(*OPERATIONS.values())
    assert properties["compute_backend"]["enum"] == ["numpy", "torch_cpu", "cuda"]
    # Five names are taken by two kernels in two shapes, and none of them is declared twice.
    for shared in ("exponent", "bandwidth_hz", "noise_figure_db", "rx_gain_db", "distance_m"):
        assert properties[shared]["type"] == ["number", "array"], shared
        assert "link_budget" in properties[shared]["description"], shared


def test_only_the_three_that_change_nothing_say_they_read() -> None:
    """Three of the six carry MCP's own hint that they change nothing. ``run_analysis`` does not,
    since a refused recommendation is written to the audit records; ``manage_run`` submits a job;
    and ``manage_scheduler`` is an Administrator's because it changes the scheduler."""
    server = McpServer()
    register_exec_gpu_tools(server)

    for tool in server.list_tools():
        claims_to_read = tool.get("annotations", {}).get("readOnlyHint") is True
        assert claims_to_read == (tool["name"] in READERS), tool["name"]


# ---------------------------------------------------------------------------
# Hostile arguments: refused with a 400 on every tool, and nothing raised
# ---------------------------------------------------------------------------


def _named(name: str, value: str, **rest: Any) -> dict[str, Any]:
    """Arguments that name what is asked of a tool, and carry ``rest`` beside it."""
    return {name: value, **rest}


def _hostile() -> list[pytest.ParameterSet]:
    """A hostile argument for every tool, and the argument each is refused for."""
    cases: list[pytest.ParameterSet] = []
    for tool in TOOLS:
        name, first = CHOICE[tool], sorted(VALUES[tool])[0]

        named = partial(_named, name, first)

        cases += [
            pytest.param(
                tool, {"detail": "nothing names what is asked"}, name, id=f"{tool}-nothing"
            ),
            pytest.param(tool, {name: None}, name, id=f"{tool}-null-name"),
            pytest.param(tool, {name: "teleport"}, name, id=f"{tool}-unknown"),
            pytest.param(tool, {name: True}, name, id=f"{tool}-boolean-name"),
            pytest.param(
                tool, named(where={"deep": [1.0, float("nan")]}), "where", id=f"{tool}-nan"
            ),
            pytest.param(tool, named(where=[float("inf")]), "where", id=f"{tool}-infinite"),
            pytest.param(
                tool, named(where={"deep": ["text", "\ud800"]}), "where", id=f"{tool}-surrogate"
            ),
            pytest.param(
                tool, named(where={"\udfff": "text"}), "where", id=f"{tool}-surrogate-key"
            ),
            pytest.param(tool, named(where=_cycle()), "where", id=f"{tool}-cycle"),
            pytest.param(
                tool, named(where={"deep": [10**5000]}), "where", id=f"{tool}-huge-number"
            ),
        ]
    sweep = {"kernel": "monte_carlo", "mean_sinr_db": 1.0, "shadowing_std_db": 1.0}
    link = {"kernel": "link_budget", "freq_hz": 1.0, "tx_power_dbm": 1.0}
    algorithm = {"action": "run", "algorithm_id": "plugins_examples.mc_fm_benchmark"}
    cases += [
        pytest.param("manage_run", {"action": "list_runs", "limit": True}, "limit", id="run-bool"),
        pytest.param(
            "manage_run",
            {"action": "list_runs", "limit": 2**63},
            "limit",
            id="run-count",
        ),
        pytest.param(
            "manage_run", {"action": "get_run", "run_id": ""}, "run_id", id="run-empty-id"
        ),
        pytest.param(
            "run_analysis",
            {"action": "data_dictionary", "offset": False},
            "offset",
            id="analysis-bool",
        ),
        pytest.param(
            "run_analysis",
            {"action": "correlation", "run_id": "r", "window_idx": True},
            "window_idx",
            id="analysis-window",
        ),
        pytest.param(
            "run_analysis",
            {"action": "correlation", "run_id": "r", "where": _cycle()},
            "where",
            id="analysis-cycle",
        ),
        pytest.param(
            "algorithm_lab",
            algorithm | {"inputs": {"seed": True}},
            "inputs",
            id="algorithm-bool-seed",
        ),
        pytest.param(
            "algorithm_lab",
            algorithm | {"inputs": {"seed": MAX_SEED + 1}},
            "inputs",
            id="algorithm-seed",
        ),
        pytest.param(
            "algorithm_lab",
            algorithm | {"params": {"grid": "\ud800"}},
            "params",
            id="algorithm-text",
        ),
        pytest.param("gpu_compute_kernel", sweep | {"seed": True}, "seed", id="kernel-bool-seed"),
        pytest.param(
            "gpu_compute_kernel", sweep | {"seed": MAX_SEED + 1}, "seed", id="kernel-seed-beyond"
        ),
        pytest.param(
            "gpu_compute_kernel", sweep | {"num_trials": True}, "num_trials", id="kernel-bool-count"
        ),
        pytest.param(
            "gpu_compute_kernel", link | {"distance_m": [10**5000]}, "distance_m", id="kernel-huge"
        ),
        pytest.param(
            "gpu_compute_kernel", link | {"distance_m": [1.0, True]}, "distance_m", id="kernel-bool"
        ),
        pytest.param(
            "gpu_compute_kernel", link | {"distance_m": ["100"]}, "distance_m", id="kernel-text"
        ),
        pytest.param(
            "gpu_compute_kernel", link | {"distance_m": float("nan")}, "distance_m", id="kernel-nan"
        ),
        pytest.param(
            "gpu_compute_kernel",
            link | {"distance_m": [[[1.0]]]},
            "distance_m",
            id="kernel-too-deep",
        ),
        pytest.param(
            "gpu_compute_kernel", {"kernel": "coupling"}, "operation", id="kernel-no-operation"
        ),
        pytest.param(
            "gpu_compute_kernel",
            {"kernel": "coupling", "operation": "inverse"},
            "operation",
            id="kernel-unknown-operation",
        ),
        pytest.param(
            "gpu_compute_kernel",
            {"kernel": "link_budget", "operation": "pairwise_geometry"},
            "operation",
            id="kernel-operation-unasked",
        ),
        pytest.param(
            "gpu_compute_kernel",
            {"kernel": "orbit_visibility", "operation": "walker_positions"},
            "orbits",
            id="kernel-orbits-missing",
        ),
        pytest.param(
            "manage_scheduler",
            {"action": "control", "max_job_workers": True},
            "max_job_workers",
            id="scheduler-bool",
        ),
        pytest.param(
            "manage_scheduler",
            {"action": "control", "paused": "yes"},
            "paused",
            id="scheduler-text-flag",
        ),
        pytest.param(
            "manage_scheduler",
            {"action": "control"},
            "max_job_workers",
            id="scheduler-nothing-named",
        ),
    ]
    return cases


@pytest.mark.parametrize("tool, arguments, argument", _hostile())
def test_hostile_arguments_are_refused_with_a_400_and_raise_nothing(
    rig: Rig,
    caplog: pytest.LogCaptureFixture,
    tool: str,
    arguments: dict[str, Any],
    argument: str,
) -> None:
    """Whatever a caller sends that no tool takes — a missing, null or unknown name, a boolean
    for a count, a number that is not finite, a lone surrogate as a value or as a key, a
    structure that contains itself, a whole number too large for any float, a seed beyond 64
    bits, an operation a kernel does not compute — is refused with a schema error that names the
    argument at fault. Nothing reaches the caller as an internal error, and the server logs no
    exception."""
    # The scheduler's arguments are read only once its guard has let an Administrator through.
    user = rig.admin if tool == "manage_scheduler" else rig.owner
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="wsim.mcp.registry"):
        payload = _bad(rig, user, tool, arguments, argument)
    assert payload["message"].isascii() or payload["message"].encode("utf-8")
    assert [record for record in caplog.records if record.name == "wsim.mcp.registry"] == []


def test_a_cycle_in_the_arguments_of_a_kernel_is_refused_before_the_kernel_sees_them(
    rig: Rig,
) -> None:
    """An array that contains itself is refused by name, where a kernel would have read it
    without end."""
    rows: list[Any] = [[0.0, 0.0, 0.0]]
    rows.append(rows)
    refused = _bad(
        rig,
        rig.owner,
        "gpu_compute_kernel",
        {"kernel": "coupling", "operation": "pairwise_geometry", "source_positions_m": rows},
        "source_positions_m",
    )
    assert refused["details"]["reason"] == "not_a_tree"


def test_a_structure_given_twice_but_no_cycle_is_refused_too_and_costs_one_walk(
    rig: Rig,
) -> None:
    """An array or an object given twice is not a tree either. Each is entered once, so that a
    structure which repeats itself at every level is refused at once and not walked apart."""
    shared: list[Any] = [1.0]
    repeated = shared
    for _ in range(40):
        repeated = [repeated, repeated]
    refused = _bad(
        rig,
        rig.owner,
        "manage_gpu_host",
        {"action": "health", "where": repeated},
        "where",
    )
    assert refused["details"]["reason"] == "not_a_tree"


# ---------------------------------------------------------------------------
# manage_run: what the user's jobs made, read through the gateway
# ---------------------------------------------------------------------------


def _ids(entries: list[dict[str, Any]], key: str) -> set[Any]:
    return {entry[key] for entry in entries}


def _jobs_of(rig: Rig, user: UserRecord) -> list[dict[str, Any]]:
    """The jobs of ``user`` as the gateway's own listing gives them, newest first."""
    return [
        job.model_dump(mode="json")
        for job in listings.list_jobs(rig.service.store, user, limit=200)
    ]


def test_manage_run_lists_the_users_own_runs_jobs_and_experiments_and_an_administrator_everyone(
    rig: Rig,
    finished: JobResponse,
    long_run: JobResponse,
    others_run: JobResponse,
    experiment: JobResponse,
) -> None:
    """A user lists what their own jobs produced, newest first, and nothing of anybody else's; an
    Administrator lists the whole host. Each entry is what the gateway's own listing gives."""
    mine = _ok(rig, rig.owner, "manage_run", {"action": "list_runs"})["runs"]
    theirs = _ok(rig, rig.other, "manage_run", {"action": "list_runs"})["runs"]
    everyones = _ok(rig, rig.admin, "manage_run", {"action": "list_runs"})["runs"]

    own = {finished.target_ref_id, long_run.target_ref_id}
    assert own <= _ids(mine, "run_id")
    assert others_run.target_ref_id not in _ids(mine, "run_id")
    assert _ids(theirs, "run_id") == {others_run.target_ref_id}
    assert _ids(everyones, "run_id") >= own | {others_run.target_ref_id}
    first = next(run for run in mine if run["run_id"] == finished.target_ref_id)
    assert (first["scenario_id"], first["runner_state"]) == ("m4-t09-run", "succeeded")
    assert set(first) == {
        "run_id",
        "scenario_id",
        "experiment_id",
        "runner_state",
        "termination_reason",
        "confidence_level",
        "metrics",
    }

    assert _ok(rig, rig.owner, "manage_run", {"action": "list_jobs"})["jobs"] == _jobs_of(
        rig, rig.owner
    )
    jobs = _jobs_of(rig, rig.owner)
    assert {finished.job_id, experiment.job_id, long_run.job_id} <= _ids(jobs, "job_id")
    assert others_run.job_id not in _ids(jobs, "job_id")
    assert _ids(_jobs_of(rig, rig.other), "job_id") == {others_run.job_id}
    assert others_run.job_id in _ids(_jobs_of(rig, rig.admin), "job_id")
    # The state a caller names is the only one listed, by the name the gateway gives it.
    succeeded = _ok(rig, rig.owner, "manage_run", {"action": "list_jobs", "status": "succeeded"})[
        "jobs"
    ]
    assert succeeded and {job["status"] for job in succeeded} == {"succeeded"}
    assert (
        _ok(rig, rig.owner, "manage_run", {"action": "list_jobs", "status": "failed"})["jobs"] == []
    )
    _bad(rig, rig.owner, "manage_run", {"action": "list_jobs", "status": "done"}, "status")

    experiments = _ok(rig, rig.owner, "manage_run", {"action": "list_experiments"})["experiments"]
    assert _ids(experiments, "experiment_id") == {"m4-t09-experiment"}
    assert (experiments[0]["run_count"], experiments[0]["succeeded_run_count"]) == (1, 1)
    assert experiments[0]["submitted_by_user_id"] == rig.owner.user_id
    assert _ok(rig, rig.other, "manage_run", {"action": "list_experiments"})["experiments"] == []
    assert (
        len(_ok(rig, rig.admin, "manage_run", {"action": "list_experiments"})["experiments"]) == 1
    )


def test_manage_run_pages_a_listing_by_limit_and_by_the_entry_before(
    rig: Rig, finished: JobResponse, long_run: JobResponse
) -> None:
    """A listing holds at most ``limit`` entries; ``before`` names the last entry of the page
    before, and one that names nothing is not found."""
    every = _ok(rig, rig.owner, "manage_run", {"action": "list_jobs"})["jobs"]
    assert len(every) >= 2
    first = _ok(rig, rig.owner, "manage_run", {"action": "list_jobs", "limit": 1})["jobs"]
    assert first == every[:1]
    second = _ok(
        rig,
        rig.owner,
        "manage_run",
        {"action": "list_jobs", "limit": 1, "before": first[0]["job_id"]},
    )["jobs"]
    assert second == every[1:2]
    rest = _ok(
        rig,
        rig.owner,
        "manage_run",
        {"action": "list_jobs", "limit": 200, "before": first[0]["job_id"]},
    )["jobs"]
    assert rest == every[1:]
    _refused(
        rig, rig.owner, "manage_run", NOT_FOUND, 404, {"action": "list_jobs", "before": "job-none"}
    )
    # A cursor that names no job is not found, as an unknown one is not.
    _refused(rig, rig.owner, "manage_run", NOT_FOUND, 404, {"action": "list_jobs", "before": " "})


@pytest.mark.parametrize("limit", [0, -1, 201, 2**63, 1.5])
def test_manage_run_refuses_a_limit_outside_its_bounds(rig: Rig, limit: Any) -> None:
    """A listing holds from one to 200 entries, and a limit outside that is refused before
    anything is listed, whichever listing or page it is asked of."""
    for action in ("list_runs", "list_jobs", "list_experiments", "pipeline_events"):
        _bad(rig, rig.owner, "manage_run", {"action": action, "limit": limit}, "limit")


def test_manage_run_reads_a_run_its_metrics_and_its_playback_for_its_owner(
    rig: Rig, finished: JobResponse
) -> None:
    """The manifest, the metrics with their reports, and the three tiers of the playback are the
    gateway's own answers, read for a run the caller may read."""
    run_id = finished.target_ref_id

    manifest = _ok(rig, rig.owner, "manage_run", {"action": "get_run", "run_id": run_id})
    assert manifest == {"manifest": rig.service.get_run(run_id).manifest.model_dump(mode="json")}
    assert manifest["manifest"]["runner_state"] == "succeeded"
    metrics = _ok(rig, rig.owner, "manage_run", {"action": "get_metrics", "run_id": run_id})
    assert metrics == rig.service.get_run_metrics(run_id).model_dump(mode="json")
    assert metrics["confidence_level"] == manifest["manifest"]["confidence_level"]

    meta = _ok(rig, rig.owner, "manage_run", {"action": "playback_meta", "run_id": run_id})
    assert (meta["run_id"], meta["frame_count"], meta["window_ms"]) == (run_id, 3, 100)
    assert {node["node_id"] for node in meta["nodes"]} == {"a", "b"}

    page = _ok(rig, rig.owner, "manage_run", {"action": "playback_frames", "run_id": run_id})
    assert (page["from_idx"], page["limit"], page["total_frames"]) == (0, 50, 3)
    assert len(page["frames"]) == 3
    assert page["next_from_idx"] is None
    one = _ok(
        rig,
        rig.owner,
        "manage_run",
        {"action": "playback_frames", "run_id": run_id, "from_idx": 1, "limit": 1},
    )
    assert (one["from_idx"], one["limit"], len(one["frames"]), one["next_from_idx"]) == (
        1,
        1,
        1,
        2,
    )
    # A window of another length folds the run into another number of windows.
    folded = _ok(
        rig,
        rig.owner,
        "manage_run",
        {"action": "playback_frames", "run_id": run_id, "window_ms": 50},
    )
    assert (folded["total_frames"], len(folded["frames"])) == (6, 6)

    detail = _ok(
        rig,
        rig.owner,
        "manage_run",
        {"action": "playback_detail", "run_id": run_id, "window_idx": 0, "node_id": "a"},
    )
    assert (detail["run_id"], detail["window_idx"], detail["node_id"]) == (run_id, 0, "a")
    assert detail["packets"]
    _refused(
        rig,
        rig.owner,
        "manage_run",
        NOT_FOUND,
        404,
        {"action": "playback_detail", "run_id": run_id, "window_idx": 99, "node_id": "a"},
    )
    for named, arguments in (
        ("window_idx", {"action": "playback_detail", "run_id": run_id, "node_id": "a"}),
        ("node_id", {"action": "playback_detail", "run_id": run_id, "window_idx": 0}),
        ("from_idx", {"action": "playback_frames", "run_id": run_id, "from_idx": -1}),
        ("from_idx", {"action": "playback_frames", "run_id": run_id, "from_idx": True}),
        ("window_ms", {"action": "playback_frames", "run_id": run_id, "window_ms": 0}),
        (
            "window_ms",
            {"action": "playback_meta", "run_id": run_id, "window_ms": MAX_WINDOW_MS + 1},
        ),
        ("run_id", {"action": "get_run", "run_id": 7}),
        ("run_id", {"action": "export_run"}),
    ):
        # Refused before the run is looked for: an unknown run would be a 404, not this.
        _bad(rig, rig.owner, "manage_run", arguments, named)
    assert MAX_WINDOW_MS in (
        _ok(
            rig,
            rig.owner,
            "manage_run",
            {"action": "playback_meta", "run_id": run_id, "window_ms": MAX_WINDOW_MS},
        )["window_ms"],
        MAX_WINDOW_MS,
    )


def test_manage_run_does_not_find_another_users_run_job_or_trace(
    rig: Rig, finished: JobResponse, others_run: JobResponse
) -> None:
    """A run, a job or a trace of anybody else's is not found, exactly as an unknown one is not,
    whatever the caller already knows about it; an Administrator reads any of them."""
    run_id, trace_id = finished.target_ref_id, finished.result["trace_id"]
    for arguments, named in (
        ({"action": "get_run", "run_id": run_id}, run_id),
        ({"action": "get_metrics", "run_id": run_id}, run_id),
        ({"action": "export_run", "run_id": run_id}, run_id),
        ({"action": "reproduce", "run_id": run_id}, run_id),
        ({"action": "playback_meta", "run_id": run_id}, run_id),
        ({"action": "playback_frames", "run_id": run_id}, run_id),
        ({"action": "playback_detail", "run_id": run_id, "window_idx": 0, "node_id": "a"}, run_id),
        ({"action": "pipeline_events", "run_id": run_id}, run_id),
        ({"action": "pipeline_events", "job_id": finished.job_id}, finished.job_id),
        ({"action": "pipeline_events", "trace_id": trace_id}, trace_id),
        (
            {"action": "pipeline_events", "job_id": finished.job_id, "trace_id": trace_id},
            finished.job_id,
        ),
    ):
        refused = _refused(rig, rig.other, "manage_run", NOT_FOUND, 404, arguments)
        assert named in refused["details"].values(), refused
    # The same call for a run that nobody's job made is refused in the same words.
    for action in ("get_run", "get_metrics", "export_run", "playback_meta", "reproduce"):
        unknown = _refused(
            rig, rig.owner, "manage_run", NOT_FOUND, 404, {"action": action, "run_id": "run-none"}
        )
        assert unknown["message"] == "run run_id='run-none' is not registered"
    foreign = _refused(
        rig, rig.other, "manage_run", NOT_FOUND, 404, {"action": "get_run", "run_id": run_id}
    )
    assert foreign["message"] == f"run run_id='{run_id}' is not registered"
    assert _ok(rig, rig.admin, "manage_run", {"action": "get_run", "run_id": run_id})["manifest"]
    assert _ok(
        rig,
        rig.admin,
        "manage_run",
        {"action": "playback_meta", "run_id": others_run.target_ref_id},
    )


def test_manage_run_reproduces_a_run_for_its_owner_and_for_nobody_else(
    rig: Rig, finished: JobResponse
) -> None:
    """A reproduction is a job like any other: admitted for the user who may read the run and
    answered with at once, and not submitted at all for anybody else."""
    run_id = finished.target_ref_id
    before = len(_jobs_of(rig, rig.other))
    _refused(
        rig, rig.other, "manage_run", NOT_FOUND, 404, {"action": "reproduce", "run_id": run_id}
    )
    assert len(_jobs_of(rig, rig.other)) == before

    job = _ok(
        rig,
        rig.owner,
        "manage_run",
        {"action": "reproduce", "run_id": run_id, "idempotency_key": "m4-t09-once"},
    )
    assert job["job_kind"] == "reproduce"
    assert job["submitted_by_user_id"] == rig.owner.user_id
    assert job["status"] in ("pending", "running", "succeeded")
    ended = _settled(rig, job["job_id"])
    assert ended.status is JobStatus.SUCCEEDED, ended
    assert ended.target_ref_id == run_id
    assert ended.result["replay_mode"] == "action_log_replay"
    # The same key with the same request is answered with the job it first made, and no second
    # job is admitted for it.
    admitted = len(_jobs_of(rig, rig.owner))
    again = _ok(
        rig,
        rig.owner,
        "manage_run",
        {"action": "reproduce", "run_id": run_id, "idempotency_key": "m4-t09-once"},
    )
    assert again["job_id"] == job["job_id"]
    assert len(_jobs_of(rig, rig.owner)) == admitted

    live = _ok(
        rig,
        rig.owner,
        "manage_run",
        {"action": "reproduce", "run_id": run_id, "replay_mode": "live_reexec"},
    )
    assert live["job_id"] != job["job_id"]
    assert _settled(rig, live["job_id"]).result["replay_mode"] == "live_reexec"
    _bad(
        rig,
        rig.owner,
        "manage_run",
        {"action": "reproduce", "run_id": run_id, "replay_mode": "rewind"},
        "replay_mode",
    )


def test_manage_run_exports_a_run_as_text_within_its_bounds(
    rig: Rig,
    finished: JobResponse,
    long_run: JobResponse,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An export is the gateway's own document, in either format, with the digest of its text. It
    holds the first ``limit_frames`` windows and no more text than the tool answers with: one too
    large is refused, and says how to ask for less."""
    run_id = finished.target_ref_id
    exported = _ok(rig, rig.owner, "manage_run", {"action": "export_run", "run_id": run_id})
    assert (exported["format"], exported["record_count"]) == ("json", 3)
    assert exported["sha256"] == sha256_bytes(exported["content"].encode("utf-8"))
    assert json.loads(exported["content"])
    csv = _ok(
        rig, rig.owner, "manage_run", {"action": "export_run", "run_id": run_id, "format": "csv"}
    )
    lines = csv["content"].splitlines()
    assert (csv["format"], csv["record_count"]) == ("csv", 3)
    assert csv["sha256"] == sha256_bytes(csv["content"].encode("utf-8"))
    assert "kind" in lines[0].split(",") and "node_id" in lines[0].split(",")
    # One row for the network and one for each node of every window, under one row of headers.
    assert len(lines) == 1 + 3 * csv["record_count"]

    long_id = long_run.target_ref_id
    head = _ok(rig, rig.owner, "manage_run", {"action": "export_run", "run_id": long_id})
    assert head["record_count"] == 20  # the first twenty windows where none is named
    assert long_run.target_ref_id and rig.service.get_run_metrics(long_run.target_ref_id)
    assert len(head["content"].encode("utf-8")) <= MAX_EXPORT_BYTES
    for fmt in ("json", "csv"):
        refused = _bad(
            rig,
            rig.owner,
            "manage_run",
            {"action": "export_run", "run_id": long_id, "format": fmt, "limit_frames": 200},
            "limit_frames",
        )
        assert refused["details"]["reason"] == "export_too_large"
        assert refused["details"]["bytes"] > MAX_EXPORT_BYTES
        assert "send fewer windows" in refused["message"]
    # Where one window alone is too large there are no fewer windows to send.
    monkeypatch.setattr(tools_exec_gpu, "MAX_EXPORT_BYTES", 16)
    single = _bad(
        rig,
        rig.owner,
        "manage_run",
        {"action": "export_run", "run_id": run_id, "limit_frames": 1},
        "limit_frames",
    )
    assert "playback_frames" in single["message"]
    monkeypatch.undo()
    for limit in (0, 201, True):
        _bad(
            rig,
            rig.owner,
            "manage_run",
            {"action": "export_run", "run_id": run_id, "limit_frames": limit},
            "limit_frames",
        )
    _bad(
        rig,
        rig.owner,
        "manage_run",
        {"action": "export_run", "run_id": run_id, "format": "xml"},
        "format",
    )
    assert (
        _ok(
            rig,
            rig.owner,
            "manage_run",
            {"action": "export_run", "run_id": run_id, "format": "csv"},
        )
        == csv
    )


def test_manage_run_reads_the_call_records_of_the_users_own_jobs(
    rig: Rig, finished: JobResponse, others_run: JobResponse
) -> None:
    """The call records a job left through the pipeline are read for the user who submitted it,
    narrowed by a job, a run or a trace; another user's are not found for anybody else."""
    own = _ok(
        rig, rig.owner, "manage_run", {"action": "pipeline_events", "job_id": finished.job_id}
    )["events"]
    assert [event["stage"] for event in own] == STAGES
    assert {event["status"] for event in own} == {"succeeded"}
    assert {event["job_id"] for event in own} == {finished.job_id}
    by_run = _ok(
        rig,
        rig.owner,
        "manage_run",
        {"action": "pipeline_events", "run_id": finished.target_ref_id},
    )["events"]
    assert [event["event_id"] for event in by_run] == [event["event_id"] for event in own]
    trace_id = finished.result["trace_id"]
    by_trace = _ok(
        rig, rig.owner, "manage_run", {"action": "pipeline_events", "trace_id": trace_id}
    )["events"]
    assert [event["event_id"] for event in by_trace] == [event["event_id"] for event in own]
    page = _ok(
        rig,
        rig.owner,
        "manage_run",
        {"action": "pipeline_events", "job_id": finished.job_id, "limit": 2},
    )["events"]
    assert [event["stage"] for event in page] == STAGES[:2]
    # With nothing named, a user reads their own records alone, an Administrator everybody's.
    everything = _ok(rig, rig.owner, "manage_run", {"action": "pipeline_events", "limit": 200})[
        "events"
    ]
    assert {event["job_id"] for event in everything} <= _ids(_jobs_of(rig, rig.owner), "job_id")
    assert finished.job_id in {event["job_id"] for event in everything}
    assert others_run.job_id not in {event["job_id"] for event in everything}
    assert others_run.job_id in {
        event["job_id"]
        for event in _ok(rig, rig.admin, "manage_run", {"action": "pipeline_events", "limit": 200})[
            "events"
        ]
    }
    for arguments in (
        {"action": "pipeline_events", "job_id": ""},
        {"action": "pipeline_events", "trace_id": 5},
    ):
        _bad(
            rig,
            rig.owner,
            "manage_run",
            arguments,
            next(k for k in ("job_id", "trace_id") if k in arguments),
        )


def test_an_export_is_refused_against_a_callers_smaller_context_budget(
    rig: Rig, finished: JobResponse, long_run: JobResponse
) -> None:
    """An export is measured as it is sent. A caller whose context budget is smaller than it is
    refused against that budget, with the most it may send, and one window fits it."""
    run_id, long_id = finished.target_ref_id, long_run.target_ref_id
    too_large = _call(
        rig, rig.owner, "manage_run", {"action": "export_run", "run_id": run_id}, budget=4096
    )
    assert too_large.is_error is True
    assert too_large.payload["details"]["reason"] == "export_too_large"
    assert too_large.payload["details"]["maximum"] == 4096
    assert "4096" in too_large.payload["message"]
    one_window = _call(
        rig,
        rig.owner,
        "manage_run",
        {"action": "export_run", "run_id": long_id, "limit_frames": 1},
        budget=4096,
    )
    assert one_window.is_error is False and one_window.payload["record_count"] == 1
    # A budget no smaller than the bound changes nothing: the bound is the most, either way.
    roomy = _call(
        rig,
        rig.owner,
        "manage_run",
        {"action": "export_run", "run_id": long_id, "limit_frames": 200},
        budget=4 * 1024 * 1024,
    )
    assert roomy.is_error is True
    assert roomy.payload["details"]["maximum"] == MAX_EXPORT_BYTES


# ---------------------------------------------------------------------------
# run_analysis and algorithm_lab: the gateway's own analyses
# ---------------------------------------------------------------------------


def test_run_analysis_reads_the_data_dictionary_a_page_at_a_time(rig: Rig) -> None:
    """The dictionary names every kind of data a run leaves and one page of their fields; a
    source narrows it to its own fields, and offset and limit walk the rest."""
    dictionary = rig.service.twin_analyses.data_dictionary().model_dump(mode="json")
    whole = _ok(rig, rig.owner, "run_analysis", {"action": "data_dictionary"})
    assert whole["sources"] == dictionary["sources"]
    assert whole["engine_capability_api"] == dictionary["engine_capability_api"]
    assert (
        whole["field_count"]
        == len(dictionary["fields"])
        == sum(source["field_count"] for source in dictionary["sources"])
    )
    assert whole["fields"] == dictionary["fields"][:200]
    assert (whole["offset"], len(whole["fields"])) == (0, 200)

    source = next(item for item in dictionary["sources"] if item["source_id"] == "packet_trace")
    narrow = _ok(
        rig, rig.owner, "run_analysis", {"action": "data_dictionary", "source": "packet_trace"}
    )
    assert narrow["field_count"] == source["field_count"] == len(narrow["fields"])
    assert {field["source_id"] for field in narrow["fields"]} == {"packet_trace"}
    page = _ok(
        rig,
        rig.owner,
        "run_analysis",
        {"action": "data_dictionary", "source": "packet_trace", "offset": 2, "limit": 3},
    )
    assert page["fields"] == narrow["fields"][2:5]
    assert (page["field_count"], page["offset"]) == (source["field_count"], 2)
    past = _ok(
        rig,
        rig.owner,
        "run_analysis",
        {"action": "data_dictionary", "source": "packet_trace", "offset": source["field_count"]},
    )
    assert past["fields"] == []

    refused = _refused(
        rig, rig.owner, "run_analysis", NOT_FOUND, 404, {"action": "data_dictionary", "source": "x"}
    )
    assert "packet_trace" in refused["details"]["known"]
    for arguments, named in (
        ({"action": "data_dictionary", "limit": 201}, "limit"),
        ({"action": "data_dictionary", "offset": -1}, "offset"),
        ({"action": "data_dictionary", "source": ""}, "source"),
    ):
        _bad(rig, rig.owner, "run_analysis", arguments, named)


def test_run_analysis_takes_a_coverage_field_against_its_baseline(rig: Rig, fields: Fields) -> None:
    """The difference of two coverage fields the gateway kept is taken at every point of their
    grid, as the gateway's own analysis takes it."""
    request = {"current_field_id": fields.current, "baseline_field_id": fields.baseline}
    delta = _ok(rig, rig.owner, "run_analysis", {"action": "coverage_delta", "request": request})
    assert (delta["field_id"], delta["baseline_field_id"]) == (fields.current, fields.baseline)
    expected = [
        [current - baseline for current, baseline in zip(row, base, strict=True)]
        for row, base in zip(fields.current_values, fields.baseline_values, strict=True)
    ]
    assert delta["delta_db"] == expected
    flat = [value for row in expected for value in row]
    assert delta["mean_delta_db"] == pytest.approx(sum(flat) / len(flat))
    assert (delta["min_delta_db"], delta["max_delta_db"]) == (min(flat), max(flat))

    for arguments in (
        {"action": "coverage_delta"},
        {"action": "coverage_delta", "request": None},
        {"action": "coverage_delta", "request": "a field"},
        {"action": "coverage_delta", "request": []},
        {"action": "coverage_delta", "request": {}},
        {"action": "coverage_delta", "request": {"current_field_id": fields.current}},
        {"action": "coverage_delta", "request": {"baseline_field_id": fields.baseline}},
        {"action": "coverage_delta", "request": {**request, "extra": 1}},
    ):
        _bad(rig, rig.owner, "run_analysis", arguments, "request")
    unknown = _refused(
        rig,
        rig.owner,
        "run_analysis",
        NOT_FOUND,
        404,
        {
            "action": "coverage_delta",
            "request": {"current_field_id": "coverage-none", "baseline_field_id": fields.baseline},
        },
    )
    assert unknown["details"] == {"field_id": "coverage-none"}
    # An id that is empty names no field either, as over the gateway's own route.
    for empty in ("current_field_id", "baseline_field_id"):
        _refused(
            rig,
            rig.owner,
            "run_analysis",
            NOT_FOUND,
            404,
            {"action": "coverage_delta", "request": {**request, empty: ""}},
        )


def test_a_coverage_delta_is_not_taken_over_a_venue_the_caller_may_not_read(
    rig: Rig, fields: Fields
) -> None:
    """A field of another user's venue is not found for anybody else, in the words an unknown
    field is not found in; an Administrator reads it, and a difference between two grids is
    refused as the analysis refuses it."""
    for request in (
        {"current_field_id": fields.private, "baseline_field_id": fields.current},
        {"current_field_id": fields.current, "baseline_field_id": fields.private},
    ):
        refused = _refused(
            rig,
            rig.owner,
            "run_analysis",
            NOT_FOUND,
            404,
            {"action": "coverage_delta", "request": request},
        )
        assert refused["message"] == (
            f"coverage field field_id='{fields.private}' is not registered"
        )
    # Its own user and an Administrator read the field: the venue, not the field, is what guards.
    own = _ok(
        rig,
        rig.other,
        "run_analysis",
        {
            "action": "coverage_delta",
            "request": {"current_field_id": fields.private, "baseline_field_id": fields.private},
        },
    )
    assert {value for row in own["delta_db"] for value in row} == {0.0}
    _ok(
        rig,
        rig.admin,
        "run_analysis",
        {
            "action": "coverage_delta",
            "request": {"current_field_id": fields.private, "baseline_field_id": fields.private},
        },
    )
    # The analysis's own refusal of two grids is passed on as it is, with nothing added.
    mixed = _refused(
        rig,
        rig.admin,
        "run_analysis",
        NOT_VALID,
        400,
        {
            "action": "coverage_delta",
            "request": {"current_field_id": fields.private, "baseline_field_id": fields.current},
        },
    )
    assert mixed["message"] == "a coverage delta is taken between two fields of one grid"
    assert mixed["details"] == {"reason": "grid_mismatch"}


def test_run_analysis_explains_why_a_metric_moved_and_reads_no_run_of_another_users(
    rig: Rig, finished: JobResponse, long_run: JobResponse, others_run: JobResponse
) -> None:
    """A correlation names the factors of a change in a run of the caller's, against a baseline
    of theirs where one is named; a run of anybody else's is not found."""
    run_id = finished.target_ref_id
    explained = _ok(rig, rig.owner, "run_analysis", {"action": "correlation", "run_id": run_id})
    assert (explained["run_id"], explained["metric"]) == (run_id, "delivery_ratio")
    assert explained["baseline_run_id"] is None
    assert isinstance(explained["factors"], list) and explained["summary"]
    against = _ok(
        rig,
        rig.owner,
        "run_analysis",
        {"action": "correlation", "run_id": run_id, "baseline_run_id": long_run.target_ref_id},
    )
    assert against["baseline_run_id"] == long_run.target_ref_id
    window = _ok(
        rig,
        rig.owner,
        "run_analysis",
        {"action": "correlation", "run_id": run_id, "window_idx": 1, "node_id": "a"},
    )
    assert (window["window_idx"], window["node_id"]) == (1, "a")
    _refused(
        rig, rig.other, "run_analysis", NOT_FOUND, 404, {"action": "correlation", "run_id": run_id}
    )
    _refused(
        rig,
        rig.owner,
        "run_analysis",
        NOT_FOUND,
        404,
        {"action": "correlation", "run_id": run_id, "baseline_run_id": others_run.target_ref_id},
    )
    # The analysis's own refusal of a node that is not of the run is passed on as it is.
    foreign_node = _refused(
        rig,
        rig.owner,
        "run_analysis",
        NOT_VALID,
        400,
        {"action": "correlation", "run_id": run_id, "node_id": "nobody"},
    )
    assert foreign_node["details"] == {"reason": "not_of_this_run"}
    _bad(rig, rig.owner, "run_analysis", {"action": "correlation"}, "run_id")


def test_run_analysis_recommends_stations_and_refuses_a_live_site_station(
    rig: Rig, lab_session: str, others_session: str
) -> None:
    """The stations to leave on are recommended for a session of the caller's; a station the
    venue's Live Site locks is refused with 403 SITE_BOUNDARY_LOCKED; a session of anybody
    else's is not found; a request that is not one is refused with a 400."""
    recommended = _ok(
        rig,
        rig.owner,
        "run_analysis",
        {"action": "recommend_stations", "request": {"session_id": lab_session}},
    )
    assert recommended["is_estimate"] is True
    assert recommended["recommended"] is not None
    assert recommended["candidates"]
    assert recommended["combinations_evaluated"] >= 1
    locked = _refused(
        rig,
        rig.owner,
        "run_analysis",
        LIVE_SITE,
        403,
        {
            "action": "recommend_stations",
            "request": {"session_id": lab_session, "candidate_station_ids": ["rru-live-1"]},
        },
    )
    assert locked["details"]["violations"] == ["rru-live-1"]
    _refused(
        rig,
        rig.owner,
        "run_analysis",
        NOT_FOUND,
        404,
        {"action": "recommend_stations", "request": {"session_id": others_session}},
    )
    for request in (
        None,
        "lab",
        {"session_id": ""},
        {"session_id": lab_session, "max_combinations": True},
        {"session_id": lab_session, "target_coverage_ratio": 2.0},
        {"session_id": lab_session, "min_rsrp_dbm": "low"},
        {"session_id": lab_session, "unknown": 1},
    ):
        payload = _bad(
            rig,
            rig.owner,
            "run_analysis",
            {"action": "recommend_stations", "request": request},
            "request",
        )
        assert "lab-studio" not in payload["message"]  # what was sent is not echoed back
    for arguments, named in (
        ({"action": "recommend_stations"}, "request"),
        ({"action": "recommend_stations", "request": {"session_id": 5}}, "request"),
    ):
        _bad(rig, rig.owner, "run_analysis", arguments, named)


MC_FM = "plugins_examples.mc_fm_benchmark"
VIRT_RT = "plugins_examples.virt_rt_benchmark"


def _untimed(value: Any) -> Any:
    """A benchmark's result without the time it took: the one number of it that is read from the
    clock, and the only one that differs between two runs of the same input."""
    if isinstance(value, dict):
        return {key: _untimed(item) for key, item in value.items() if key != "elapsed_ms"}
    if isinstance(value, list):
        return [_untimed(item) for item in value]
    return value


def test_algorithm_lab_lists_runs_and_compares_the_benchmarked_algorithms(rig: Rig) -> None:
    """The algorithms are listed with the schema of their parameters, one is run on an input, and
    several are compared on one input with one set of parameters."""
    listed = _ok(rig, rig.owner, "algorithm_lab", {"action": "list"})["algorithms"]
    assert [item["algorithm_id"] for item in listed] == [
        MC_FM,
        "plugins_examples.ra_ctc_benchmark",
        VIRT_RT,
    ]
    assert listed == [
        summary.model_dump(mode="json") for summary in rig.service.twin_analyses.algorithms_list()
    ]
    assert all(item["param_schema"]["type"] == "object" for item in listed)

    run = _ok(rig, rig.owner, "algorithm_lab", {"action": "run", "algorithm_id": MC_FM})["result"]
    assert run["algorithm_id"] == MC_FM
    assert (run["metrics"]["mae_db"]["origin"], run["metrics"]["mae_db"]["unit"]) == (
        "modelled",
        "dB",
    )
    assert run["pipeline"] and run["input"]["seed"] == 42
    # The same input with the same seed gives the same result, on every call, except for the
    # time each took.
    again = _ok(rig, rig.owner, "algorithm_lab", {"action": "run", "algorithm_id": MC_FM})["result"]
    assert run != again  # the clock is read, and it is the only thing that moved
    assert _untimed(run) == _untimed(again)
    smaller = _ok(
        rig,
        rig.owner,
        "algorithm_lab",
        {"action": "run", "algorithm_id": MC_FM, "params": {"samples": 40}, "inputs": {"seed": 7}},
    )["result"]
    assert smaller["params"] == {"samples": 40}
    assert smaller["metrics"]["mae_db"]["value"] != run["metrics"]["mae_db"]["value"]

    compared = _ok(
        rig, rig.owner, "algorithm_lab", {"action": "compare", "algorithm_ids": [VIRT_RT, MC_FM]}
    )["results"]
    assert [result["algorithm_id"] for result in compared] == [VIRT_RT, MC_FM]
    assert _untimed(compared[1]) == _untimed(run)


def test_algorithm_lab_refuses_what_is_not_sound_and_reads_no_run_of_another_users(
    rig: Rig, finished: JobResponse, others_run: JobResponse
) -> None:
    """A parameter an algorithm does not take is refused with a 400 by the platform's own check
    and passed on as it is; an algorithm that is not registered is not found; and the data of
    another user's run is not found either, while the caller's own run is read."""
    _refused(
        rig, rig.owner, "algorithm_lab", NOT_FOUND, 404, {"action": "run", "algorithm_id": "x"}
    )
    for params in ({"samples": 10**9}, {"unknown": 1}, {"grid": True}):
        refused = _refused(
            rig,
            rig.owner,
            "algorithm_lab",
            NOT_VALID,
            400,
            {"action": "run", "algorithm_id": MC_FM, "params": params},
        )
        assert refused["message"].startswith("the parameters of algorithm")
        assert refused["details"]["algorithm_id"] == MC_FM

    own = _ok(
        rig,
        rig.owner,
        "algorithm_lab",
        {"action": "run", "algorithm_id": MC_FM, "inputs": {"run_id": finished.target_ref_id}},
    )["result"]
    assert own["input"]["run_id"] == finished.target_ref_id
    _refused(
        rig,
        rig.owner,
        "algorithm_lab",
        NOT_FOUND,
        404,
        {"action": "run", "algorithm_id": MC_FM, "inputs": {"run_id": others_run.target_ref_id}},
    )
    _refused(
        rig,
        rig.other,
        "algorithm_lab",
        NOT_FOUND,
        404,
        {
            "action": "compare",
            "algorithm_ids": [MC_FM],
            "inputs": {"run_id": finished.target_ref_id},
        },
    )
    _ok(
        rig,
        rig.admin,
        "algorithm_lab",
        {"action": "run", "algorithm_id": MC_FM, "inputs": {"run_id": others_run.target_ref_id}},
    )
    for arguments, named in (
        ({"action": "run"}, "algorithm_id"),
        ({"action": "run", "algorithm_id": ""}, "algorithm_id"),
        ({"action": "run", "algorithm_id": MC_FM, "inputs": "a run"}, "inputs"),
        ({"action": "run", "algorithm_id": MC_FM, "inputs": {"nope": 1}}, "inputs"),
        ({"action": "run", "algorithm_id": MC_FM, "inputs": {"seed": -1}}, "inputs"),
        ({"action": "run", "algorithm_id": MC_FM, "inputs": {"run_id": 5}}, "inputs"),
        ({"action": "run", "algorithm_id": MC_FM, "params": "samples"}, "params"),
        ({"action": "run", "algorithm_id": MC_FM, "params": []}, "params"),
        ({"action": "compare"}, "algorithm_ids"),
        ({"action": "compare", "algorithm_ids": []}, "algorithm_ids"),
        ({"action": "compare", "algorithm_ids": "one"}, "algorithm_ids"),
        ({"action": "compare", "algorithm_ids": [""]}, "algorithm_ids"),
        ({"action": "compare", "algorithm_ids": ["x", 5]}, "algorithm_ids"),
        ({"action": "compare", "algorithm_ids": [MC_FM] * 201}, "algorithm_ids"),
    ):
        _bad(rig, rig.owner, "algorithm_lab", arguments, named)
    _refused(
        rig,
        rig.owner,
        "algorithm_lab",
        NOT_FOUND,
        404,
        {"action": "compare", "algorithm_ids": [MC_FM, "plugins_examples.nope"]},
    )


# ---------------------------------------------------------------------------
# gpu_compute_kernel: the seven compute kernels, as the kernels themselves give them
# ---------------------------------------------------------------------------

#: What each kernel and operation is called with, small enough to read and covering every
#: branch of its answer: a hit and a miss, a shared band and an unshared one.
LINK: dict[str, Any] = {
    "distance_m": [100.0, 200.0, 50.0],
    "freq_hz": 2.4e9,
    "tx_power_dbm": [20.0, 23.0, 20.0],
    "tx_gain_db": 2.0,
    "rx_gain_db": [0.0, 3.0, 0.0],
    "extra_loss_db": [0.0, 1.5, 0.0],
    "interference_dbm": [-80.0, -70.0, -90.0],
    "exponent": 2.5,
}
GRID = [[0.0, 0.0], [10.0, 0.0], [5.0, 5.0]]
STATIONS = [[0.0, 0.0, 10.0], [30.0, 0.0, 10.0]]
TX: dict[str, Any] = {
    "tx_pos_m": [[0.0, 0.0, 0.0], [1000.0, 0.0, 0.0]],
    "tx_vel_mps": [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0]],
    "rx_pos_m": [[500.0, 500.0, 0.0]],
    "rx_vel_mps": [[-5.0, 0.0, 0.0]],
    "carrier_freq_hz": 2e9,
}
SOURCES = [[0.0, 0.0, 0.0], [100.0, 0.0, 0.0]]
RECEIVERS = [[10.0, 0.0, 0.0], [0.0, 200.0, 0.0], [100.0, 200.0, 0.0]]
BANDS: dict[str, Any] = {
    "src_centers_hz": [2.4e9, 5.8e9],
    "src_bandwidths_hz": [20e6, 100e6],
    "dst_centers_hz": [2.4e9, 2.42e9, 900e6],
    "dst_bandwidths_hz": [20e6, 20e6, 10e6],
}
#: Two sources by three receivers, per pair: coupling, receive gain, shared band, candidates.
PAIRED: dict[str, Any] = {
    "tx_psd_dbm_hz": [-40.0, -45.0],
    "coupling_db": [[-100.0, -110.0, -90.0], [-105.0, -95.0, -120.0]],
    "rx_gain_db": [[0.0, 3.0, 0.0], [0.0, 0.0, 6.0]],
    "overlap_hz": [[20e6, 0.0, 10e6], [0.0, 20e6, 0.0]],
}
ORBITS: dict[str, Any] = {
    "altitude_m": [550_000.0, 1_200_000.0],
    "inclination_deg": [53.0, 87.9],
    "raan_deg": [0.0, 120.0],
    "phase_deg": [0.0, 45.0],
}
GROUND = [[6_371_000.0, 0.0, 0.0], [0.0, 6_371_000.0, 0.0], [-6_371_000.0, 0.0, 0.0]]
SATELLITES = [
    [6_928_000.0, 0.0, 0.0],
    [0.0, 6_928_000.0, 0.0],
    [-6_928_000.0, 0.0, 0.0],
]
#: The compute backend every oracle computes with: NumPy on every host.
NUMPY = resolve_backend(prefer_cuda=False)


def _fields_of(result: Any) -> dict[str, Any]:
    """Each array of a kernel's result, by the name its contract gives it."""
    return {field.name: getattr(result, field.name) for field in dataclasses.fields(result)}


def _square(rows: int, row: list[float]) -> list[list[float]]:
    """``rows`` rows, each a list of its own: what a JSON document carries. One row written
    ``* rows`` would be one list given many times, which no JSON document carries and the tool
    refuses."""
    return [list(row) for _ in range(rows)]


def _nulled(value: Any) -> Any:
    """An array as the tool writes it: lists, and ``None`` where it holds no finite number."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, list):
        return [_nulled(item) for item in value]
    return value


def _plain(array: Any) -> Any:
    return _nulled(np.asarray(array).tolist())


def _expected(computed: dict[str, Any]) -> dict[str, Any]:
    """What the tool must answer for what a kernel computed on NumPy: the name of the compute
    backend, and each array of the result as lists."""
    return {"compute_backend": "numpy", **{name: _plain(value) for name, value in computed.items()}}


def _case(arguments: dict[str, Any], compute: Callable[[], dict[str, Any]]) -> pytest.ParameterSet:
    named = arguments["kernel"] + ("-" + arguments["operation"] if "operation" in arguments else "")
    return pytest.param(arguments, compute, id=named)


#: Every kernel, and every operation of the two that compute several things: what the tool is
#: called with, and the kernel itself called directly with the same arguments.
CASES: list[pytest.ParameterSet] = [
    _case(
        {"kernel": "link_budget", **LINK},
        lambda: _fields_of(compute_link_budget_batch(**LINK, compute_backend="numpy")),
    ),
    _case(
        {
            "kernel": "monte_carlo",
            "mean_sinr_db": 10.0,
            "shadowing_std_db": 4.0,
            "num_trials": 64,
            "outage_threshold_db": 3.0,
            "seed": 7,
        },
        lambda: _fields_of(
            run_monte_carlo_sweep(
                10.0,
                4.0,
                num_trials=64,
                outage_threshold_db=3.0,
                seed=7,
                compute_backend="numpy",
            )
        ),
    ),
    _case(
        {
            "kernel": "coverage",
            "grid_xy_m": GRID,
            "station_pos_m": STATIONS,
            "station_tx_power_dbm": [30.0, 33.0],
            "station_freq_hz": 2.4e9,
            "station_tx_gain_db": [0.0, 3.0],
        },
        lambda: _fields_of(
            compute_coverage_batch(
                GRID,
                STATIONS,
                [30.0, 33.0],
                2.4e9,
                station_tx_gain_db=[0.0, 3.0],
                compute_backend="numpy",
            )
        ),
    ),
    _case(
        {"kernel": "doppler", **TX},
        lambda: _fields_of(compute_doppler_matrix(**TX, compute_backend="numpy")),
    ),
    _case(
        {
            "kernel": "coupling",
            "operation": "pairwise_geometry",
            "source_positions_m": SOURCES,
            "receiver_positions_m": RECEIVERS,
        },
        lambda: _fields_of(pairwise_geometry(SOURCES, RECEIVERS, backend=NUMPY)),
    ),
    _case(
        {"kernel": "coupling", "operation": "band_overlap", **BANDS},
        lambda: _fields_of(compute_band_overlap(**BANDS, backend=NUMPY)),
    ),
    _case(
        {"kernel": "coupling", "operation": "in_band_power", **PAIRED},
        lambda: {"power_dbm": compute_in_band_power_dbm(**PAIRED, backend=NUMPY)},
    ),
    _case(
        {
            "kernel": "coupling",
            "operation": "prune_mask",
            **PAIRED,
            "candidate": [[1.0, 0.0, 1.0], [1.0, 1.0, 1.0]],
            "noise_dbm": [-95.0, -96.0, -97.0],
            "distance_m": [[10.0, 200.0, 141.0], [100.0, 206.0, 107.0]],
            "min_i_over_n_db": -6.0,
            "min_rx_interference_dbm": -105.0,
            "max_distance_m": 150.0,
        },
        lambda: {
            "keep": coupling_prune_mask(
                [[1.0, 0.0, 1.0], [1.0, 1.0, 1.0]],
                PAIRED["overlap_hz"],
                PAIRED["tx_psd_dbm_hz"],
                [-95.0, -96.0, -97.0],
                PAIRED["coupling_db"],
                PAIRED["rx_gain_db"],
                [[10.0, 200.0, 141.0], [100.0, 206.0, 107.0]],
                min_i_over_n_db=-6.0,
                min_rx_interference_dbm=-105.0,
                max_distance_m=150.0,
                backend=NUMPY,
            )
        },
    ),
    _case(
        {
            "kernel": "ray_aabb",
            "ray_starts_m": [[0.0, 0.0, 0.0], [20.0, 0.0, 0.0]],
            "ray_ends_m": [[10.0, 0.0, 0.0], [30.0, 0.0, 0.0]],
            "aabbs": {
                "min_m": [[2.0, -1.0, -1.0], [25.0, -1.0, -1.0]],
                "max_m": [[5.0, 1.0, 1.0], [28.0, 1.0, 1.0]],
            },
        },
        lambda: _fields_of(
            intersect_rays_aabbs(
                [[0.0, 0.0, 0.0], [20.0, 0.0, 0.0]],
                [[10.0, 0.0, 0.0], [30.0, 0.0, 0.0]],
                AabbArrays(
                    min_m=np.array([[2.0, -1.0, -1.0], [25.0, -1.0, -1.0]]),
                    max_m=np.array([[5.0, 1.0, 1.0], [28.0, 1.0, 1.0]]),
                ),
                backend=NUMPY,
            )
        ),
    ),
    _case(
        {
            "kernel": "orbit_visibility",
            "operation": "walker_positions",
            "orbits": ORBITS,
            "sim_time_s": 600.0,
        },
        lambda: dict(
            zip(
                ("positions_m", "velocities_mps"),
                compute_walker_positions(
                    OrbitArrays(**{name: np.array(values) for name, values in ORBITS.items()}),
                    600.0,
                    backend=NUMPY,
                ),
                strict=True,
            )
        ),
    ),
    _case(
        {
            "kernel": "orbit_visibility",
            "operation": "visibility_matrix",
            "ground_positions_m": GROUND,
            "satellite_positions_m": SATELLITES,
            "min_elevation_deg": 10.0,
        },
        lambda: _fields_of(
            compute_visibility_matrix(
                np.array(GROUND),
                np.array(SATELLITES),
                min_elevation_deg=10.0,
                backend=NUMPY,
            )
        ),
    ),
    _case(
        {
            "kernel": "orbit_visibility",
            "operation": "inter_satellite_los",
            "positions_m": SATELLITES,
        },
        lambda: {"clear_los": compute_inter_satellite_los(np.array(SATELLITES), backend=NUMPY)},
    ),
]

#: One argument of every kernel and operation that a call cannot do without.
REQUIRED_OF = {
    "link_budget": "distance_m",
    "monte_carlo": "mean_sinr_db",
    "coverage": "grid_xy_m",
    "doppler": "carrier_freq_hz",
    "coupling-pairwise_geometry": "source_positions_m",
    "coupling-band_overlap": "src_centers_hz",
    "coupling-in_band_power": "coupling_db",
    "coupling-prune_mask": "noise_dbm",
    "ray_aabb": "ray_ends_m",
    "orbit_visibility-walker_positions": "sim_time_s",
    "orbit_visibility-visibility_matrix": "satellite_positions_m",
    "orbit_visibility-inter_satellite_los": "positions_m",
}


#: Every kernel function the tool calls, by the name it is known by inside the tool.
KERNEL_FUNCTIONS = (
    "compute_link_budget_batch",
    "run_monte_carlo_sweep",
    "compute_coverage_batch",
    "compute_doppler_matrix",
    "pairwise_geometry",
    "compute_band_overlap",
    "compute_in_band_power_dbm",
    "coupling_prune_mask",
    "intersect_rays_aabbs",
    "compute_walker_positions",
    "compute_visibility_matrix",
    "compute_inter_satellite_los",
)


#: The kernels that take the compute backend already resolved: the tool resolves it for them,
#: and refuses before it reaches them where the one that is named is not there.
RESOLVED_BY_THE_TOOL = (
    "pairwise_geometry",
    "compute_band_overlap",
    "compute_in_band_power_dbm",
    "coupling_prune_mask",
    "intersect_rays_aabbs",
    "compute_walker_positions",
    "compute_visibility_matrix",
    "compute_inter_satellite_los",
)


def _spy_kernels(monkeypatch: pytest.MonkeyPatch, names: tuple[str, ...]) -> None:
    """Make each kernel function ``names`` names fail the test if the tool calls it."""

    def computed(*_: Any, **__: Any) -> Any:
        raise AssertionError("a kernel was asked to compute")

    for name in names:
        monkeypatch.setattr(tools_exec_gpu, name, computed)


@pytest.fixture
def no_kernel(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Make every kernel the tool calls fail the test: a call that is to be refused before it
    computes is caught here if it reaches a kernel after all."""
    _spy_kernels(monkeypatch, KERNEL_FUNCTIONS)
    yield


@pytest.mark.parametrize("arguments, compute", CASES)
def test_gpu_compute_kernel_answers_on_numpy_what_the_kernel_itself_gives(
    rig: Rig, arguments: dict[str, Any], compute: Callable[[], dict[str, Any]]
) -> None:
    """Each kernel, and each operation of the two that compute several things, answers with the
    arrays the kernel itself gives for the same arguments on NumPy, to the bit: as lists, with
    ``null`` where the kernel writes no finite number. The answer names what computed."""
    expected = _expected(compute())

    answer = _ok(rig, rig.owner, "gpu_compute_kernel", arguments)
    assert answer == expected
    assert answer == _ok(
        rig, rig.owner, "gpu_compute_kernel", {**arguments, "compute_backend": "numpy"}
    )
    assert answer["compute_backend"] == "numpy"
    assert set(answer) == set(expected)
    assert any(isinstance(value, list) for value in answer.values())


def test_a_kernel_writes_null_where_it_holds_no_finite_number(rig: Rig) -> None:
    """A segment that misses a box, and a pair that shares no band, are written ``null`` in the
    answer, where the kernel holds NaN and a negative infinity: JSON has no other way."""
    rays = _ok(
        rig,
        rig.owner,
        "gpu_compute_kernel",
        {
            "kernel": "ray_aabb",
            "ray_starts_m": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]],
            "ray_ends_m": [[10.0, 0.0, 0.0], [10.0, 0.0, 0.0]],
            "aabbs": {
                "min_m": [[2.0, -1.0, -1.0], [20.0, -1.0, -1.0]],
                "max_m": [[5.0, 1.0, 1.0], [25.0, 1.0, 1.0]],
            },
        },
    )
    assert rays["hit"] == [[True, False], [True, False]]
    assert rays["t_enter"] == [[0.2, None], [0.2, None]]
    assert rays["t_exit"] == [[0.5, None], [0.5, None]]
    unshared = _ok(
        rig,
        rig.owner,
        "gpu_compute_kernel",
        {"kernel": "coupling", "operation": "in_band_power", **PAIRED},
    )
    assert unshared["power_dbm"][0][1] is None
    # The transmit power per hertz, the coupling, the receive gain and the shared band's width.
    expected = -40.0 - 100.0 + 0.0 + 10.0 * math.log10(20e6)
    assert unshared["power_dbm"][0][0] == pytest.approx(expected)


@pytest.mark.parametrize("arguments, compute", CASES)
def test_a_named_cuda_is_refused_where_the_host_has_none_and_nothing_computes_in_its_place(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
    arguments: dict[str, Any],
    compute: Callable[[], dict[str, Any]],
) -> None:
    """On a host that reports no CUDA, a call that names ``cuda`` is refused (503) for every
    kernel, and NumPy never answers in CUDA's place. The three kernels that take the compute
    backend resolved are refused before one is reached; the four that resolve it themselves
    refuse inside, before anything is computed."""
    monkeypatch.setattr("wsim.compute.backend.detect_compute_device", _no_pytorch)
    _spy_kernels(monkeypatch, RESOLVED_BY_THE_TOOL)
    refused = _refused(
        rig,
        rig.owner,
        "gpu_compute_kernel",
        UNAVAILABLE,
        503,
        {**arguments, "compute_backend": "cuda"},
    )
    assert refused["details"]["required_backend"] == "cuda"
    assert refused["details"]["resolved_backend"] == "numpy"
    # The same arguments compute with NumPy where NumPy is what was asked for.
    monkeypatch.undo()  # the probe and the kernels are both given back
    assert _ok(
        rig, rig.owner, "gpu_compute_kernel", {**arguments, "compute_backend": "numpy"}
    ) == _expected(compute())


@pytest.mark.parametrize("arguments, compute", CASES)
def test_a_named_torch_cpu_is_computed_with_pytorch_or_refused_and_never_answered_by_numpy(
    rig: Rig, arguments: dict[str, Any], compute: Callable[[], dict[str, Any]]
) -> None:
    """A call that names ``torch_cpu`` is either computed with PyTorch on the CPU or refused (503)
    where the host cannot import it, as the host decides: it is never answered by NumPy."""
    answer = _call(
        rig, rig.owner, "gpu_compute_kernel", {**arguments, "compute_backend": "torch_cpu"}
    )
    if answer.is_error:
        assert answer.payload["error_code"] == UNAVAILABLE
        assert answer.payload["http_status"] == 503
        assert answer.payload["details"]["backend_kind"] == "torch_cpu"
    else:
        # Only the name is checked on a host that has PyTorch: its sums may differ from NumPy's
        # in the last digits, as the kernels' own docstrings say they may.
        assert answer.payload["compute_backend"] == "torch_cpu"


@pytest.mark.parametrize("arguments, compute", CASES)
def test_a_compute_backend_left_out_is_the_hosts_and_a_named_numpy_is_numpy(
    rig: Rig, arguments: dict[str, Any], compute: Callable[[], dict[str, Any]]
) -> None:
    """Left out, the compute backend is the host's own, and the answer says which computed. Named
    ``numpy``, it is NumPy on every host."""
    hosts = _ok(rig, rig.owner, "gpu_compute_kernel", arguments)
    assert hosts["compute_backend"] == resolve_backend().backend_kind
    assert hosts["compute_backend"] in ("numpy", "cuda")
    assert (
        _ok(rig, rig.owner, "gpu_compute_kernel", {**arguments, "compute_backend": None}) == hosts
    )
    named = _ok(rig, rig.owner, "gpu_compute_kernel", {**arguments, "compute_backend": "numpy"})
    assert named == _expected(compute())


@pytest.mark.parametrize("arguments, compute", CASES)
def test_an_argument_at_fault_is_refused_before_a_compute_backend_that_is_not_there(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
    no_kernel: None,
    arguments: dict[str, Any],
    compute: Callable[[], dict[str, Any]],
) -> None:
    """A call that names a compute backend the host has not and is also missing an argument is
    refused for the argument (400), not for the compute backend (503): nothing of it is looked at
    until all of it has been read."""
    monkeypatch.setattr("wsim.compute.backend.detect_compute_device", _no_pytorch)
    named = arguments["kernel"] + ("-" + arguments["operation"] if "operation" in arguments else "")
    missing = REQUIRED_OF[named]
    incomplete = {key: value for key, value in arguments.items() if key != missing}
    refused = _bad(
        rig,
        rig.owner,
        "gpu_compute_kernel",
        {**incomplete, "compute_backend": "cuda"},
        missing,
    )
    assert refused["details"]["reason"] == "missing_argument"


@pytest.mark.parametrize("named", ["mps", "metal", "cuda:0", "torch", "CPU", "numpy "])
def test_a_compute_backend_the_platform_does_not_compute_with_is_refused(
    rig: Rig, no_kernel: None, named: str
) -> None:
    """Apple's MPS, and any other name that is no compute backend of the platform, is refused
    with a 400 before anything is computed."""
    payload = _bad(
        rig,
        rig.owner,
        "gpu_compute_kernel",
        {
            "kernel": "link_budget",
            "distance_m": 1.0,
            "freq_hz": 1e9,
            "tx_power_dbm": 0.0,
            "compute_backend": named,
        },
        "compute_backend",
    )
    assert payload["details"]["allowed"] == ["numpy", "torch_cpu", "cuda"]


def _orbits(count: int) -> dict[str, list[float]]:
    """The orbits of ``count`` satellites on one shell, spread over their planes."""
    return {
        "altitude_m": [550_000.0] * count,
        "inclination_deg": [53.0] * count,
        "raan_deg": [120.0 * index % 360 for index in range(count)],
        "phase_deg": [float(index % 7) for index in range(count)],
    }


#: One call past the bound of every kernel, and the argument the refusal names.
OVERSIZED: list[pytest.ParameterSet] = [
    pytest.param(
        {"kernel": "link_budget", "distance_m": [100.0] * 334, "freq_hz": 1e9, "tx_power_dbm": 0.0},
        "distance_m",
        "too_large",
        id="link_budget-334-links",
    ),
    pytest.param(
        {
            "kernel": "monte_carlo",
            "mean_sinr_db": 1.0,
            "shadowing_std_db": 1.0,
            "num_trials": MAX_ANSWER_VALUES + 1,
        },
        "num_trials",
        "out_of_range",
        id="monte_carlo-2001-trials",
    ),
    pytest.param(
        {
            "kernel": "coverage",
            "grid_xy_m": _square(401, [0.0, 0.0]),
            "station_pos_m": [[0.0, 0.0, 10.0]],
            "station_tx_power_dbm": 30.0,
            "station_freq_hz": 2.4e9,
        },
        "grid_xy_m",
        "too_large",
        id="coverage-401-points",
    ),
    pytest.param(
        {
            "kernel": "coverage",
            "grid_xy_m": [[0.0, 0.0]],
            "station_pos_m": _square(201, [0.0, 0.0, 10.0]),
            "station_tx_power_dbm": 30.0,
            "station_freq_hz": 2.4e9,
        },
        "station_pos_m",
        "too_large",
        id="coverage-201-stations",
    ),
    pytest.param(
        {
            "kernel": "doppler",
            "tx_pos_m": _square(23, [0.0, 0.0, 0.0]),
            "tx_vel_mps": _square(23, [0.0, 0.0, 0.0]),
            "rx_pos_m": _square(23, [1.0, 0.0, 0.0]),
            "rx_vel_mps": _square(23, [0.0, 0.0, 0.0]),
            "carrier_freq_hz": 2e9,
        },
        "tx_pos_m",
        "too_large",
        id="doppler-529-pairs",
    ),
    pytest.param(
        {
            "kernel": "coupling",
            "operation": "pairwise_geometry",
            "source_positions_m": _square(23, [0.0, 0.0, 0.0]),
            "receiver_positions_m": _square(23, [1.0, 0.0, 0.0]),
        },
        "source_positions_m",
        "too_large",
        id="pairwise_geometry-529-pairs",
    ),
    pytest.param(
        {
            "kernel": "coupling",
            "operation": "band_overlap",
            "src_centers_hz": [2.4e9] * 23,
            "src_bandwidths_hz": [20e6] * 23,
            "dst_centers_hz": [2.4e9] * 23,
            "dst_bandwidths_hz": [20e6] * 23,
        },
        "src_centers_hz",
        "too_large",
        id="band_overlap-529-pairs",
    ),
    pytest.param(
        {
            "kernel": "coupling",
            "operation": "in_band_power",
            "tx_psd_dbm_hz": [-40.0] * 45,
            "coupling_db": _square(45, [-100.0] * 45),
            "rx_gain_db": _square(45, [0.0] * 45),
            "overlap_hz": _square(45, [20e6] * 45),
        },
        "coupling_db",
        "too_large",
        id="in_band_power-2025-pairs",
    ),
    pytest.param(
        {
            "kernel": "coupling",
            "operation": "prune_mask",
            "tx_psd_dbm_hz": [-40.0] * 45,
            "noise_dbm": [-95.0] * 45,
            "candidate": _square(45, [1.0] * 45),
            "overlap_hz": _square(45, [20e6] * 45),
            "coupling_db": _square(45, [-100.0] * 45),
            "rx_gain_db": _square(45, [0.0] * 45),
            "distance_m": _square(45, [10.0] * 45),
            "min_i_over_n_db": 0.0,
        },
        "coupling_db",
        "too_large",
        id="prune_mask-2025-pairs",
    ),
    pytest.param(
        {
            "kernel": "ray_aabb",
            "ray_starts_m": _square(26, [0.0, 0.0, 0.0]),
            "ray_ends_m": _square(26, [10.0, 0.0, 0.0]),
            "aabbs": {
                "min_m": _square(26, [2.0, -1.0, -1.0]),
                "max_m": _square(26, [5.0, 1.0, 1.0]),
            },
        },
        "ray_starts_m",
        "too_large",
        id="ray_aabb-676-pairs",
    ),
    pytest.param(
        {
            "kernel": "orbit_visibility",
            "operation": "walker_positions",
            "orbits": _orbits(334),
            "sim_time_s": 0.0,
        },
        "orbits",
        "too_large",
        id="walker_positions-334-satellites",
    ),
    pytest.param(
        {
            "kernel": "orbit_visibility",
            "operation": "visibility_matrix",
            "ground_positions_m": _square(26, [6_371_000.0, 0.0, 0.0]),
            "satellite_positions_m": _square(26, [6_928_000.0, 0.0, 0.0]),
        },
        "ground_positions_m",
        "too_large",
        id="visibility_matrix-676-pairs",
    ),
    pytest.param(
        {
            "kernel": "orbit_visibility",
            "operation": "inter_satellite_los",
            "positions_m": _square(45, [6_928_000.0, 0.0, 0.0]),
        },
        "positions_m",
        "too_large",
        id="inter_satellite_los-45-satellites",
    ),
]


@pytest.mark.parametrize("arguments, named, reason", OVERSIZED)
def test_a_call_whose_answer_would_be_too_large_is_refused_before_anything_is_computed(
    rig: Rig,
    no_kernel: None,
    arguments: dict[str, Any],
    named: str,
    reason: str,
) -> None:
    """The arrays of an answer hold at most 2000 values over all of them. A call that would make
    more is refused with a 400 that names the argument, says how much the answer would hold, and
    is refused before a kernel is asked to compute."""
    payload = _bad(rig, rig.owner, "gpu_compute_kernel", arguments, named)
    assert payload["details"]["reason"] == reason
    assert payload["details"]["maximum"] >= 1


@pytest.mark.parametrize(
    "arguments, values, what, rows",
    [
        pytest.param(
            {
                "kernel": "link_budget",
                "distance_m": [100.0] * 333,
                "freq_hz": 1e9,
                "tx_power_dbm": 0.0,
            },
            6 * 333,
            "fspl_db",
            333,
            id="link_budget-333-links",
        ),
        pytest.param(
            {
                "kernel": "monte_carlo",
                "mean_sinr_db": 1.0,
                "shadowing_std_db": 1.0,
                "num_trials": 2000,
            },
            2000,
            "sample_sinr_db",
            2000,
            id="monte_carlo-2000-trials",
        ),
        pytest.param(
            {
                "kernel": "coverage",
                "grid_xy_m": [[float(index % 20), float(index // 20)] for index in range(400)],
                "station_pos_m": [[float(index), 0.0, 10.0] for index in range(200)],
                "station_tx_power_dbm": 30.0,
                "station_freq_hz": 2.4e9,
            },
            5 * 400,
            "sinr_db",
            400,
            id="coverage-400-points-200-stations",
        ),
        pytest.param(
            {
                "kernel": "doppler",
                "tx_pos_m": [[float(index), 0.0, 0.0] for index in range(25)],
                "tx_vel_mps": _square(25, [0.0, 0.0, 0.0]),
                "rx_pos_m": [[0.0, float(index), 0.0] for index in range(20)],
                "rx_vel_mps": _square(20, [0.0, 0.0, 0.0]),
                "carrier_freq_hz": 2e9,
            },
            4 * 500,
            "delay_s",
            25,
            id="doppler-500-pairs",
        ),
        pytest.param(
            {
                "kernel": "orbit_visibility",
                "operation": "inter_satellite_los",
                "positions_m": [
                    [float(index % 7), float(index), 6_928_000.0] for index in range(44)
                ],
            },
            44 * 44,
            "clear_los",
            44,
            id="inter_satellite_los-44-satellites",
        ),
    ],
)
def test_an_answer_at_the_bound_is_sent_whole(
    rig: Rig, arguments: dict[str, Any], values: int, what: str, rows: int
) -> None:
    """A call at the bound of the answer is computed and sent whole inside the context budget of
    a caller that names none: every array of it is there, and none is cut."""
    answer = _ok(rig, rig.owner, "gpu_compute_kernel", arguments)
    arrays = {name: value for name, value in answer.items() if isinstance(value, list)}
    assert sum(_count(value) for value in arrays.values()) == values
    assert len(answer[what]) == rows


def _count(value: Any) -> int:
    """How many values a nested list holds."""
    return sum(_count(item) for item in value) if isinstance(value, list) else 1


def test_what_a_kernel_refuses_is_passed_on_as_the_kernel_raises_it(rig: Rig) -> None:
    """A kernel judges the soundness of what it is given: a distance that is not positive, an
    array of another shape, a grid with no station. Its refusal is a 400, passed on unchanged."""
    for arguments in (
        {"kernel": "link_budget", "distance_m": 0.0, "freq_hz": 1e9, "tx_power_dbm": 0.0},
        {"kernel": "link_budget", "distance_m": [1.0, 2.0], "freq_hz": [1e9], "tx_power_dbm": 0.0},
        {
            "kernel": "coverage",
            "grid_xy_m": [[0.0, 0.0, 0.0]],
            "station_pos_m": [[0.0, 0.0, 1.0]],
            "station_tx_power_dbm": 30.0,
            "station_freq_hz": 2.4e9,
        },
        {
            "kernel": "coverage",
            "grid_xy_m": [[0.0, 0.0]],
            "station_pos_m": [],
            "station_tx_power_dbm": 30.0,
            "station_freq_hz": 2.4e9,
        },
        {
            "kernel": "coverage",
            "grid_xy_m": [[0.0, 0.0]],
            "station_pos_m": [[0.0, 0.0, 1.0]],
            "station_tx_power_dbm": [30.0, 31.0],
            "station_freq_hz": 2.4e9,
        },
        {"kernel": "monte_carlo", "mean_sinr_db": 1.0, "shadowing_std_db": -1.0},
        {"kernel": "monte_carlo", "mean_sinr_db": [1.0], "shadowing_std_db": 1.0},
        {
            "kernel": "doppler",
            "tx_pos_m": [[0.0, 0.0]],
            "tx_vel_mps": [[0.0, 0.0, 0.0]],
            "rx_pos_m": [[0.0, 0.0, 0.0]],
            "rx_vel_mps": [[0.0, 0.0, 0.0]],
            "carrier_freq_hz": 2e9,
        },
        {"kernel": "doppler", **{**TX, "carrier_freq_hz": 0.0}},
        {
            "kernel": "coupling",
            "operation": "pairwise_geometry",
            "source_positions_m": [[0.0, 0.0]],
            "receiver_positions_m": [[0.0, 0.0, 0.0]],
        },
        {
            "kernel": "coupling",
            "operation": "band_overlap",
            "src_centers_hz": [2.4e9],
            "src_bandwidths_hz": [-1.0],
            "dst_centers_hz": [2.4e9],
            "dst_bandwidths_hz": [20e6],
        },
        {
            "kernel": "coupling",
            "operation": "prune_mask",
            **PAIRED,
            "candidate": PAIRED["overlap_hz"],
            "noise_dbm": [-95.0] * 3,
            "distance_m": PAIRED["overlap_hz"],
            "min_i_over_n_db": 0.0,
            "max_distance_m": -1.0,
        },
        {
            "kernel": "ray_aabb",
            "ray_starts_m": [[0.0, 0.0, 0.0]],
            "ray_ends_m": [[10.0, 0.0, 0.0]],
            "aabbs": {"min_m": [[5.0, -1.0, -1.0]], "max_m": [[2.0, 1.0, 1.0]]},
        },
        {
            "kernel": "orbit_visibility",
            "operation": "walker_positions",
            "orbits": {**ORBITS, "altitude_m": [-1.0, 1.0]},
            "sim_time_s": 0.0,
        },
        {
            "kernel": "orbit_visibility",
            "operation": "walker_positions",
            "orbits": {**ORBITS, "raan_deg": [0.0]},
            "sim_time_s": 0.0,
        },
        {
            "kernel": "orbit_visibility",
            "operation": "visibility_matrix",
            "ground_positions_m": [[0.0, 0.0]],
            "satellite_positions_m": [[0.0, 0.0, 0.0]],
        },
    ):
        refused = _refused(rig, rig.owner, "gpu_compute_kernel", NOT_VALID, 400, arguments)
        assert refused["message"] and "Traceback" not in refused["message"]


def test_a_batch_of_no_links_is_answered_with_empty_arrays(rig: Rig) -> None:
    """The link budget takes a batch of no links as no error and answers with empty arrays. The
    kernels whose arrays have two dimensions refuse an empty batch, since an empty array has
    one dimension; that refusal is the kernel's own and is passed on."""
    empty = _ok(
        rig,
        rig.owner,
        "gpu_compute_kernel",
        {"kernel": "link_budget", "distance_m": [], "freq_hz": 1e9, "tx_power_dbm": 0.0},
    )
    assert {name: value for name, value in empty.items() if name != "compute_backend"} == {
        name: []
        for name in (
            "fspl_db",
            "path_loss_db",
            "rx_power_dbm",
            "noise_power_dbm",
            "snr_db",
            "sinr_db",
        )
    }
    refused = _refused(
        rig,
        rig.owner,
        "gpu_compute_kernel",
        NOT_VALID,
        400,
        {
            "kernel": "ray_aabb",
            "ray_starts_m": [],
            "ray_ends_m": [],
            "aabbs": {"min_m": [[2.0, -1.0, -1.0]], "max_m": [[5.0, 1.0, 1.0]]},
        },
    )
    assert refused["message"] == "ray_starts_m must have shape (R, 3), not (0,)"


# ---------------------------------------------------------------------------
# manage_scheduler: an Administrator's alone
# ---------------------------------------------------------------------------


def _audit_of(rig: Rig, user: UserRecord) -> list[dict[str, Any]]:
    """The audit records written of ``user``, oldest first."""
    return [
        record.model_dump(mode="json")
        for record in reversed(rig.service.list_audit(user_id=user.user_id, limit=500))
    ]


def test_manage_scheduler_refuses_anybody_but_an_administrator_and_writes_down_what_was_tried(
    rig: Rig,
) -> None:
    """Anyone but an Administrator is refused (403) for a read of the scheduler as for a change
    of it, in the words of the gateway's own administrator routes. Nothing changes. A refused
    read is not written down; each refused attempt to change something is, with who tried."""
    before = rig.service.scheduler_status()
    written = len(_audit_of(rig, rig.owner))
    for arguments in (
        {"action": "status"},
        {"action": "control", "max_job_workers": 5},
        {"action": "control", "paused": True},
        {"action": "diagnostic_step"},
        # The guard stands before the arguments are read, as it does on the gateway's route.
        {"action": "control", "max_job_workers": 10**5000},
    ):
        refused = _refused(rig, rig.owner, "manage_scheduler", FORBIDDEN, 403, arguments)
        assert refused["message"] == "this route is an administrator's alone"
        assert refused["details"] == {"reason": "administrator_required"}
    assert rig.service.scheduler_status() == before
    records = _audit_of(rig, rig.owner)[written:]
    assert sorted(record["action"] for record in records) == [
        "diagnostic_step",
        "scheduler_control",
        "scheduler_control",
        "scheduler_control",
    ]
    assert {record["outcome"] for record in records} == {"failure"}
    assert [record["detail"] for record in records] == [{"reason": "administrator_required"}] * 4


def test_an_administrator_reads_and_controls_the_scheduler(rig: Rig) -> None:
    """An Administrator reads the scheduler, sets how many jobs run at once and pauses it; each
    answer is the scheduler as it stands afterwards, and every change is written down."""
    status = _ok(rig, rig.admin, "manage_scheduler", {"action": "status"})
    assert status == rig.service.scheduler_status().model_dump(mode="json")
    assert set(status) == {
        "max_job_workers",
        "paused",
        "jobs_pending",
        "jobs_running",
        "gpu_worker_slots",
        "gpu_slots_in_use",
        "active_workers",
    }
    before = rig.service.scheduler_status()
    written = len(_audit_of(rig, rig.admin))
    try:
        widened = _ok(
            rig,
            rig.admin,
            "manage_scheduler",
            {"action": "control", "max_job_workers": before.max_job_workers + 1},
        )
        assert (widened["max_job_workers"], widened["paused"]) == (
            before.max_job_workers + 1,
            before.paused,
        )
        held = _ok(rig, rig.admin, "manage_scheduler", {"action": "control", "paused": True})
        assert held["paused"] is True
        both = _ok(
            rig,
            rig.admin,
            "manage_scheduler",
            {
                "action": "control",
                "max_job_workers": before.max_job_workers,
                "paused": before.paused,
            },
        )
        assert (both["max_job_workers"], both["paused"]) == (
            before.max_job_workers,
            before.paused,
        )
    finally:
        rig.service.control_scheduler(
            rig.admin,
            SchedulerControlPatch(max_job_workers=before.max_job_workers, paused=before.paused),
        )
    changes = [
        record for record in _audit_of(rig, rig.admin)[written:] if record["outcome"] == "success"
    ]
    assert all(record["action"] == "scheduler_control" for record in changes)
    assert {tuple(sorted(record["detail"]["changes"])) for record in changes} == {
        ("max_job_workers",),
        ("paused",),
        ("max_job_workers", "paused"),
    }


@pytest.mark.parametrize(
    "arguments, named",
    [
        ({"action": "control", "max_job_workers": 0}, "max_job_workers"),
        ({"action": "control", "max_job_workers": 33}, "max_job_workers"),
        ({"action": "control", "max_job_workers": 2.5}, "max_job_workers"),
        ({"action": "control", "max_job_workers": "2"}, "max_job_workers"),
        ({"action": "control", "paused": 1}, "paused"),
        ({"action": "control", "paused": None}, "max_job_workers"),
        ({"action": "control"}, "max_job_workers"),
        ({"action": "diagnostic_step", "max_job_workers": 0}, "max_job_workers"),
    ],
)
def test_an_administrators_control_that_names_nothing_sound_is_refused_and_changes_nothing(
    rig: Rig, arguments: dict[str, Any], named: str
) -> None:
    """A limit outside 1 to 32, a limit that is a boolean or text, a switch that is not a
    boolean, and a control that names neither are refused with a 400; the scheduler stands."""
    before = rig.service.scheduler_status()
    _bad(rig, rig.admin, "manage_scheduler", arguments, named)
    assert rig.service.scheduler_status() == before


def test_an_administrator_queues_the_diagnostic_job_and_reads_its_passage_through_the_pipeline(
    rig: Rig,
) -> None:
    """The diagnostic job is a real one: it runs, succeeds, and leaves a call record for each
    stage of the pipeline, which manage_run reads for the Administrator who submitted it."""
    job = _ok(rig, rig.admin, "manage_scheduler", {"action": "diagnostic_step"})
    assert job["job_kind"] == "single_run"
    assert job["submitted_by_user_id"] == rig.admin.user_id
    ended = _settled(rig, job["job_id"])
    assert ended.status is JobStatus.SUCCEEDED, ended
    events = _ok(
        rig, rig.admin, "manage_run", {"action": "pipeline_events", "job_id": job["job_id"]}
    )["events"]
    assert [event["stage"] for event in events] == STAGES
    assert {event["status"] for event in events} == {"succeeded"}
    assert _refused(
        rig,
        rig.owner,
        "manage_run",
        NOT_FOUND,
        404,
        {"action": "pipeline_events", "job_id": job["job_id"]},
    )


# ---------------------------------------------------------------------------
# manage_gpu_host: what the compute host is and holds
# ---------------------------------------------------------------------------


def test_manage_gpu_host_reads_what_the_compute_host_is_and_holds(rig: Rig) -> None:
    """Each action answers what the gateway's own service answers, as its API writes it."""
    health = _ok(rig, rig.owner, "manage_gpu_host", {"action": "health"})
    assert health == rig.service.health().model_dump(mode="json")
    assert (health["status"], health["gpu_worker_slots"]) == ("ok", 1)

    busy = _ok(rig, rig.owner, "manage_gpu_host", {"action": "host_status"})
    assert busy == rig.service.host_status().model_dump(mode="json")
    assert set(busy) == {
        "host_arch",
        "gpu_model",
        "jobs_pending",
        "jobs_running",
        "max_job_workers",
        "gpu_worker_slots",
        "gpu_slots_in_use",
    }

    backends = _ok(rig, rig.owner, "manage_gpu_host", {"action": "engine_backends"})["backends"]
    assert backends == [
        backend.model_dump(mode="json") for backend in rig.service.engine_backends()
    ]
    assert [backend["backend"] for backend in backends] == ["python_ref", "ns3_5g_lena"]
    assert (backends[0]["available"], backends[1]["available"]) == (True, False)
    assert backends[1]["reason"] and backends[0]["reason"] == "available"

    capabilities = _ok(rig, rig.owner, "manage_gpu_host", {"action": "capabilities"})
    assert capabilities == rig.service.capabilities().model_dump(mode="json")
    assert len(capabilities["primitives"]) == 28
    assert {"prop.ntn_rain.v1", "prop.terrain_dem.v1", "interf.ew_profile.v1"} <= {
        primitive["primitive_id"] for primitive in capabilities["primitives"]
    }

    constellations = _ok(rig, rig.owner, "manage_gpu_host", {"action": "list_constellations"})[
        "constellations"
    ]
    assert constellations == [summary.model_dump(mode="json") for summary in list_constellations()]
    assert len(constellations) >= 4


def test_manage_gpu_host_lists_the_presets_registered_on_the_host(rig: Rig) -> None:
    """A store that holds no preset lists none; one registered through the gateway is listed as
    the gateway's own listing gives it."""
    assert _ok(rig, rig.owner, "manage_gpu_host", {"action": "list_presets"}) == {"presets": []}
    rig.service.create_preset(load_preset_file(REPO_ROOT / "presets_examples" / "campus_walk.yaml"))
    listed = _ok(rig, rig.other, "manage_gpu_host", {"action": "list_presets"})["presets"]
    assert [(preset["preset_id"], preset["version"]) for preset in listed] == [
        ("wsim.campus-walk", "1.0.0")
    ]
    assert listed[0]["sha256"] == rig.service.list_presets()[0].sha256
    assert set(listed[0]) == {"preset_id", "version", "sha256"}


# ---------------------------------------------------------------------------
# Review round 1: a statistic that overflows, and the name of a dataset
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("spread", [0.0, 1e308])
def test_a_sweep_whose_statistics_overflow_answers_with_null_and_not_an_internal_error(
    rig: Rig, spread: float
) -> None:
    """A mean too large for the statistics taken over the trials leaves them infinite or not a
    number. Each is written ``null``, as a number of an array is, and the answer is strict JSON:
    no sweep is answered with an internal error for what its own statistics came to."""
    for named in ({}, {"compute_backend": "numpy"}):
        # The overflow is inside the kernel, in the statistics it takes over the trials, and
        # NumPy says so; the warning is the platform's and is what this input is for.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            answer = _ok(
                rig,
                rig.owner,
                "gpu_compute_kernel",
                {
                    "kernel": "monte_carlo",
                    "mean_sinr_db": 1e308,
                    "shadowing_std_db": spread,
                    "num_trials": 8,
                    "seed": 42,
                    **named,
                },
            )
        assert answer["mean_sinr_db"] is None
        assert len(answer["sample_sinr_db"]) == 8
        for name in ("p05_sinr_db", "p50_sinr_db", "p95_sinr_db", "outage_probability"):
            assert answer[name] is None or math.isfinite(answer[name]), (name, answer[name])
        assert answer["outage_probability"] is not None
        assert 0.0 <= answer["outage_probability"] <= 1.0


RA_CTC = "plugins_examples.ra_ctc_benchmark"

#: Names that are no name of an archived curve asset: a path, a URL, text, a name with
#: whitespace in it, a part missing, and a digest of the wrong length or case.
NOT_A_DATASET = [
    "/etc/passwd",
    "file:///etc/passwd",
    "http://host/curve",
    "not-a-dataset",
    "etc/passwd",
    "curve\\1",
    "..",
    "a/../b",
    "@1",
    "curve@",
    " curve@1",
    "curve@1 ",
    "curve @1",
    "curve@1 2",
    "",
    "0" * 63,
    "0" * 65,
    "F" * 64,
]


@pytest.mark.parametrize("named", NOT_A_DATASET)
@pytest.mark.parametrize("algorithm_id", [MC_FM, RA_CTC, VIRT_RT])
def test_a_name_that_is_no_dataset_name_is_refused_whatever_the_algorithm(
    rig: Rig, named: str, algorithm_id: str
) -> None:
    """A dataset is named by the digest of an archived curve asset or as ``<asset_id>@<version>``.
    Anything else — a path, a URL, text — is refused with a 400 before any algorithm runs,
    whether the algorithm reads a dataset or not, and whether one is run or several compared."""
    for arguments in (
        {"action": "run", "algorithm_id": algorithm_id, "inputs": {"dataset_uri": named}},
        {
            "action": "compare",
            "algorithm_ids": [algorithm_id],
            "inputs": {"dataset_uri": named},
        },
    ):
        payload = _bad(rig, rig.owner, "algorithm_lab", arguments, "inputs")
        assert payload["details"]["reason"] == "not_a_dataset_name"
        assert payload["details"]["field"] == "dataset_uri"


def test_a_dataset_digest_without_a_dataset_name_is_refused(rig: Rig) -> None:
    """A digest is given for a dataset, so the dataset must be named: one digest alone is
    refused with a 400, and no algorithm is run on it."""
    for arguments in (
        {"action": "run", "algorithm_id": MC_FM, "inputs": {"dataset_sha256": "0" * 64}},
        {
            "action": "compare",
            "algorithm_ids": [MC_FM],
            "inputs": {"dataset_sha256": "0" * 64},
        },
    ):
        payload = _bad(rig, rig.owner, "algorithm_lab", arguments, "inputs")
        assert payload["details"]["reason"] == "missing_argument"
        assert payload["details"]["field"] == "dataset_uri"


@dataclass(frozen=True)
class Curve:
    """An archived curve asset stored through the gateway by another user."""

    asset_id: str
    version: str
    sha256: str

    @property
    def named(self) -> str:
        return f"{self.asset_id}@{self.version}"


@pytest.fixture(scope="module")
def curve(rig: Rig, tmp_path_factory: pytest.TempPathFactory) -> Curve:
    """An archived curve asset, the queue model of an ns-3 run as it exports it, ingested by
    another user through the gateway's own door."""
    rows = json.dumps(
        [
            {
                "window_index": index,
                "queue_depth_mb": round(1.0 + (index % 7) * 0.5, 3),
                "throughput_mbps": round(12.0 - (index % 5) * 0.25, 3),
            }
            for index in range(311)
        ]
    ).encode()
    raw = tmp_path_factory.mktemp("m4-t09-curve") / "ns3-queue.json"
    raw.write_bytes(rows)
    stored = rig.service.ingest_asset(
        rig.other,
        adapter_for(DataAssetKind.ARCHIVE_CURVE),
        raw,
        "m4-t09-ns3-queue",
        "1",
        BindingMap(),
    )
    return Curve(stored.asset_id, stored.version, stored.sha256)


def _on_the_curve(algorithm_id: str, **named: str) -> dict[str, Any]:
    inputs = {
        "dataset_uri": f"{named.get('asset_id', 'm4-t09-ns3-queue')}@{named.get('version', '1')}"
    }
    return {
        "action": "run",
        "algorithm_id": algorithm_id,
        "inputs": {
            **inputs,
            **{key: value for key, value in named.items() if key == "dataset_sha256"},
        },
    }


def test_a_dataset_is_read_by_who_may_read_it_and_is_not_found_for_anybody_else(
    rig: Rig, curve: Curve
) -> None:
    """The algorithm that compares its model with an archived curve reads the asset of the user
    who may read it, by name or by digest. Another user's asset is not found for anybody else,
    and an Administrator reads it."""
    compared = _ok(rig, rig.other, "algorithm_lab", _on_the_curve(RA_CTC))["result"]
    step = compared["pipeline"][2]
    assert (step["step_id"], step["status"]) == ("compare_archive", "succeeded")
    assert compared["provenance"] == "archive_curve"
    plain = _ok(rig, rig.other, "algorithm_lab", {"action": "run", "algorithm_id": RA_CTC})[
        "result"
    ]
    assert (plain["provenance"], plain["pipeline"][2]["status"]) == (
        "demo_script_reference",
        "skipped",
    )

    by_digest = {"action": "run", "algorithm_id": RA_CTC, "inputs": {"dataset_uri": curve.sha256}}
    named_by_digest = _ok(rig, rig.other, "algorithm_lab", by_digest)["result"]
    # The same curves read by digest give the same measurements. Only the name echoed back, the
    # time each step took and the input digest of the step that reads the dataset differ.
    assert named_by_digest["provenance"] == "archive_curve"
    assert named_by_digest["metrics"] == compared["metrics"]
    assert named_by_digest["input"]["dataset_uri"] == curve.sha256
    not_found: list[dict[str, Any]] = [
        _on_the_curve(RA_CTC),
        by_digest,
        {
            "action": "compare",
            "algorithm_ids": [RA_CTC],
            "inputs": {"dataset_uri": curve.named},
        },
    ]
    for arguments in not_found:
        refused = _refused(rig, rig.owner, "algorithm_lab", NOT_FOUND, 404, arguments)
        assert refused["message"] == (
            f"no archived curve asset is named {arguments['inputs']['dataset_uri']!r}"
        )
    assert _untimed(_ok(rig, rig.admin, "algorithm_lab", _on_the_curve(RA_CTC))["result"]) == (
        _untimed(compared)
    )


@pytest.mark.parametrize("algorithm_id", [MC_FM, RA_CTC, VIRT_RT])
def test_another_users_asset_is_not_found_whatever_the_algorithm(
    rig: Rig, curve: Curve, algorithm_id: str
) -> None:
    """An algorithm that reads no dataset does not look at the name of one, and ran on the name of
    another user's asset. The asset is looked for before any algorithm runs, and is not found for
    anybody but its owner and an Administrator, on either action."""
    not_found: list[dict[str, Any]] = [
        {"action": "run", "algorithm_id": algorithm_id, "inputs": {"dataset_uri": curve.named}},
        {"action": "run", "algorithm_id": algorithm_id, "inputs": {"dataset_uri": curve.sha256}},
        {
            "action": "compare",
            "algorithm_ids": [algorithm_id],
            "inputs": {"dataset_uri": curve.named},
        },
    ]
    for arguments in not_found:
        refused = _refused(rig, rig.owner, "algorithm_lab", NOT_FOUND, 404, arguments)
        assert refused["details"] == {
            "dataset_uri": arguments["inputs"]["dataset_uri"],
            "reason": "unknown_dataset",
        }
    assert (
        _ok(
            rig,
            rig.other,
            "algorithm_lab",
            {"action": "run", "algorithm_id": algorithm_id, "inputs": {"dataset_uri": curve.named}},
        )["result"]["algorithm_id"]
        == algorithm_id
    )


@pytest.mark.parametrize("named", ["m4-t09-nothing@1", "0" * 64])
@pytest.mark.parametrize("algorithm_id", [MC_FM, RA_CTC, VIRT_RT])
def test_a_well_shaped_name_of_no_asset_is_not_found_whatever_the_algorithm(
    rig: Rig, algorithm_id: str, named: str
) -> None:
    """A name that is shaped like a dataset's but names no asset the caller may read is not found,
    in the same words for every algorithm."""
    refused = _refused(
        rig,
        rig.owner,
        "algorithm_lab",
        NOT_FOUND,
        404,
        {"action": "run", "algorithm_id": algorithm_id, "inputs": {"dataset_uri": named}},
    )
    assert refused["message"] == f"no archived curve asset is named {named!r}"


def test_a_digest_that_is_not_the_one_of_the_asset_is_refused_with_a_400_and_never_a_500(
    rig: Rig, curve: Curve
) -> None:
    """A dataset named by its asset and version, with a digest that is not the one the asset was
    registered with, is the caller's mistake: it is refused with a 400 on either action, where
    the platform's own refusal of it carries the status of an internal error."""
    wrong = "0" * 64
    for arguments in (
        _on_the_curve(RA_CTC, dataset_sha256=wrong),
        {
            "action": "compare",
            "algorithm_ids": [RA_CTC],
            "inputs": {"dataset_uri": curve.named, "dataset_sha256": wrong},
        },
    ):
        payload = _bad(rig, rig.other, "algorithm_lab", arguments, "inputs")
        assert payload["details"]["reason"] == "digest_mismatch"
        assert payload["details"]["field"] == "dataset_sha256"
    # The digest the asset was registered with is accepted, as giving it is optional.
    _ok(rig, rig.other, "algorithm_lab", _on_the_curve(RA_CTC, dataset_sha256=curve.sha256))


def test_a_venue_of_another_user_is_not_found_as_what_an_algorithm_runs_on(
    rig: Rig, fields: Fields
) -> None:
    """An algorithm runs on the data of a venue the caller may read; a venue of anybody else's
    is not found, on either action."""
    for arguments in (
        {"action": "run", "algorithm_id": MC_FM, "inputs": {"venue_id": "other-lab"}},
        {"action": "compare", "algorithm_ids": [MC_FM], "inputs": {"venue_id": "other-lab"}},
    ):
        _refused(rig, rig.owner, "algorithm_lab", NOT_FOUND, 404, arguments)
    own = _ok(
        rig,
        rig.other,
        "algorithm_lab",
        {"action": "run", "algorithm_id": MC_FM, "inputs": {"venue_id": "other-lab"}},
    )["result"]
    assert own["input"]["venue_id"] == "other-lab"
    public = _ok(
        rig,
        rig.owner,
        "algorithm_lab",
        {"action": "run", "algorithm_id": MC_FM, "inputs": {"venue_id": "campus-small"}},
    )["result"]
    assert public["input"]["venue_id"] == "campus-small"
