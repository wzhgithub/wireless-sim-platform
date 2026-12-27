"""Seam S5 — the policy trained beforehand, run through the Remote Job Gateway (ADR-0016).

The example policy of the second step of ADR-0016 ships registered in the platform's own registry,
so a scenario that binds it runs on a gateway that registers nothing of its own: the gateway
compiles it against the registry's manifests and serves its batches in the job's pool on the
host's GPU inference slots. Such a run must be controlled throughout — no decision answered by a
fallback action — and its manifest must record the model and the device the batches were computed
on, read from the pool that computed them.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from plugins_examples.trained_mcs_policy import (
    SHIPPED_WEIGHTS_SHA256,
    TRAINED_MCS,
    trained_mcs_manifest,
)
from wsim.contracts import ControlScope, JobStatus, ScenarioSpec
from wsim.contracts.models import PolicyModelRecord
from wsim.gateway import GatewayClient, create_gateway_app
from wsim.gpu_pool import model_compute_device
from wsim.store import SqliteArtifactStore

from .support import control_binding, make_access_token, make_service, make_user, plain_link

TRAINED = f"{TRAINED_MCS}@1.0.0"
#: Decisions of a 0.3 s run under the default 100 ms trigger: t = 0.0, 0.1, 0.2.
DECISIONS = 3


@pytest.fixture
def trained_gateway(store: SqliteArtifactStore) -> Iterator[GatewayClient]:
    """A typed client of a gateway that registers nothing of its own.

    The service is built without an executor, as ``wsim gateway serve`` builds it, so the registry
    it compiles and runs against is the platform's own (``official_plugins()``).
    """
    service = make_service(store)
    app = create_gateway_app(service=service)
    token = make_access_token(store, make_user(store, username="alice"))
    try:
        with GatewayClient.over_asgi(app, token=token) as client:
            yield client
    finally:
        service.close()


def trained_link() -> ScenarioSpec:
    """The plain link under the trained MCS policy, bound by the id the registry serves it under."""
    binding = control_binding("mcs", trained_mcs_manifest(), scope=ControlScope(all_nodes=True))
    return plain_link(duration_s=0.3).model_copy(update={"plugin_bindings": {"mcs": binding}})


def test_a_scenario_under_the_trained_policy_runs_through_the_gateway(
    trained_gateway: GatewayClient, store: SqliteArtifactStore
) -> None:
    # The registry offers the policy's manifest: the scenario validates on this host.
    validated = trained_gateway.validate(trained_link())
    assert validated.valid and validated.error is None

    job = trained_gateway.wait_for_job(trained_gateway.submit_scenario(trained_link()).job_id)

    assert job.status is JobStatus.SUCCEEDED, job.result
    run = trained_gateway.get_run(job.target_ref_id)
    assert run == store.get_run_manifest(run.run_id)
    assert run.metrics_summary.control_decisions_count == DECISIONS
    assert run.metrics_summary.control_fallback_count == 0  # controlled throughout
    handed = model_compute_device()  # the device the gateway builds its pools on
    assert run.model_policies == {
        TRAINED: PolicyModelRecord(
            device=handed.device, backend=handed.backend, model_sha256=SHIPPED_WEIGHTS_SHA256
        )
    }
