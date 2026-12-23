"""Seam S5 — the console's listings: jobs, experiments and runs of the signed-in user.

The console's first screen is what a user may see: their own jobs, experiments and runs, newest
first, paged, an administrator seeing everyone's. Records that predate any user belong to the
administrators alone, and another user's records are not found — the same 404 an unknown id gets.
Every expectation about membership and order is derived from the authoritative store's own data
(the database the gateway serves), never from the code under test.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from wsim.contracts import ExperimentSpec, JobKind, JobRecord
from wsim.gateway import ASGITransport, GatewayClient, create_gateway_app
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore

from .support import make_access_token, make_service, make_user, plain_link

API = "/api/v1"


# --------------------------------------------------------------------------
# The world: a store, a gateway, three users and their records
# --------------------------------------------------------------------------


@dataclass
class World:
    """The records one module of tests reads: who submitted what, and the clients that read them."""

    store: SqliteArtifactStore
    as_alice: httpx.Client
    as_bob: httpx.Client
    as_admin: httpx.Client
    alice_id: str
    alice_jobs: list[str]
    bob_jobs: list[str]
    unowned_job: str
    experiment_id: str
    unowned_experiment: str
    alice_runs: list[str]
    bob_runs: list[str]
    unowned_run: str


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """A gateway over its own store, holding jobs, an experiment and runs of three origins.

    Alice (an ordinary user) submitted two single runs and one experiment through the gateway;
    Bob submitted one run. One job, one experiment and one run predate any user: they were
    recorded on the store directly, the way the pre-console tools did.
    """
    root = tmp_path_factory.mktemp("listings-store")
    store = SqliteArtifactStore(root / "store")
    service = make_service(store, executor=RunExecutor())
    app = create_gateway_app(service=service)

    alice = make_user(store, username="alice")
    bob = make_user(store, username="bob")
    admin = make_user(store, username="admin", admin=True)

    alice_gateway = GatewayClient.over_asgi(app, token=make_access_token(store, alice))
    bob_gateway = GatewayClient.over_asgi(app, token=make_access_token(store, bob))
    try:
        alice_jobs = [
            alice_gateway.wait_for_job(
                alice_gateway.submit_scenario(
                    plain_link(scenario_id), idempotency_key=scenario_id
                ).job_id
            ).job_id
            for scenario_id in ("alpha-link", "beta-link")
        ]
        bob_jobs = [
            bob_gateway.wait_for_job(
                bob_gateway.submit_scenario(
                    plain_link("gamma-link"), idempotency_key="gamma"
                ).job_id
            ).job_id
        ]
        experiment_job = alice_gateway.submit_experiment(
            ExperimentSpec(
                experiment_id="alice-sweep",
                scenario=plain_link("sweep-scenario"),
                sweep_params={"traffic_flows.f.model.params.rate_pps": [10, 20]},
                seed_list=(42,),
            ),
            idempotency_key="alice-sweep",
        ).job_id
        experiment_id = alice_gateway.wait_for_job(experiment_job).target_ref_id
    finally:
        alice_gateway.close()
        bob_gateway.close()

    # Records that predate any user: saved on the store directly, with no submitting user.
    unowned_run = RunExecutor().run_scenario(plain_link("pre-console-run"), store).run_id
    unowned_experiment = "pre-console-sweep"
    store.save_experiment(
        ExperimentSpec(experiment_id=unowned_experiment, scenario=plain_link("pre-sweep")),
        "succeeded",
    )
    unowned_job = "job-preconsole"
    store.save_job(
        JobRecord(job_id=unowned_job, idempotency_key="pre-console", job_kind=JobKind.SINGLE_RUN)
    )

    # Alice's runs: the two single runs her jobs produced, and her experiment's variant runs
    # (the experiment job's own target is the experiment, not a run).
    alice_single_jobs = list(alice_jobs)  # before the experiment's job joined them
    alice_jobs.append(experiment_job)  # the experiment's own job is one of her jobs
    alice_runs = [store.get_job(job_id).target_ref_id for job_id in alice_single_jobs]
    alice_runs += [manifest.run_id for manifest in store.list_runs(experiment_id)]
    bob_runs = [store.get_job(bob_jobs[0]).target_ref_id]

    world = World(
        store=store,
        as_alice=_client_for(app, make_access_token(store, alice)),
        as_bob=_client_for(app, make_access_token(store, bob)),
        as_admin=_client_for(app, make_access_token(store, admin)),
        alice_id=alice.user_id,
        alice_jobs=alice_jobs,
        bob_jobs=bob_jobs,
        unowned_job=unowned_job,
        experiment_id=experiment_id,
        unowned_experiment=unowned_experiment,
        alice_runs=alice_runs,
        bob_runs=bob_runs,
        unowned_run=unowned_run,
    )
    yield world
    for client in (world.as_alice, world.as_bob, world.as_admin):
        client.close()
    service.close()
    store.close()


def _client_for(app: FastAPI, token: str) -> httpx.Client:
    """A plain HTTP client presenting one access token, over the application in this process."""
    return httpx.Client(
        transport=ASGITransport(app),
        base_url="http://gateway",
        headers={"Authorization": f"Bearer {token}"},
    )


def get_json(client: httpx.Client, path: str, *, expected_status: int = 200) -> Any:
    """GET one listing route; return its JSON body, asserting the status it answered with."""
    response = client.get(f"{API}{path}")
    assert response.status_code == expected_status, response.text
    return response.json()


def ids_of(items: list[dict[str, Any]], key: str) -> list[str]:
    return [item[key] for item in items]


def db_order(
    db_path: Path,
    table: str,
    id_column: str,
    *,
    user_column: str | None = None,
    user_id: str | None = None,
) -> list[str]:
    """The ids of ``table`` as the authoritative database orders them, newest first.

    The expectation is read from the store's own database — the same rows, ordered by their
    ``created_at`` — so the test never derives an order from the code under test.
    """
    conn = sqlite3.connect(db_path)
    try:
        where = f" WHERE {user_column} = ?" if user_column and user_id else ""
        parameters = [user_id] if where else []
        rows = conn.execute(
            f"SELECT {id_column} FROM {table}{where} ORDER BY created_at DESC, {id_column} DESC",
            parameters,
        ).fetchall()
    finally:
        conn.close()
    return [row[0] for row in rows]


# --------------------------------------------------------------------------
# Jobs
# --------------------------------------------------------------------------


def test_a_user_lists_their_own_jobs_newest_first_and_pages_through_them(world: Any) -> None:
    expected = db_order(
        world.store.db_path,
        "jobs",
        "job_id",
        user_column="submitted_by_user_id",
        user_id=world.alice_id,
    )
    items = get_json(world.as_alice, "/jobs")
    assert ids_of(items, "job_id") == expected
    assert set(ids_of(items, "job_id")) == set(world.alice_jobs)
    assert all(item["submitted_by_user_id"] == world.alice_id for item in items)
    assert all(item["status"] == "succeeded" for item in items)

    first_page = get_json(world.as_alice, "/jobs?limit=2")
    assert ids_of(first_page, "job_id") == expected[:2]
    second_page = get_json(world.as_alice, f"/jobs?limit=2&before={expected[1]}")
    assert ids_of(second_page, "job_id") == expected[2:]
    past_the_end = get_json(world.as_alice, f"/jobs?limit=2&before={expected[2]}")
    assert past_the_end == []


def test_an_administrator_sees_every_users_jobs_including_unowned_ones(world: Any) -> None:
    items = get_json(world.as_admin, "/jobs")
    assert set(ids_of(items, "job_id")) == set(
        world.alice_jobs + world.bob_jobs + [world.unowned_job]
    )
    assert ids_of(items, "job_id") == db_order(world.store.db_path, "jobs", "job_id")
    unowned = next(item for item in items if item["job_id"] == world.unowned_job)
    assert unowned["submitted_by_user_id"] is None


def test_a_job_listing_filters_by_status_and_refuses_a_bad_request(world: Any) -> None:
    succeeded = get_json(world.as_alice, "/jobs?status=succeeded")
    assert set(ids_of(succeeded, "job_id")) == set(world.alice_jobs)
    assert get_json(world.as_alice, "/jobs?status=failed") == []
    assert get_json(world.as_alice, "/jobs?status=cancelled") == []

    response = world.as_alice.get(f"{API}/jobs?limit=0")
    assert response.status_code == 400
    assert response.json()["error_code"] == "SCHEMA_VALIDATION_ERROR"

    unknown_cursor = world.as_alice.get(f"{API}/jobs?before=job-nowhere")
    assert unknown_cursor.status_code == 404
    assert unknown_cursor.json()["error_code"] == "RESOURCE_NOT_FOUND"


def test_a_user_sees_no_other_users_job(world: Any) -> None:
    assert set(ids_of(get_json(world.as_bob, "/jobs"), "job_id")) == set(world.bob_jobs)
    assert world.alice_jobs[0] not in ids_of(get_json(world.as_bob, "/jobs"), "job_id")


# --------------------------------------------------------------------------
# Experiments
# --------------------------------------------------------------------------


def test_a_user_lists_their_experiments_with_their_run_counts(world: Any) -> None:
    items = get_json(world.as_alice, "/experiments")
    assert ids_of(items, "experiment_id") == [world.experiment_id]
    summary = items[0]
    assert summary["status"] == "succeeded"
    assert (summary["run_count"], summary["succeeded_run_count"]) == (2, 2)
    assert summary["submitted_by_user_id"] == world.alice_id
    assert summary["created_at"] and summary["finished_at"]


def test_an_experiment_without_a_user_is_an_administrators_alone(world: Any) -> None:
    assert get_json(world.as_bob, "/experiments") == []
    admin_items = get_json(world.as_admin, "/experiments")
    assert set(ids_of(admin_items, "experiment_id")) == {
        world.experiment_id,
        world.unowned_experiment,
    }
    assert ids_of(admin_items, "experiment_id") == db_order(
        world.store.db_path, "experiments", "experiment_id"
    )
    unowned = next(
        item for item in admin_items if item["experiment_id"] == world.unowned_experiment
    )
    assert unowned["submitted_by_user_id"] is None and unowned["run_count"] == 0
    assert get_json(world.as_alice, f"/experiments/{world.unowned_experiment}", expected_status=404)


def test_an_experiment_detail_reports_its_variants(world: Any) -> None:
    detail = get_json(world.as_alice, f"/experiments/{world.experiment_id}")
    assert detail["experiment_id"] == world.experiment_id
    assert (detail["status"], detail["scenario_id"]) == ("succeeded", "sweep-scenario")
    assert (detail["run_count"], detail["succeeded_run_count"]) == (2, 2)
    variants = detail["variants"]
    assert [variant["variant_id"] for variant in variants] == [
        "alice-sweep#v0000",
        "alice-sweep#v0001",
    ]
    assert [
        variant["sweep_values"]["traffic_flows.f.model.params.rate_pps"] for variant in variants
    ] == [10, 20]
    assert all(variant["seed"] == 42 for variant in variants)
    assert all(variant["status"] == "succeeded" for variant in variants)
    assert all(variant["error"] is None for variant in variants)
    for variant in variants:
        manifest = world.store.get_run_manifest(variant["run_id"])
        assert manifest.experiment_id == world.experiment_id
        assert variant["metrics"] is not None
        assert variant["metrics"]["total_e2e_packets_delivered"] == (
            manifest.metrics_summary.total_e2e_packets_delivered
        )


def test_an_experiment_detail_is_not_found_for_another_user_or_an_unknown_id(world: Any) -> None:
    envelope = world.as_bob.get(f"{API}/experiments/{world.experiment_id}")
    assert envelope.status_code == 404
    assert envelope.json()["error_code"] == "RESOURCE_NOT_FOUND"
    assert world.as_alice.get(f"{API}/experiments/experiment-nowhere").status_code == 404


# --------------------------------------------------------------------------
# Runs
# --------------------------------------------------------------------------


def test_a_user_lists_their_own_runs_newest_first_and_pages_through_them(world: Any) -> None:
    expected = [
        run_id
        for run_id in db_order(world.store.db_path, "runs", "run_id")
        if run_id in set(world.alice_runs)
    ]
    items = get_json(world.as_alice, "/runs")
    assert set(ids_of(items, "run_id")) == set(world.alice_runs)
    assert ids_of(items, "run_id") == expected
    for item in items:
        assert item["runner_state"] == "succeeded"
        assert item["termination_reason"] == "completed"
        assert item["confidence_level"]
        assert "e2e_delivery_ratio" in item["metrics"]
    swept = next(item for item in items if item["experiment_id"] == world.experiment_id)
    assert swept["scenario_id"] == "sweep-scenario"

    first_page = get_json(world.as_alice, "/runs?limit=2")
    assert ids_of(first_page, "run_id") == expected[:2]
    second_page = get_json(world.as_alice, f"/runs?limit=2&before={expected[1]}")
    assert ids_of(second_page, "run_id") == expected[2:]
    past_the_end = get_json(
        world.as_alice, f"/runs?limit=2&before={ids_of(second_page, 'run_id')[-1]}"
    )
    assert past_the_end == []


def test_a_user_sees_no_other_users_run_and_an_administrator_sees_every_run(world: Any) -> None:
    assert set(ids_of(get_json(world.as_bob, "/runs"), "run_id")) == set(world.bob_runs)
    admin_runs = get_json(world.as_admin, "/runs")
    assert set(ids_of(admin_runs, "run_id")) == set(
        world.alice_runs + world.bob_runs + [world.unowned_run]
    )


def test_the_run_routes_of_another_user_or_of_an_unknown_run_are_not_found(world: Any) -> None:
    assert world.as_bob.get(f"{API}/runs/{world.alice_runs[0]}").status_code == 404
    assert world.as_alice.get(f"{API}/runs/{world.unowned_run}").status_code == 404
    assert world.as_alice.get(f"{API}/runs/run-nowhere").status_code == 404
