"""Seam S5 — which engine the gateway runs a scenario on, chosen by the host's settings.

The gateway runs every scenario on the Python reference engine unless the host it is deployed
on names another: ``WSIM_ENGINE_BINARY`` gives the path of a ``wsim_engine`` executable, and
every run — and every run of an experiment — the gateway makes from then on is executed by
that engine, with the engine's own capability manifest as what scenarios are compiled against.
It is how a deployment, a container or a pod, runs the C++ engine with ns-3 linked without a
line of Python of its own.

The engine these tests name is the executable stand-in the engine adapter's own tests use: it
speaks the engine's control protocol and answers as the engine does, so what is checked here is
which engine the gateway reaches and whose capabilities it compiles against — not the engine
itself, which has its own tests.
"""

from __future__ import annotations

import stat
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from wsim.contracts import (
    EnvironmentSpec,
    ExperimentSpec,
    HeterogeneousNodeSpec,
    JobKind,
    JobStatus,
    JobSubmitRequest,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    RadioInterfaceSpec,
    ScenarioSpec,
    TrafficFlowSpec,
    ValidateRequest,
)
from wsim.engine_ns3 import load_bundled_capability_manifest
from wsim.gateway import GatewayService
from wsim.store import SqliteArtifactStore

from .support import make_service, ordinary_user, plain_link

#: What the reference engine calls itself in every run it makes.
REFERENCE_BASELINE = "wsim-reference-python-1.0.0"

#: The setting through which a host names the engine the gateway runs.
ENGINE_SETTING = "WSIM_ENGINE_BINARY"

#: How long a test waits for a job the gateway runs on the stand-in engine.
JOB_TIMEOUT_S = 120.0


#: The source of the engine stand-in the engine adapter's own tests run.
STUB_SOURCE = Path(__file__).resolve().parents[1] / "test_engine_ns3" / "stub_engine.py"


@pytest.fixture
def engine(tmp_path: Path) -> Path:
    """The engine stand-in, installed as a program this interpreter runs.

    Its source is the one the engine adapter's own tests run, read from its file rather than
    imported: a test directory is a package of its own, and this one does not reach into
    another's.
    """
    program = tmp_path / "wsim_engine"
    program.write_text(
        f"#!{sys.executable}\n{STUB_SOURCE.read_text(encoding='utf-8')}", encoding="utf-8"
    )
    program.chmod(program.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return program


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteArtifactStore]:
    """An authoritative store with nothing registered yet."""
    with SqliteArtifactStore(tmp_path / "store") as opened:
        yield opened


@pytest.fixture
def service(store: SqliteArtifactStore) -> Iterator[GatewayService]:
    """A gateway on this host's settings, as ``wsim gateway serve`` builds it."""
    opened = make_service(store)
    yield opened
    opened.close()


def _built_scenario() -> ScenarioSpec:
    """A link written for the built engine's manifest.

    The built engine's ``mac.tdma.v1`` takes a slot duration where the reference engine's takes a
    frame and its slots, so a scenario for one is not a scenario for the other. The interfaces
    here carry no parameters of their own, which both manifests accept.
    """
    interface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20.0e6,
        tx_power_dbm=20.0,
        antenna=ModelSpecRef(type="ant.isotropic.v1", version="1.0.0"),
        protocol_stack=ModelSpecRef(type="mac.tdma.v1", version="1.0.0"),
    )
    profile = NodeProfile(
        profile_id="terminal",
        role=NodeRole.TERMINAL,
        mobility=ModelSpecRef(type="mob.static.v1", version="1.0.0"),
        interfaces=(interface,),
    )
    return ScenarioSpec(
        scenario_id="the-named-engine-s-line",
        duration_s=0.2,
        environment=EnvironmentSpec(
            propagation=ModelSpecRef(
                type="prop.log_distance.v1", version="1.0.0", params={"exponent": 3.0}
            )
        ),
        node_profiles={"terminal": profile},
        nodes={
            "a": HeterogeneousNodeSpec(node_id="a", profile_id="terminal"),
            "b": HeterogeneousNodeSpec(
                node_id="b", profile_id="terminal", position_m=(300.0, 0.0, 1.0)
            ),
        },
        logical_links={
            "ab": LogicalLinkSpec(
                link_id="ab",
                src_node_id="a",
                src_interface_id="rf0",
                dst_node_id="b",
                dst_interface_id="rf0",
                link_role=LinkRole.ACCESS,
            )
        },
        traffic_flows={
            "f": TrafficFlowSpec(
                flow_id="f",
                src_node_id="a",
                dst_node_id="b",
                model=ModelSpecRef(
                    type="traffic.cbr.v1", version="1.0.0", params={"rate_pps": 50.0}
                ),
                start_s=0.0,
                stop_s=0.2,
            )
        },
    )


