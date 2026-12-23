"""Seam S5 — ``POST /api/v1/scenarios/generate``: the platform's scenario generator, over HTTP.

The console offers three ways to start a scenario: an empty one, one of the repository's
examples, and a network generated from parameters. The third needs the gateway to run the
scenario generator the platform already has (``plugins_examples.scenario_generator``): the
browser sends the parameters and receives the scenario it asked for, ready to be edited and
submitted. The gateway here only carries the call — the generator and its determinism are the
plugin's own, so every expectation below is derived by running the generator itself.
"""

from __future__ import annotations

import stat
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from wsim.contracts import ScenarioSpec
from wsim.gateway import ASGITransport, create_gateway_app
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

from .support import make_access_token, make_service, ordinary_user

API = "/api/v1"
GENERATE = f"{API}/scenarios/generate"


@pytest.fixture
def app(store: SqliteArtifactStore, executor: RunExecutor) -> FastAPI:
    return create_gateway_app(service=make_service(store, executor=executor))


def call(
    app: FastAPI, token: str | None, parameters: dict[str, Any] | None = None
) -> httpx.Response:
    """One ``POST`` to the generator route, with the given access token when there is one."""
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    with httpx.Client(transport=ASGITransport(app), base_url="https://gateway.test") as client:
        return client.post(GENERATE, json=parameters or {}, headers=headers)


def generated(parameters: dict[str, Any]) -> ScenarioSpec:
    """What the platform's own generator makes of ``parameters`` — the expectation of a test."""
    from plugins_examples.scenario_generator import MeshScenarioGenerator
    from wsim.store import SeededRng

    settings = {"base_seed": 42, **parameters}
    return MeshScenarioGenerator().generate(settings, SeededRng(42, "scenario"))


# --------------------------------------------------------------------------
# What the route answers
# --------------------------------------------------------------------------


def test_a_generation_answers_the_scenario_the_platforms_generator_makes(
    app: FastAPI, store: SqliteArtifactStore
) -> None:
    user = ordinary_user(store)
    parameters = {"clusters": 2, "terminals_per_cluster": 4, "gateways": 1, "monitors": 0}

    answer = call(app, make_access_token(store, user), parameters)

    assert answer.status_code == 200
    body = answer.json()
    assert set(body) == {"scenario", "parameters"}
    expected = generated(parameters)
    assert ScenarioSpec.model_validate(body["scenario"]) == expected
    # The route says which parameters it used: the ones that were given, and nothing else —
    # a parameter left out is the generator's own default, which the scenario itself shows.
    assert body["parameters"] == parameters


def test_the_same_parameters_and_seed_always_generate_the_same_scenario(
    app: FastAPI, store: SqliteArtifactStore
) -> None:
    """The generator is deterministic, and the route does not disturb that: a user who asks
    twice for the same network edits the same nodes each time."""
    token = make_access_token(store, ordinary_user(store))
    parameters = {"clusters": 1, "terminals_per_cluster": 3}

    first = call(app, token, parameters).json()["scenario"]
    second = call(app, token, parameters).json()["scenario"]

    assert first == second


def test_another_seed_generates_another_placement_of_the_same_network(
    app: FastAPI, store: SqliteArtifactStore
) -> None:
    token = make_access_token(store, ordinary_user(store))
    parameters = {"clusters": 1, "terminals_per_cluster": 3}

    first = call(app, token, {**parameters, "base_seed": 7}).json()["scenario"]
    second = call(app, token, {**parameters, "base_seed": 8}).json()["scenario"]

    assert set(first["nodes"]) == set(second["nodes"])
    assert first["nodes"] != second["nodes"]


def test_a_scenario_that_is_generated_can_be_validated_and_run_through_the_gateway(
    app: FastAPI, store: SqliteArtifactStore
) -> None:
    """The point of the route: what it answers is a scenario the gateway itself accepts."""
    token = make_access_token(store, ordinary_user(store))
    scenario = call(app, token, {"clusters": 1, "terminals_per_cluster": 3}).json()["scenario"]
    headers = {"Authorization": f"Bearer {token}"}

    with httpx.Client(transport=ASGITransport(app), base_url="https://gateway.test") as client:
        validated = client.post(f"{API}/validate", json={"scenario": scenario}, headers=headers)
        submitted = client.post(
            f"{API}/jobs", json={"job_kind": "single_run", "scenario": scenario}, headers=headers
        )

    assert validated.status_code == 200 and validated.json()["valid"] is True
    assert submitted.status_code == 201
    assert submitted.json()["job_kind"] == "single_run"


def test_the_default_network_is_the_generators_own(
    app: FastAPI, store: SqliteArtifactStore
) -> None:
    """No parameters at all: the generator's defaults, which the console's form offers."""
    token = make_access_token(store, ordinary_user(store))

    scenario = call(app, token).json()["scenario"]

    assert ScenarioSpec.model_validate(scenario) == generated({})


# --------------------------------------------------------------------------
# Refusals
# --------------------------------------------------------------------------