def _wait_for(service: GatewayService, job_id: str) -> Any:
    """The job when it has ended: a job on the stand-in engine takes a moment, not a minute."""
    deadline = time.monotonic() + JOB_TIMEOUT_S
    while time.monotonic() < deadline:
        job = service.get_job(job_id)
        if job.status in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED):
            return job
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not end within {JOB_TIMEOUT_S} s")


# --------------------------------------------------------------------------
# Which engine a gateway runs
# --------------------------------------------------------------------------


def test_without_the_setting_a_gateway_runs_the_reference_engine(
    service: GatewayService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENGINE_SETTING, raising=False)

    assert service.capabilities().ns3_baseline_id == REFERENCE_BASELINE


def test_a_setting_that_names_no_engine_is_refused_when_the_gateway_starts(
    store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A deployment that misnames its engine learns it when the gateway starts, and not from
    the first run it submits."""
    monkeypatch.setenv(ENGINE_SETTING, str(tmp_path / "nowhere" / "wsim_engine"))

    with pytest.raises(Exception, match="WSIM_ENGINE_BINARY"):
        make_service(store)


def test_with_the_setting_a_gateway_reports_the_named_engine_s_own_capabilities(
    engine: Path, store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway says what it runs: with the setting, it is the named engine's manifest."""
    monkeypatch.setenv(ENGINE_SETTING, str(engine))
    service = make_service(store)
    try:
        capabilities = service.capabilities()

        assert capabilities == load_bundled_capability_manifest()
        assert capabilities.ns3_baseline_id != REFERENCE_BASELINE
    finally:
        service.close()


# --------------------------------------------------------------------------
# A run, and an experiment, made through the gateway
# --------------------------------------------------------------------------


def test_a_scenario_only_the_reference_engine_accepts_is_refused_when_it_is_submitted(
    engine: Path, store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenarios are compiled against the engine the host named: a scenario that engine cannot
    run is refused when it is submitted, with the reason, and not started to fail at run time."""
    monkeypatch.setenv(ENGINE_SETTING, str(engine))
    service = make_service(store)
    try:
        user = ordinary_user(store)

        answer = service.validate(ValidateRequest(scenario=plain_link()), actor=user)

        assert answer.valid is False
        assert answer.error is not None
        assert "mac.tdma.v1" in answer.error.message
    finally:
        service.close()


def test_a_run_made_through_the_gateway_is_executed_by_the_engine_the_host_named(
    engine: Path, store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENGINE_SETTING, str(engine))
    service = make_service(store)
    try:
        user = ordinary_user(store)

        job = service.submit_job(
            JobSubmitRequest(job_kind=JobKind.SINGLE_RUN, scenario=_built_scenario()),
            submitted_by_user_id=user.user_id,
            actor=user,
        )
        finished = _wait_for(service, job.job_id)

        assert finished.status is JobStatus.SUCCEEDED, finished.result
        manifest = store.get_run_manifest(finished.target_ref_id)
        assert manifest.ns3_baseline_id != REFERENCE_BASELINE
        assert manifest.metrics_summary.total_e2e_packets_sent > 0
    finally:
        service.close()


def test_an_experiment_made_through_the_gateway_is_executed_by_the_engine_the_host_named(
    engine: Path, store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENGINE_SETTING, str(engine))
    service = make_service(store)
    try:
        user = ordinary_user(store)
        experiment = ExperimentSpec(
            experiment_id="a-sweep",
            scenario=_built_scenario(),
            sweep_params={"environment.propagation.params.exponent": [2.5, 3.0]},
            seed_list=(42,),
        )

        job = service.submit_job(
            JobSubmitRequest(job_kind=JobKind.EXPERIMENT, experiment=experiment),
            submitted_by_user_id=user.user_id,
            actor=user,
        )
        finished = _wait_for(service, job.job_id)

        assert finished.status is JobStatus.SUCCEEDED, finished.result
        variants = finished.result["variants"]
        assert len(variants) == 2
        for variant in variants:
            assert store.get_run_manifest(variant["run_id"]).ns3_baseline_id != REFERENCE_BASELINE
    finally:
        service.close()