def test_a_parameter_the_generator_does_not_know_is_refused(
    app: FastAPI, store: SqliteArtifactStore
) -> None:
    """A misspelt parameter would otherwise silently produce the default network."""
    token = make_access_token(store, ordinary_user(store))

    answer = call(app, token, {"clusters": 2, "clusterz": 3})

    assert answer.status_code == 400
    envelope = answer.json()
    assert envelope["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert "clusterz" in envelope["message"]


@pytest.mark.parametrize(
    "parameters",
    [
        {"clusters": 0},
        {"terminals_per_cluster": 0},
        {"gateways": -1},
        {"clusters": "many"},
        {"duration_s": 0},
        {"position_jitter_m": -1.0},
        {"with_jammer": "yes"},
        {"control": "telepathy"},
    ],
    ids=[
        "no cluster",
        "no terminal in a cluster",
        "a negative count",
        "a count that is not a number",
        "a duration of nothing",
        "a negative jitter",
        "a flag that is not a flag",
        "an unknown control loop",
    ],
)
def test_a_parameter_the_generator_cannot_work_with_is_refused_before_it_runs(
    app: FastAPI, store: SqliteArtifactStore, parameters: dict[str, Any]
) -> None:
    token = make_access_token(store, ordinary_user(store))

    answer = call(app, token, parameters)

    assert answer.status_code == 400
    assert answer.json()["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert next(iter(parameters)) in answer.json()["message"]


def test_the_route_requires_an_identified_user(app: FastAPI) -> None:
    answer = call(app, None, {"clusters": 1})

    assert answer.status_code == 401
    assert answer.json()["error_code"] == "UNAUTHENTICATED"


def test_an_ordinary_user_may_generate_a_scenario(app: FastAPI, store: SqliteArtifactStore) -> None:
    """Generating a scenario is part of submitting one: it is not an administrator's act."""
    user: UserRecord = ordinary_user(store)

    assert call(app, make_access_token(store, user), {"clusters": 1}).status_code == 200


def test_a_generation_leaves_no_record_behind(app: FastAPI, store: SqliteArtifactStore) -> None:
    """Generating is not submitting: nothing is stored and no job is made."""
    user = ordinary_user(store)
    token = make_access_token(store, user)
    audited_before = len(store.list_audit(limit=100))

    call(app, token, {"clusters": 1})

    assert store.list_jobs(user.user_id, limit=10) == []
    # Making the access token was audited; generating the scenario added no record of its own.
    assert len(store.list_audit(limit=100)) == audited_before


def test_a_generated_network_is_written_for_the_engine_the_host_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deployment runs the C++ engine, whose TDMA takes another parameter than the reference
    engine's: the network the route answers must be one that engine runs.

    The console offers a generated network as a way to start on a deployment, where none of
    the shipped examples can run. It was refused there as the examples are, because the
    generator writes every interface for the reference engine.
    """
    # The engine stand-in, made from the source the engine adapter's own tests run: the file is
    # read rather than imported, as one test directory does not reach into another's.
    stub_source = Path(__file__).resolve().parents[1] / "test_engine_ns3" / "stub_engine.py"
    program = tmp_path / "wsim_engine"
    program.write_text(f"#!{sys.executable}\n{stub_source.read_text(encoding='utf-8')}", "utf-8")
    program.chmod(program.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    monkeypatch.setenv("WSIM_ENGINE_BINARY", str(program))
    with SqliteArtifactStore(tmp_path / "store") as store:
        app = create_gateway_app(store)
        token = make_access_token(store, ordinary_user(store))

        scenario = call(app, token, {"clusters": 1, "terminals_per_cluster": 3}).json()["scenario"]

        stacks = {
            interface["protocol_stack"]["type"]: interface["protocol_stack"]["params"]
            for profile in scenario["node_profiles"].values()
            for interface in profile["interfaces"]
        }
        # A frame of 0.05 s with 40 slots: one slot lasts 0.05 / 40 s.
        assert stacks["mac.tdma.v1"] == {"slot_duration_s": 0.05 / 40}
        # The generator gives a CSMA interface a window of 31 slots; the reference engine's slot
        # is 50 microseconds, so the window lasts 31 x 50e-6 s.
        assert stacks["mac.csma.v1"] == {"contention_window_s": 31 * 50e-6}
        with httpx.Client(transport=ASGITransport(app), base_url="https://gateway.test") as client:
            validated = client.post(
                f"{API}/validate",
                json={"scenario": scenario},
                headers={"Authorization": f"Bearer {token}"},
            )

        assert validated.status_code == 200 and validated.json()["valid"] is True


def test_without_the_setting_a_generated_network_is_written_for_the_reference_engine(
    app: FastAPI, store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WSIM_ENGINE_BINARY", raising=False)
    token = make_access_token(store, ordinary_user(store))

    scenario = call(app, token, {"clusters": 1, "terminals_per_cluster": 3}).json()["scenario"]

    interface = next(iter(scenario["node_profiles"].values()))["interfaces"][0]
    assert "frame_duration_s" in interface["protocol_stack"]["params"]
