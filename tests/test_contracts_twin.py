"""Seam S1 — the contracts the Digital Twin and the High-Speed Heterogeneous Network add.

Two top-level scenarios — a twin of a virtual, a measured or a live site, and a network of twenty
base stations and a thousand terminals — are run by one platform. What they add to its frozen
contracts is tested here at the public seams: the models of ``wsim.contracts`` as they cross a
boundary (JSON in, JSON out, a canonical digest, an exported JSON Schema, a SQLite table), and the
two errors the gateway answers with. Nothing here reaches into a private helper.

Every payload written before the Digital Twin is written out here as a literal, the way the
platform wrote it then: what such a payload becomes today is compared against that literal, never
against what today's models produce.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from pydantic import BaseModel, ValidationError

from wsim.contracts import (
    DB_SCHEMA_PATH,
    AlgorithmBenchmarkInput,
    AlgorithmBenchmarkPlugin,
    AlgorithmBenchmarkResult,
    AlgorithmBenchmarkRunRequest,
    AlgorithmBenchmarkRunResponse,
    AlgorithmCompareResponse,
    AlgorithmCurve,
    AlgorithmListResponse,
    AlgorithmMetric,
    AlgorithmPipelineStep,
    AlgorithmSummary,
    ArtifactIntegrityError,
    BiasRegressionRequest,
    BiasRegressionResponse,
    BindingMap,
    CheckpointableEngineAdapter,
    CollectedDataAsset,
    ConfidenceLevel,
    CorrelationAnalysisResponse,
    CorrelationFactor,
    CoverageDeltaResponse,
    CoverageFieldResponse,
    CoverageGridSpec,
    CoverageRecomputeRequest,
    DataAssetKind,
    DeterministicRng,
    EngineBackendKind,
    EngineBackendListResponse,
    EngineBackendStatus,
    EngineExecutionError,
    EngineUnavailableError,
    EnvironmentSpec,
    ForbiddenError,
    FrozenModel,
    GltfAssetRef,
    HandoverEventRecord,
    HeterogeneousNodeSpec,
    JobRecord,
    JobStageEvent,
    JobStatus,
    JobSubmitRequest,
    LiveEditPatch,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PacketEventRecord,
    PacketLineage,
    PlaybackDetailResponse,
    PlaybackEventMarker,
    PlaybackFrame,
    PlaybackFramesPage,
    PlaybackMeta,
    PlaybackNodeInfo,
    PluginKind,
    PluginManifest,
    PrbAllocationEntry,
    PrecomputedFieldRef,
    RadioInterfaceSpec,
    RealtimeEntityState,
    RealtimeEvent,
    RealtimeEventBatch,
    RealtimeEventStatus,
    RealtimeEventType,
    RealtimeIngestResult,
    RealtimePollerConfig,
    RealtimePollerCreateRequest,
    RealtimePollerListResponse,
    RealtimePollerResponse,
    RealtimeSourceKind,
    RealtimeStreamConfig,
    RealtimeStreamListResponse,
    RealtimeStreamResponse,
    RealtimeStreamSnapshot,
    RealtimeStreamUpsertRequest,
    RejectedRealtimeEvent,
    RunManifest,
    ScenarioSpec,
    SchedulerControlPatch,
    SchedulerControlStatus,
    SimulationEngineAdapter,
    SiteBoundaryConfig,
    SiteBoundaryLockedError,
    StationCombinationCandidate,
    StationRecommendationRequest,
    StationRecommendationResponse,
    StationWindowSample,
    TerminalWindowSample,
    TerminologyProfile,
    TerminologyProfileListResponse,
    TerminologyProfileResponse,
    TerminologyProfileUpsertRequest,
    TimelineAction,
    TwinFrozenModel,
    TwinLiveEditEstimateResponse,
    TwinLiveEditRequest,
    TwinRecomputeResponse,
    TwinSceneBundle,
    TwinSceneBundleListResponse,
    TwinSceneBundleResponse,
    TwinSceneBundleSaveRequest,
    TwinSceneBundleSummary,
    TwinSessionCreateRequest,
    TwinSessionResponse,
    TwinSnapshot,
    TwinSnapshotCreateRequest,
    TwinSnapshotListResponse,
    TwinSnapshotResponse,
    TwinVenue,
    TwinVenueListResponse,
    TwinVenueRef,
    TwinVenueResponse,
    TwinVenueSummary,
    TwinVenueUpsertRequest,
    VenueCoordinateSystem,
    VenueKind,
    VenueObstacle,
    VenueRoute,
    VenueSceneryItem,
    VenueTransform,
    WsimError,
    canonical_json_bytes,
    sha256_bytes,
    sha256_canonical,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.scheduler.errors import envelope_of, error_from_envelope
from wsim.store import SeededRng

SCHEMAS_DIR = Path(__file__).resolve().parents[1] / "schemas"
HEX = "0123456789abcdef"
SHA = HEX * 4


def schema_of(filename: str) -> dict[str, Any]:
    """One exported JSON Schema, as the console and an external tool read it."""
    schema: dict[str, Any] = json.loads((SCHEMAS_DIR / filename).read_text(encoding="utf-8"))
    return schema


# --------------------------------------------------------------------------
# What was written before the Digital Twin reads as it did
# --------------------------------------------------------------------------

#: A ``RunManifest`` as the platform wrote it: no engine backend, venue or statistics window.
RUN_MANIFEST_BEFORE_THE_TWIN: dict[str, Any] = {
    "run_id": "run-1",
    "scenario_id": "smoke-64",
    "engine_image_digest": f"sha256:{SHA}",
    "ns3_baseline_id": "wsim-reference-python-1.0.0",
    "engine_capability_api": "1.0.0",
    "sdk_version": "1.0.0",
    "cpu_arch": "darwin/arm64",
    "scenario_canonical_digest": "a" * 64,
    "build_plan_digest": "b" * 64,
}

#: The same manifest as the models wrote it back out before the Digital Twin.
RUN_MANIFEST_AS_WRITTEN_BEFORE_THE_TWIN: dict[str, Any] = {
    "artifact_checksums": {},
    "asset_digests": {},
    "base_seed": 42,
    "build_plan_digest": "b" * 64,
    "confidence_level": "model_assumption",
    "control_replay_log_uri": None,
    "cpu_arch": "darwin/arm64",
    "cuda_version": None,
    "engine_capability_api": "1.0.0",
    "engine_image_digest": f"sha256:{SHA}",
    "experiment_id": None,
    "gpu_model": None,
    "locked_plugins": [],
    "materialized_ir_digests": {},
    "metrics_summary": {
        "control_decisions_count": 0,
        "control_fallback_count": 0,
        "e2e_delivery_ratio": 0.0,
        "failure_reason_counts": {},
        "interference_edges_evaluated": 0,
        "mean_e2e_delay_ms": 0.0,
        "mean_sinr_db": None,
        "total_e2e_packets_delivered": 0,
        "total_e2e_packets_sent": 0,
        "total_hop_successes": 0,
        "total_hop_transmissions": 0,
    },
    "ns3_baseline_id": "wsim-reference-python-1.0.0",
    "parent_run_id": None,
    "pruning_threshold_snapshot": {
        "max_distance_m": None,
        "min_i_over_n_db": -10.0,
        "min_rx_interference_dbm": None,
        "require_band_overlap": True,
    },
    "replay_mode": "live_reexec",
    "rng_allocation_rule": "sha256(base_seed:stream_key)",
    "run_id": "run-1",
    "runner_state": "succeeded",
    "scenario_canonical_digest": "a" * 64,
    "scenario_id": "smoke-64",
    "sdk_version": "1.0.0",
    "termination_reason": "completed",
}

JOB_RECORD_BEFORE_THE_TWIN: dict[str, Any] = {
    "job_id": "job-1",
    "idempotency_key": "idem-1",
    "job_kind": "single_run",
    "submitted_by_user_id": "user-1",
}

JOB_RECORD_AS_WRITTEN_BEFORE_THE_TWIN: dict[str, Any] = {
    "error_code": None,
    "idempotency_key": "idem-1",
    "job_id": "job-1",
    "job_kind": "single_run",
    "result": {},
    "status": "pending",
    "submitted_by_user_id": "user-1",
    "submitted_host": "local",
    "target_ref_id": "",
}

SCENARIO_BEFORE_THE_TWIN: dict[str, Any] = {
    "scenario_id": "smoke-64",
    "version": "1.0.0",
    "duration_s": 10.0,
    "preset_refs": [],
    "environment": {
        "propagation": {
            "type": "prop.log_distance.v1",
            "version": "1.0.0",
            "params": {},
        },
        "noise_figure_db": 5.0,
        "ambient_psd_dbm_hz": -174.0,
    },
    "node_profiles": {
        "term": {
            "profile_id": "term",
            "role": "terminal",
            "mobility": {"type": "mob.static.v1", "version": "1.0.0", "params": {}},
            "interfaces": [
                {
                    "interface_id": "rf0",
                    "band_center_hz": 2.4e9,
                    "bandwidth_hz": 20e6,
                    "tx_power_dbm": 20.0,
                    "antenna": {"type": "ant.isotropic.v1", "version": "1.0.0", "params": {}},
                    "protocol_stack": {"type": "mac.tdma.v1", "version": "1.0.0", "params": {}},
                    "per_table_ref": None,
                    "channel_mode": "physical_model",
                    "extra_protocol_stacks": [],
                }
            ],
        }
    },
    "nodes": {
        "n0": {
            "node_id": "n0",
            "profile_id": "term",
            "subnet_ids": ["s0"],
            "position_m": [0.0, 0.0, 0.0],
            "metadata": {},
        }
    },
    "logical_links": {},
    "traffic_flows": {},
    "jammers": {},
    "faults": {},
    "interference_pruning": {
        "require_band_overlap": True,
        "min_rx_interference_dbm": None,
        "min_i_over_n_db": -10.0,
        "max_distance_m": None,
    },
    "data_bindings": [],
    "plugin_bindings": {},
    "remove_ids": {},
    "output_level": "sampled_trace",
    "base_seed": 42,
}

#: A job submitted as the console submitted it: a scenario to run once, nothing more. The
#: scenario is the one written out above, so that the whole submission is one literal.
JOB_SUBMIT_BEFORE_THE_TWIN: dict[str, Any] = {
    "job_kind": "single_run",
    "scenario": SCENARIO_BEFORE_THE_TWIN,
}


def test_a_run_manifest_from_before_the_twin_reads_as_it_did() -> None:
    """A run recorded without an engine backend, a venue or a statistics window was run by the
    Python engine on a scenario alone, in windows of 100 ms — which is what it reads as now. It
    was recorded before any policy computed with a model as well, so it scheduled none."""
    restored = RunManifest.model_validate(RUN_MANIFEST_BEFORE_THE_TWIN)

    assert restored.engine_backend == EngineBackendKind.PYTHON_REF.value == "python_ref"
    assert restored.venue_ref is None
    assert restored.window_ms == 100
    assert restored.model_policies == {}
    assert restored.model_dump(mode="json") == {
        **RUN_MANIFEST_AS_WRITTEN_BEFORE_THE_TWIN,
        "engine_backend": "python_ref",
        "venue_ref": None,
        "window_ms": 100,
        # Data Origin (ADR-0016) came later still: a run from before it says nothing of tracers.
        "tracers": [],
        "tracer_fallback_reasons": [],
        "model_policies": {},
    }


def test_a_run_manifest_from_before_the_twin_reads_the_same_from_its_json_text() -> None:
    """The store keeps a manifest as the JSON text it was given: it is read back unchanged."""
    text = json.dumps(RUN_MANIFEST_BEFORE_THE_TWIN)

    restored = RunManifest.model_validate_json(text)

    assert restored == RunManifest.model_validate(RUN_MANIFEST_BEFORE_THE_TWIN)
    assert RunManifest.model_validate_json(text).window_ms == 100


def test_a_job_record_from_before_the_twin_reads_as_it_did() -> None:
    """A job recorded without a backend, a twin session or an edit sequence belongs to no
    session and carries no edit."""
    restored = JobRecord.model_validate(JOB_RECORD_BEFORE_THE_TWIN)

    assert restored.engine_backend == "python_ref"
    assert restored.session_id is None
    assert restored.edit_seq is None
    assert restored.model_dump(mode="json") == {
        **JOB_RECORD_AS_WRITTEN_BEFORE_THE_TWIN,
        "engine_backend": "python_ref",
        "session_id": None,
        "edit_seq": None,
    }


def test_a_job_submitted_as_the_console_submitted_it_reads_as_it_did() -> None:
    """A submission that names no backend, venue, window or checkpoint asks for what it always
    asked for: the Python engine, no venue, 100 ms windows, a run from the start."""
    restored = JobSubmitRequest.model_validate(JOB_SUBMIT_BEFORE_THE_TWIN)

    assert restored.engine_backend == "python_ref"
    assert restored.venue_ref is None
    assert restored.window_ms == 100
    assert restored.checkpoint_run_id is None
    assert restored.checkpoint_time_s is None
    assert restored.scenario == ScenarioSpec.model_validate(JOB_SUBMIT_BEFORE_THE_TWIN["scenario"])
    assert restored.model_dump(mode="json") == {
        **JOB_SUBMIT_BEFORE_THE_TWIN,
        # A scenario from before does not require Sionna RT (ADR-0016), and says nothing of it:
        # the field is left out at its default, so the job reads as it was written.
        "scenario": SCENARIO_BEFORE_THE_TWIN,
        "submitted_host": "dgx-spark",
        "experiment": None,
        "parent_run_id": None,
        "replay_mode": "live_reexec",
        "no_cache": False,
        "engine_backend": "python_ref",
        "venue_ref": None,
        "window_ms": 100,
        "checkpoint_run_id": None,
        "checkpoint_time_s": None,
    }


@pytest.mark.parametrize(
    ("model", "payload"),
    [
        (RunManifest, RUN_MANIFEST_BEFORE_THE_TWIN),
        (JobRecord, JOB_RECORD_BEFORE_THE_TWIN),
        (JobSubmitRequest, JOB_SUBMIT_BEFORE_THE_TWIN),
    ],
    ids=lambda value: getattr(value, "__name__", ""),
)
def test_an_engine_backend_is_one_of_the_two_the_platform_runs(
    model: type[BaseModel], payload: dict[str, Any]
) -> None:
    """A job, a run and a submission name the engine backend that runs them. A name the
    platform does not have is refused when the record is read, not left for the scheduler to
    find out; the name of the Python engine is what a record has when it says nothing."""
    assert refusals(model, {**payload, "engine_backend": "fortran"}) == [("engine_backend",)]

    for backend in ("python_ref", "ns3_5g_lena"):
        kept = model.model_validate({**payload, "engine_backend": backend})

        assert kept.model_dump(mode="json")["engine_backend"] == backend
    assert model.model_validate(payload).model_dump(mode="json")["engine_backend"] == "python_ref"


def test_a_scenario_spec_is_what_it_was() -> None:
    """A venue is described by a document of its own: nothing of it was added to a scenario.

    Five fields were added since, each by addition and each left out of what a scenario writes
    while it is unset — which the first assertion holds — so that a scenario written before reads
    as it did: Data Origin's (ADR-0016) ``requires_sionna_rt``; the satellite line's five
    (ADR-0015): the constellation a scenario names, where its frame stands on Earth, what remains
    of the Carrier Doppler Shift after the terminal's compensation, what remains of the timing
    advance after it, and how often the rule of routing of a ``Regenerative Payload`` is read
    again; and the appearance line's ``load_level`` (Q37), the ``Load Level`` a preset built the
    scenario's traffic for.
    """
    restored = ScenarioSpec.model_validate(SCENARIO_BEFORE_THE_TWIN)

    assert restored.model_dump(mode="json") == SCENARIO_BEFORE_THE_TWIN
    assert restored.requires_sionna_rt is False
    assert restored.load_level is None
    assert list(ScenarioSpec.model_fields) == [
        "scenario_id",
        "version",
        "duration_s",
        "preset_refs",
        "environment",
        "node_profiles",
        "nodes",
        "logical_links",
        "traffic_flows",
        "jammers",
        "faults",
        "interference_pruning",
        "data_bindings",
        "plugin_bindings",
        "remove_ids",
        "output_level",
        "base_seed",
        "requires_sionna_rt",
        # Non-Terrestrial Networks (ADR-0015), by addition.
        "constellation_ref",
        "ground_origin",
        "doppler_residual_hz",
        # The timing of the radio interface (Release 17), by addition.
        "timing_advance_residual_s",
        # The routing over the Inter-Satellite Links of a Regenerative Payload, by addition.
        "satellite_routing_interval_s",
        # The Load Level (Q37), by addition.
        "load_level",
    ]


def test_a_scenario_requires_sionna_rt_only_when_it_says_so() -> None:
    """``requires_sionna_rt`` is false unless set, so a scenario written before the field existed
    reads as it did. Set, it says that the scenario requires Sionna RT. The schema the console and
    an external tool read shows the field with its default and asks for none of it."""
    assert ScenarioSpec.model_validate(SCENARIO_BEFORE_THE_TWIN).requires_sionna_rt is False

    requiring = ScenarioSpec.model_validate(
        {**SCENARIO_BEFORE_THE_TWIN, "requires_sionna_rt": True}
    )

    assert requiring.requires_sionna_rt is True
    # Set, the field is written; at its default it is left out, as the test above holds.
    assert requiring.model_dump(mode="json")["requires_sionna_rt"] is True
    schema = schema_of("scenario_spec.schema.json")
    assert schema["properties"]["requires_sionna_rt"] == {
        "default": False,
        "title": "Requires Sionna Rt",
        "type": "boolean",
    }
    assert "requires_sionna_rt" not in schema["required"]


def test_a_run_may_now_say_which_engine_ran_it_where_and_in_what_windows() -> None:
    """A run on the containerized engine, in a named venue, in windows of a quarter second."""
    manifest = RunManifest.model_validate(
        {
            **RUN_MANIFEST_BEFORE_THE_TWIN,
            "engine_backend": "ns3_5g_lena",
            "venue_ref": "lab@1.0.0",
            "window_ms": 250,
        }
    )

    restored = RunManifest.model_validate_json(manifest.model_dump_json())

    assert (restored.engine_backend, restored.venue_ref, restored.window_ms) == (
        "ns3_5g_lena",
        "lab@1.0.0",
        250,
    )


def test_a_job_may_now_say_which_session_and_which_edit_it_belongs_to() -> None:
    job = JobRecord.model_validate(
        {
            **JOB_RECORD_BEFORE_THE_TWIN,
            "engine_backend": "ns3_5g_lena",
            "session_id": "session-1",
            "edit_seq": 7,
        }
    )

    restored = JobRecord.model_validate_json(job.model_dump_json())

    assert (restored.engine_backend, restored.session_id, restored.edit_seq) == (
        "ns3_5g_lena",
        "session-1",
        7,
    )


def test_a_submission_may_now_ask_to_resume_a_run_from_a_checkpoint() -> None:
    request = JobSubmitRequest.model_validate(
        {
            **JOB_SUBMIT_BEFORE_THE_TWIN,
            "engine_backend": "python_ref",
            "venue_ref": "factory@2.0.0",
            "window_ms": 100,
            "checkpoint_run_id": "run-1",
            "checkpoint_time_s": 12.0,
        }
    )

    restored = JobSubmitRequest.model_validate_json(request.model_dump_json())

    assert (restored.checkpoint_run_id, restored.checkpoint_time_s) == ("run-1", 12.0)
    assert restored.venue_ref == "factory@2.0.0"


@pytest.mark.parametrize(
    ("field", "value"),
    [("window_ms", 0), ("window_ms", -100), ("checkpoint_time_s", -0.1)],
)
def test_a_submission_is_refused_a_window_of_no_time_or_a_checkpoint_before_the_start(
    field: str, value: Any
) -> None:
    """A window of zero milliseconds divides the run into nothing; a checkpoint is never taken
    before a run begins."""
    with pytest.raises(ValidationError) as refused:
        JobSubmitRequest.model_validate({**JOB_SUBMIT_BEFORE_THE_TWIN, field: value})

    assert any(item["loc"] == (field,) for item in refused.value.errors())


def test_a_run_manifest_is_refused_a_window_of_no_time() -> None:
    with pytest.raises(ValidationError) as refused:
        RunManifest.model_validate({**RUN_MANIFEST_BEFORE_THE_TWIN, "window_ms": 0})

    assert any(item["loc"] == ("window_ms",) for item in refused.value.errors())


def test_a_job_record_is_refused_an_edit_numbered_zero() -> None:
    """Edits are counted from one: the first edit of a session is edit 1, so that a job with no
    edit (``None``) is never mistaken for one."""
    with pytest.raises(ValidationError) as refused:
        JobRecord.model_validate({**JOB_RECORD_BEFORE_THE_TWIN, "edit_seq": 0})

    assert any(item["loc"] == ("edit_seq",) for item in refused.value.errors())


# --------------------------------------------------------------------------
# The new enumerations, on the wire
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("enumeration", "wire_names"),
    [
        (EngineBackendKind, ["python_ref", "ns3_5g_lena"]),
        (VenueKind, ["campus_3d", "indoor_lab", "factory", "high_speed_corridor"]),
        (
            RealtimeEventType,
            [
                "kinematics",
                "rf_measurement",
                "link_topology",
                "fault_or_jammer",
                "node_status",
            ],
        ),
        (RealtimeSourceKind, ["live_field", "replay"]),
        (RealtimeEventStatus, ["live", "stale", "future", "rejected"]),
    ],
    ids=lambda value: getattr(value, "__name__", None) or str(value),
)
def test_an_enumeration_carries_the_names_the_wire_uses(
    enumeration: type[Any], wire_names: list[str]
) -> None:
    """These are what a telemetry collector sends and what the console reads back: a name
    changed here is a collector that stops being understood."""
    assert [member.value for member in enumeration] == wire_names


def test_an_archive_curve_is_a_kind_of_collected_data_the_exported_schema_accepts() -> None:
    """A curve archived from an earlier ns-3 run or a field trial is imported as a Collected
    Data Asset of its own kind."""
    asset = {
        "asset_id": "archive-1",
        "version": "1.0.0",
        "kind": "archive_curve",
        "uri": "objects/assets/archive-1.parquet",
        "sha256": SHA,
    }

    jsonschema.validate(instance=asset, schema=schema_of("collected_data_asset.schema.json"))
    assert CollectedDataAsset.model_validate(asset).kind is DataAssetKind.ARCHIVE_CURVE


def test_an_algorithm_benchmark_is_a_kind_of_plugin_the_exported_schema_accepts() -> None:
    """An algorithm offered to the comparison page is registered as a plugin of its own kind."""
    manifest = {
        "plugin_id": "plugins_examples.vi_rt",
        "version": "1.0.0",
        "kind": "algorithm_benchmark",
        "entrypoint": "plugins_examples.twin_algorithms:ViRt",
        "dependencies_lock_hash": SHA,
    }

    jsonschema.validate(instance=manifest, schema=schema_of("plugin_manifest.schema.json"))
    assert PluginManifest.model_validate(manifest).kind is PluginKind.ALGORITHM_BENCHMARK


# --------------------------------------------------------------------------
# The two errors the twin answers with
# --------------------------------------------------------------------------


def test_refusing_to_change_the_live_site_is_a_forbidden_answer_of_its_own_code() -> None:
    error = SiteBoundaryLockedError(
        "node 'rru-live-1' belongs to the Live Site and cannot be changed",
        details={"node_id": "rru-live-1", "field": "tx_power_dbm"},
    )

    assert isinstance(error, ForbiddenError)
    assert error.error_code == "SITE_BOUNDARY_LOCKED"
    assert error.http_status == 403
    assert error.to_dict() == {
        "error_code": "SITE_BOUNDARY_LOCKED",
        "message": "node 'rru-live-1' belongs to the Live Site and cannot be changed",
        "details": {"node_id": "rru-live-1", "field": "tx_power_dbm"},
    }


def test_an_engine_that_cannot_be_run_is_a_server_error_of_its_own_code() -> None:
    error = EngineUnavailableError(
        "engine 'ns3_5g_lena' cannot be run on this host: docker_image_not_found",
        details={"engine_backend": "ns3_5g_lena", "reason": "docker_image_not_found"},
    )

    assert isinstance(error, EngineExecutionError)
    assert error.error_code == "ENGINE_UNAVAILABLE"
    assert error.http_status == 503
    assert error.to_dict() == {
        "error_code": "ENGINE_UNAVAILABLE",
        "message": "engine 'ns3_5g_lena' cannot be run on this host: docker_image_not_found",
        "details": {"engine_backend": "ns3_5g_lena", "reason": "docker_image_not_found"},
    }


def test_the_errors_the_twin_adds_leave_their_parents_codes_as_they_were() -> None:
    """A refusal that is not about the Live Site is still ``FORBIDDEN``; an engine that ran and
    failed is still ``ENGINE_EXECUTION_ERROR``."""
    assert (ForbiddenError("x").error_code, ForbiddenError("x").http_status) == ("FORBIDDEN", 403)
    assert (EngineExecutionError("x").error_code, EngineExecutionError("x").http_status) == (
        "ENGINE_EXECUTION_ERROR",
        500,
    )


@pytest.mark.parametrize(
    "error",
    [
        SiteBoundaryLockedError("locked", details={"node_id": "rru-live-1"}),
        EngineUnavailableError("no engine", details={"engine_backend": "ns3_5g_lena"}),
    ],
    ids=lambda error: type(error).__name__,
)
def test_the_twin_errors_survive_as_an_envelope_and_come_back_as_themselves(
    error: WsimError,
) -> None:
    """A failure is stored and sent as an ``ErrorEnvelope``; whoever reads the record later gets
    the typed error back, so a client that sees only the record can still tell the two apart."""
    envelope = envelope_of(error)

    restored = error_from_envelope(envelope)

    assert type(restored) is type(error)
    assert restored.to_dict() == error.to_dict()


# --------------------------------------------------------------------------
# The store: seven more tables, each enforcing what belongs to what
# --------------------------------------------------------------------------

#: Every table of the store's schema: the twelve it had, and the eight the Digital Twin adds.
STORE_TABLES = [
    "assets",
    "presets",
    "plugins",
    "materialization_cache",
    "build_plans",
    "experiments",
    "runs",
    "jobs",
    "users",
    "access_tokens",
    "sessions",
    "audit_records",
    "venues",
    "twin_sessions",
    "twin_scene_bundles",
    "twin_snapshots",
    "realtime_streams",
    "realtime_pollers",
    "terminology_profiles",
    "job_stage_events",
]


def store_schema(conn: sqlite3.Connection) -> None:
    """Apply the store's schema file to ``conn`` as the store does when it opens a database."""
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(DB_SCHEMA_PATH.read_text(encoding="utf-8"))


def tables_of(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    # sqlite_sequence is SQLite's own, kept for the tables that count their records.
    return {row[0] for row in rows} - {"sqlite_sequence"}


def test_the_store_schema_creates_its_twenty_tables() -> None:
    conn = sqlite3.connect(":memory:")

    store_schema(conn)

    assert tables_of(conn) == set(STORE_TABLES)


def test_the_store_schema_applied_again_leaves_the_store_as_it_was() -> None:
    """The store applies the schema file every time it opens a database, so a second application
    must create nothing twice and fail on nothing."""
    conn = sqlite3.connect(":memory:")
    store_schema(conn)

    store_schema(conn)
    store_schema(conn)

    assert tables_of(conn) == set(STORE_TABLES)
    indexes = [
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
    ]
    assert len(indexes) == len(set(indexes))


TWIN_TABLES = [
    "venues",
    "twin_sessions",
    "twin_scene_bundles",
    "twin_snapshots",
    "realtime_streams",
    "realtime_pollers",
    "terminology_profiles",
    "job_stage_events",
]


def columns_an_index_starts_with(conn: sqlite3.Connection, table: str) -> set[str]:
    names = [row[1] for row in conn.execute(f"PRAGMA index_list({table})").fetchall()]
    leading = [conn.execute(f"PRAGMA index_info({name})").fetchone() for name in names]
    return {row[2] for row in leading if row is not None}


@pytest.mark.parametrize("table", TWIN_TABLES)
def test_a_foreign_key_of_a_new_table_is_followed_through_an_index(table: str) -> None:
    """Every read of a session's snapshots, a job's call records or a stream's pollers follows a
    foreign key: without an index that starts with that column, each is a scan of the whole
    table. The schema file declares its foreign keys to SQLite, and SQLite reports its indexes,
    so the two are compared here as the database itself states them."""
    conn = sqlite3.connect(":memory:")
    store_schema(conn)

    foreign_keys = {
        row[3]
        for row in conn.execute(f"PRAGMA foreign_key_list({table})").fetchall()
        if row[1] == 0  # the first column of a key of several columns
    }
    followed = columns_an_index_starts_with(conn, table)

    assert foreign_keys, f"{table} declares no foreign key"
    assert foreign_keys <= followed, table


def test_a_venue_belongs_to_a_registered_user_or_to_the_platform() -> None:
    """A venue with no owner is one the platform ships; one uploaded through the console belongs
    to the user who uploaded it, who must exist."""
    conn = sqlite3.connect(":memory:")
    store_schema(conn)
    conn.execute("INSERT INTO users (user_id, username, password_hash) VALUES ('u1', 'alice', 'h')")

    def save_venue(owner: str | None, digest: str) -> None:
        conn.execute(
            "INSERT INTO venues (venue_id, version, kind, name, sha256, venue_json, owner_user_id)"
            " VALUES ('lab', '1.0.0', 'indoor_lab', 'Laboratory', ?, '{}', ?)",
            (digest, owner),
        )

    save_venue("u1", "a" * 64)
    with pytest.raises(sqlite3.IntegrityError):
        save_venue("missing-user", "b" * 64)


def test_a_venue_is_kept_once_per_version_and_once_per_content() -> None:
    conn = sqlite3.connect(":memory:")
    store_schema(conn)

    def save_venue(version: str, digest: str) -> None:
        conn.execute(
            "INSERT INTO venues (venue_id, version, kind, name, sha256, venue_json)"
            " VALUES ('campus', ?, 'campus_3d', 'Campus', ?, '{}')",
            (version, digest),
        )

    save_venue("1.0.0", "a" * 64)
    save_venue("2.0.0", "b" * 64)  # a new version of the same venue
    with pytest.raises(sqlite3.IntegrityError):
        save_venue("2.0.0", "c" * 64)  # the same version again
    with pytest.raises(sqlite3.IntegrityError):
        save_venue("3.0.0", "a" * 64)  # a version whose content is that of another


def test_a_session_is_held_in_a_version_of_a_venue_that_is_stored() -> None:
    conn = sqlite3.connect(":memory:")
    store_schema(conn)
    conn.execute(
        "INSERT INTO venues (venue_id, version, kind, name, sha256, venue_json)"
        " VALUES ('lab', '1.0.0', 'indoor_lab', 'Laboratory', ?, '{}')",
        ("a" * 64,),
    )

    def save_session(session_id: str, venue_version: str) -> None:
        conn.execute(
            "INSERT INTO twin_sessions (session_id, venue_id, venue_version, scenario_id,"
            " scene_json) VALUES (?, 'lab', ?, 'smoke-64', '{}')",
            (session_id, venue_version),
        )

    save_session("session-1", "1.0.0")
    with pytest.raises(sqlite3.IntegrityError):
        save_session("session-2", "9.9.9")  # no such version of the venue


def test_a_snapshot_belongs_to_a_session_and_may_name_a_run() -> None:
    """A snapshot is saved from a session, so it cannot outlive one; it may also point at the run
    that was playing, which must be a run the store holds."""
    conn = sqlite3.connect(":memory:")
    store_schema(conn)
    conn.execute(
        "INSERT INTO venues (venue_id, version, kind, name, sha256, venue_json)"
        " VALUES ('lab', '1.0.0', 'indoor_lab', 'Laboratory', ?, '{}')",
        ("a" * 64,),
    )
    conn.execute(
        "INSERT INTO build_plans (build_plan_digest, scenario_id, scenario_digest,"
        " engine_cap_api, confidence_level, plan_json)"
        " VALUES (?, 'smoke-64', ?, '1.0.0', 'model_assumption', '{}')",
        ("b" * 64, "c" * 64),
    )
    conn.execute(
        "INSERT INTO runs (run_id, build_plan_digest, cpu_arch, replay_mode, status,"
        " termination_reason, confidence_level, manifest_json)"
        " VALUES ('run-1', ?, 'darwin/arm64', 'live_reexec', 'succeeded', 'completed',"
        " 'model_assumption', '{}')",
        ("b" * 64,),
    )

    def save_snapshot(session_id: str, run_id: str | None) -> None:
        conn.execute(
            "INSERT INTO twin_snapshots (snapshot_id, session_id, run_id, name, sim_time_s,"
            " state_json) VALUES ('snap', ?, ?, 'halfway', 30.0, '{}')",
            (session_id, run_id),
        )

    with pytest.raises(sqlite3.IntegrityError):
        save_snapshot("missing-session", None)
    conn.execute(
        "INSERT INTO twin_sessions (session_id, venue_id, venue_version, scenario_id, scene_json)"
        " VALUES ('session-1', 'lab', '1.0.0', 'smoke-64', '{}')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        save_snapshot("session-1", "missing-run")
    save_snapshot("session-1", None)  # before the first run there is no run to name
    conn.execute("DELETE FROM twin_snapshots")
    save_snapshot("session-1", "run-1")


def test_a_poller_fetches_events_for_a_stream_that_is_configured() -> None:
    conn = sqlite3.connect(":memory:")
    store_schema(conn)

    def save_poller(poller_id: str, stream_id: str) -> None:
        conn.execute(
            "INSERT INTO realtime_pollers (poller_id, stream_id, target_url, poll_interval_ms,"
            " timeout_ms) VALUES (?, ?, 'https://collector.example/events', 1000.0, 2000)",
            (poller_id, stream_id),
        )

    with pytest.raises(sqlite3.IntegrityError):
        save_poller("poller-1", "missing-stream")
    conn.execute(
        "INSERT INTO realtime_streams (stream_id, source_kind, config_json)"
        " VALUES ('site-lab-01', 'live_field', '{}')"
    )
    save_poller("poller-1", "site-lab-01")


def test_a_stream_and_a_terminology_profile_belong_to_a_registered_user_or_to_the_platform() -> (
    None
):
    conn = sqlite3.connect(":memory:")
    store_schema(conn)

    def save_stream(owner: str | None) -> None:
        conn.execute(
            "INSERT INTO realtime_streams (stream_id, source_kind, config_json, owner_user_id)"
            " VALUES ('site-lab-01', 'live_field', '{}', ?)",
            (owner,),
        )

    def save_profile(owner: str | None) -> None:
        conn.execute(
            "INSERT INTO terminology_profiles (profile_id, version, name, sha256, profile_json,"
            " owner_user_id) VALUES ('lab', '1.0.0', 'Laboratory', ?, '{}', ?)",
            ("a" * 64, owner),
        )

    save_stream(None)  # a stream of a venue the platform ships
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE realtime_streams SET owner_user_id = 'missing-user'")
    with pytest.raises(sqlite3.IntegrityError):
        save_profile("missing-user")
    save_profile(None)
    with pytest.raises(sqlite3.IntegrityError):
        # A profile is kept once per version: the same version is not stored twice.
        conn.execute(
            "INSERT INTO terminology_profiles (profile_id, version, name, sha256, profile_json)"
            " VALUES ('lab', '1.0.0', 'Laboratory', ?, '{}')",
            ("b" * 64,),
        )


def test_a_job_call_record_belongs_to_a_job_and_may_name_its_run() -> None:
    """The pipeline page lists a job's calls by its job; a call cannot be recorded of a job that
    was never accepted."""
    conn = sqlite3.connect(":memory:")
    store_schema(conn)

    def save_event(job_id: str, run_id: str | None) -> None:
        conn.execute(
            "INSERT INTO job_stage_events (job_id, run_id, stage, status, started_at)"
            " VALUES (?, ?, 'engine_run', 'started', '2026-12-25T10:30:00.000Z')",
            (job_id, run_id),
        )

    with pytest.raises(sqlite3.IntegrityError):
        save_event("missing-job", None)
    conn.execute(
        "INSERT INTO jobs (job_id, idempotency_key, job_kind, status)"
        " VALUES ('job-1', 'idem-1', 'single_run', 'running')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        save_event("job-1", "missing-run")
    save_event("job-1", None)
    save_event("job-1", None)  # a stage may be called more than once, as a retry is
    assert conn.execute("SELECT count(*) FROM job_stage_events").fetchone()[0] == 2


# --------------------------------------------------------------------------
# Samples: one of every model, as the twin of a laboratory would hold them
# --------------------------------------------------------------------------


def radio() -> RadioInterfaceSpec:
    return RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=ModelSpecRef(type="ant.isotropic.v1", version="1.0.0"),
        protocol_stack=ModelSpecRef(type="mac.tdma.v1", version="1.0.0"),
    )


def profile(profile_id: str, role: NodeRole) -> NodeProfile:
    return NodeProfile(
        profile_id=profile_id,
        role=role,
        mobility=ModelSpecRef(type="mob.static.v1", version="1.0.0"),
        interfaces=(radio(),),
    )


def node(node_id: str, profile_id: str, *position: float) -> HeterogeneousNodeSpec:
    """A node of one profile at ``(x, y, z)`` metres."""
    x, y, z = position
    return HeterogeneousNodeSpec(
        node_id=node_id,
        profile_id=profile_id,
        position_m=(x, y, z),
        metadata={"profile": profile_id},
    )


def laboratory_scenario() -> ScenarioSpec:
    """The laboratory's network: two live RRUs, one the site has not, a robot dog and an AGV."""
    return ScenarioSpec(
        scenario_id="laboratory",
        duration_s=60.0,
        environment=EnvironmentSpec(
            propagation=ModelSpecRef(type="prop.log_distance.v1", version="1.0.0")
        ),
        node_profiles={
            "station": profile("station", NodeRole.GATEWAY),
            "terminal": profile("terminal", NodeRole.TERMINAL),
        },
        nodes={
            "rru-live-1": node("rru-live-1", "station", 1.0, 6.0, 2.8),
            "rru-live-2": node("rru-live-2", "station", 16.8, 6.0, 2.8),
            "rru-3": node("rru-3", "station", 9.0, 0.5, 2.8),
            "dog-01": node("dog-01", "terminal", 8.25, 3.4, 0.5),
            "agv-01": node("agv-01", "terminal", 14.0, 2.0, 0.3),
        },
    )


def sample_venue() -> TwinVenue:
    """The laboratory: 17.85 m by 6.90 m, with two live RRUs whose partition is the site's own."""
    return TwinVenue(
        venue_id="lab",
        version="1.0.0",
        name="Laboratory",
        kind=VenueKind.INDOOR_LAB,
        seed=7,
        description="17.85 m by 6.90 m",
        bounds_m=(0.0, 17.85, 0.0, 6.90, 0.0, 3.2),
        coordinate_system=VenueCoordinateSystem(
            basemap_uri="objects/venues/lab-basemap.png",
            basemap_sha256=SHA,
            origin_note="The corner by the door is (0, 0).",
        ),
        obstacles=(
            VenueObstacle(
                obstacle_id="rack-1",
                name="Equipment rack",
                shape="box",
                position_m=(4.0, 3.0, 1.0),
                size_m=(0.6, 1.0, 2.0),
                material="metal",
                attenuation_db=12.0,
            ),
            VenueObstacle(
                obstacle_id="partition",
                name="Partition",
                shape="polygon",
                position_m=(9.0, 3.45, 1.25),
                size_m=(0.2, 6.9, 2.5),
                footprint_m=((8.9, 0.0), (9.1, 0.0), (9.1, 6.9), (8.9, 6.9)),
                editable=False,
                site_locked=True,
            ),
            VenueObstacle(
                obstacle_id="pillar",
                shape="cylinder",
                position_m=(14.0, 5.0, 1.6),
                size_m=(0.5, 0.5, 3.2),
            ),
        ),
        scenery=(
            VenueSceneryItem(
                scenery_id="walk-1",
                kind="road",
                name="Test 1 walk",
                points_m=((1.0, 1.0), (8.0, 1.0), (16.0, 5.0)),
                attributes={"colour": "#4477aa", "width_m": "0.2"},
            ),
            VenueSceneryItem(
                scenery_id="tree-1", kind="tree", position_m=(3.0, 6.0, 0.0), size_m=(1.0, 1.0, 2.0)
            ),
        ),
        gltf_assets=(
            GltfAssetRef(
                asset_sha256=SHA,
                uri="objects/venues/dog.glb",
                transform=VenueTransform(
                    position_m=(2.0, 2.0, 0.0), rotation_deg=(0.0, 0.0, 90.0), scale=0.9
                ),
            ),
        ),
        routes=(
            VenueRoute(
                route_id="patrol",
                name="AGV patrol",
                waypoints_m=((1.0, 1.0, 0.0), (16.0, 1.0, 0.0), (16.0, 5.5, 0.0)),
                closed_loop=True,
                default_speed_mps=1.2,
            ),
        ),
        site_boundary=SiteBoundaryConfig(
            has_live_site=True,
            locked_node_ids=("rru-live-1", "rru-live-2"),
            locked_obstacle_ids=("partition",),
            boundary_statement=(
                "The two live RRUs and the partition are the site's own: they are read and"
                " never changed."
            ),
            factory_default_snapshot_sha256=SHA,
        ),
        precomputed_fields=(
            PrecomputedFieldRef(
                field_id="rt-2g4",
                name="Ray-traced field at 2.4 GHz",
                kind="ray_field",
                method="sionna_rt",
                center_freq_hz=2.4e9,
                uri="objects/venues/lab-rt-2g4.parquet",
                artifact_sha256=SHA,
            ),
            PrecomputedFieldRef(
                field_id="walk-1",
                name="Measured walk 1",
                kind="measured_walk",
                uri="objects/assets/walk-1.parquet",
                artifact_sha256=SHA,
                source_note="Test 1 of the laboratory campaign",
            ),
        ),
    )


def sample_scene() -> TwinSceneBundle:
    """The laboratory as an experiment: its venue, its network and its script. The boundary of
    its Live Site stays where it lives, in the venue."""
    return TwinSceneBundle(
        bundle_id="lab-patrol",
        name="Laboratory: AGV patrol",
        venue=TwinVenueRef(venue_id="lab", version="1.0.0", sha256=SHA),
        scenario=laboratory_scenario(),
        timeline_actions=(
            TimelineAction(
                action_id="move-1",
                kind="move",
                at_s=5.0,
                target_id="dog-01",
                params={"route_id": "patrol"},
            ),
            TimelineAction(
                action_id="off-1",
                kind="station_switch",
                at_s=20.0,
                target_id="rru-3",
                params={"on": False},
            ),
            TimelineAction(
                action_id="jam-1",
                kind="interference",
                at_s=30.0,
                target_id="agv-01",
                params={"tx_power_dbm": 30.0, "bandwidth_hz": 20e6},
            ),
        ),
        binding_map=BindingMap(
            raw_to_node_id={"dog-01": "dog-01", "AGV_7": "agv-01"},
            raw_to_interface_id={"rf0": "rf0"},
            raw_time_origin_iso="2026-12-25T10:30:00.000Z",
        ),
    )


def sample_snapshot() -> TwinSnapshot:
    return TwinSnapshot(
        snapshot_id="snap-1",
        name="Halfway through the patrol",
        session_id="session-1",
        run_id="run-1",
        sim_time_s=30.0,
        state={"camera": {"azimuth_deg": 45.0, "distance_m": 24.0}, "selected": "dog-01"},
    )


def sample_frame() -> PlaybackFrame:
    """One window of the laboratory's run: two stations up, the dog behind the partition."""
    return PlaybackFrame(
        window_index=120,
        start_s=12.0,
        stop_s=12.1,
        stations=(
            StationWindowSample(
                node_id="rru-live-1",
                attached_terminals=1,
                downlink_throughput_mbps=18.5,
                uplink_throughput_mbps=4.25,
                prb_utilization=0.62,
                load=0.4,
            ),
            StationWindowSample(node_id="rru-3", online=False),
        ),
        terminals=(
            TerminalWindowSample(
                node_id="dog-01",
                position_m=(8.25, 3.4, 0.5),
                serving_node_id="rru-live-1",
                rsrp_dbm=-71.5,
                sinr_db=12.0,
                effective_throughput_mbps=4.1,
                queue_depth=3,
                retransmissions=1,
                mean_latency_ms=8.2,
                occluded=True,
                occluding_obstacle_ids=("partition",),
                prb_used=6,
            ),
            TerminalWindowSample(node_id="agv-01", position_m=(14.0, 2.0, 0.3)),
        ),
        handovers=(
            HandoverEventRecord(
                sim_time_s=12.04,
                node_id="agv-01",
                previous_station_id="rru-3",
                target_station_id="rru-live-2",
                reason="a3",
            ),
        ),
    )


def sample_algorithm_result() -> AlgorithmBenchmarkResult:
    """VI-RT over 301 frames, as the demo script computes it, next to what was measured."""
    return AlgorithmBenchmarkResult(
        algorithm_id="vi-rt",
        algorithm_version="1.0.0",
        provenance="Reference implementation of the demonstration script",
        metrics={
            "mean_ms_per_frame": AlgorithmMetric(value=4.2, origin="measured", unit="ms"),
            "missed_paths_pct": AlgorithmMetric(value=1.3, origin="modelled", unit="%"),
        },
        curves={
            "vi_rt": AlgorithmCurve(values=(4.0, 4.1, 4.5, 4.2), origin="measured", unit="ms"),
            "sionna_full": AlgorithmCurve(
                values=(41.0, 40.2, 39.8, 40.5), origin="archived", unit="ms"
            ),
        },
        pipeline=(
            AlgorithmPipelineStep(
                step_id="solve",
                index=0,
                label="Incremental solve",
                input_sha256=SHA,
                output_sha256=SHA,
                elapsed_ms=3.1,
            ),
            AlgorithmPipelineStep(
                step_id="verify",
                index=1,
                label="Verify",
                input_sha256=SHA,
                output_sha256=SHA,
                elapsed_ms=1.1,
            ),
        ),
        params={"max_bounces": 3},
        input=AlgorithmBenchmarkInput(run_id="run-1", seed=42),
        elapsed_ms=1264.2,
    )


def samples() -> tuple[BaseModel, ...]:
    """One instance of every model the Digital Twin adds, nested ones included."""
    venue, scene, frame = sample_venue(), sample_scene(), sample_frame()
    grid = CoverageGridSpec(bounds_m=(0.0, 17.85, 0.0, 6.9), step_m=0.25, height_m=1.5)
    candidate = StationCombinationCandidate(
        station_ids=("rru-live-1", "rru-live-2"),
        coverage_ratio=0.98,
        mean_effective_throughput_mbps=4.2,
        mean_rsrp_dbm=-72.5,
        score=0.93,
    )
    stream = RealtimeStreamConfig(stream_id="site-lab-01", binding_map=scene.binding_map)
    poller = RealtimePollerConfig(
        poller_id="poller-1",
        stream_id="site-lab-01",
        url="https://collector.example/events",
        headers={"Authorization": "Bearer not-shown", "X-Stream": "site-lab-01"},
    )
    algorithm = AlgorithmSummary(
        plugin_id="plugins_examples.vi_rt",
        plugin_version="1.0.0",
        algorithm_id="vi-rt",
        name="VI-RT",
        provenance="Reference implementation of the demonstration script",
        param_schema={"max_bounces": {"type": "integer", "minimum": 1, "maximum": 8}},
        metric_names=("mean_ms_per_frame", "missed_paths_pct"),
    )
    return (
        venue,
        scene,
        sample_snapshot(),
        PlaybackMeta(
            run_id="run-1",
            scenario_id="laboratory",
            duration_s=60.0,
            frame_count=600,
            confidence_level=ConfidenceLevel.HYBRID_CALIBRATED,
            nodes=(
                PlaybackNodeInfo(
                    node_id="rru-live-1", role=NodeRole.GATEWAY, position_m=(1.0, 6.0, 2.8)
                ),
                PlaybackNodeInfo(
                    node_id="dog-01",
                    role=NodeRole.TERMINAL,
                    terminal_type="robot_dog",
                    position_m=(8.25, 3.4, 0.5),
                    serving_node_id="rru-live-1",
                ),
            ),
            events=(PlaybackEventMarker(sim_time_s=12.04, kind="handover", node_id="agv-01"),),
        ),
        PlaybackFramesPage(
            run_id="run-1",
            from_idx=100,
            limit=50,
            total_frames=600,
            frames=(frame,),
            next_from_idx=101,
        ),
        PlaybackDetailResponse(
            run_id="run-1",
            window_idx=120,
            node_id="dog-01",
            prb_allocations=(
                PrbAllocationEntry(
                    slot_index=0,
                    node_id="dog-01",
                    link_direction="uplink",
                    start_prb=0,
                    prb_count=6,
                ),
                PrbAllocationEntry(
                    slot_index=1,
                    node_id="dog-01",
                    link_direction="downlink",
                    start_prb=12,
                    prb_count=4,
                ),
            ),
            packets=(
                PacketEventRecord(
                    sim_time_s=12.05,
                    lineage=PacketLineage(
                        flow_id="f0",
                        flow_packet_id="p1",
                        hop_id=0,
                        transmission_id="t1",
                        attempt_id=1,
                    ),
                    src_node_id="dog-01",
                    src_interface_id="rf0",
                    dst_node_id="rru-live-1",
                    dst_interface_id="rf0",
                    delivered_hop=True,
                    delivered_e2e=False,
                    rx_power_dbm=-71.5,
                    effective_sinr_db=12.0,
                ),
            ),
        ),
        CoverageFieldResponse(
            field_id="rt-2g4",
            venue_id="lab",
            venue_version="1.0.0",
            grid=grid,
            source="sionna_rt",
            values=((-85.5, -84.0, -83.2), (-80.1, -79.8, -79.9)),
            confidence_level=ConfidenceLevel.MODEL_ASSUMPTION,
            artifact_sha256=SHA,
        ),
        CoverageDeltaResponse(
            baseline_field_id="rt-2g4",
            field_id="rt-2g4-on-3",
            grid=grid,
            delta_db=((0.0, 0.2, 0.4), (3.1, 6.0, 5.2)),
            mean_delta_db=2.48,
            min_delta_db=0.0,
            max_delta_db=6.0,
        ),
        BiasRegressionRequest(
            venue_id="lab", field_id="rt-2g4", asset_id="walk-1", asset_version="1.0.0"
        ),
        BiasRegressionResponse(
            field_id="rt-2g4",
            sample_count=63,
            intercept_db=-4.2,
            slope=0.97,
            r_squared=0.91,
            mae_db=2.3,
            rmse_db=3.1,
            corrected_field_id="rt-2g4-cal",
            confidence_level=ConfidenceLevel.HYBRID_CALIBRATED,
        ),
        StationRecommendationRequest(session_id="session-1", candidate_station_ids=("rru-3",)),
        StationRecommendationResponse(
            candidates=(candidate,), recommended=candidate, combinations_evaluated=2
        ),
        CorrelationAnalysisResponse(
            run_id="run-1",
            baseline_run_id="run-0",
            node_id="dog-01",
            window_idx=120,
            metric="effective_throughput_mbps",
            factors=(
                CorrelationFactor(
                    kind="occlusion",
                    correlation=-0.86,
                    contribution=0.71,
                    node_id="dog-01",
                    explanation="The partition came between the dog and rru-3 at 12.0 s",
                ),
                CorrelationFactor(kind="handover", correlation=0.12, contribution=0.04),
            ),
            primary_factor="occlusion",
            summary="The dog's throughput fell when the partition cut it off from rru-3.",
        ),
        sample_algorithm_result(),
        algorithm,
        TerminologyProfile(
            profile_id="lab",
            version="1.0.0",
            name="Laboratory workbench",
            description="The words the laboratory's researchers use",
            aliases={"Terminal Node": ("机器狗", "AGV", "UE"), "User": ("登录操作员",)},
        ),
        TwinLiveEditRequest(
            session_id="session-1",
            edit_seq=7,
            base_run_id="run-1",
            edit_time_s=12.0,
            delta_patch=(
                LiveEditPatch(
                    target_kind="obstacle",
                    target_id="partition",
                    field="size_m",
                    value=[0.2, 6.9, 3.0],
                ),
                LiveEditPatch(target_kind="node", target_id="rru-3", field="online", value=False),
            ),
        ),
        TwinLiveEditEstimateResponse(
            session_id="session-1",
            edit_seq=7,
            job_id="job-8",
            superseded_job_ids=("job-6", "job-7"),
            resumed_from_s=11.0,
            estimate={"dog-01": {"effective_throughput_mbps": 2.9}},
        ),
        TwinRecomputeResponse(
            session_id="session-1",
            edit_seq=7,
            job_id="job-8",
            status=JobStatus.SUCCEEDED,
            run_id="run-2",
            base_run_id="run-1",
            resumed_from_s=11.0,
        ),
        JobStageEvent(
            event_id=41,
            job_id="job-8",
            run_id="run-2",
            trace_id="trace-8",
            stage="engine_run",
            status="succeeded",
            api_path="POST /api/v1/twin/sessions/session-1/recompute",
            started_at="2026-12-25T10:30:00.100Z",
            finished_at="2026-12-25T10:30:04.360Z",
            elapsed_ms=4260.0,
            request_summary={"engine_backend": "python_ref"},
            response_summary={"run_id": "run-2"},
        ),
        SchedulerControlPatch(max_job_workers=4),
        SchedulerControlStatus(
            max_job_workers=4,
            jobs_pending=3,
            jobs_running=4,
            gpu_worker_slots=1,
            gpu_slots_in_use=0,
        ),
        EngineBackendStatus(
            backend=EngineBackendKind.NS3_5G_LENA, available=False, reason="docker_image_not_found"
        ),
        # The gateway's requests and answers
        TwinVenueUpsertRequest(venue=venue),
        TwinVenueResponse(
            venue=venue, sha256=SHA, owner_user_id="u1", created_at="2026-12-25T10:00:00.000Z"
        ),
        TwinVenueSummary(
            venue_id="lab",
            version="1.0.0",
            name="Laboratory",
            kind=VenueKind.INDOOR_LAB,
            sha256=SHA,
            created_at="2026-12-25T10:00:00.000Z",
        ),
        TwinVenueListResponse(venues=[]),
        TwinSceneBundleSaveRequest(bundle=scene),
        TwinSceneBundleResponse(bundle=scene, sha256=SHA, created_at="2026-12-25T10:00:00.000Z"),
        TwinSceneBundleSummary(
            bundle_id="lab-patrol",
            name="Laboratory: AGV patrol",
            venue_id="lab",
            venue_version="1.0.0",
            sha256=SHA,
            created_at="2026-12-25T10:00:00.000Z",
        ),
        TwinSceneBundleListResponse(bundles=[]),
        TwinSessionCreateRequest(bundle=scene),
        TwinSessionResponse(
            session_id="session-1",
            engine_backend=EngineBackendKind.PYTHON_REF,
            window_ms=100,
            venue=scene.venue,
            latest_edit_seq=7,
            base_run_id="run-1",
            created_at="2026-12-25T10:00:00.000Z",
            updated_at="2026-12-25T10:30:04.360Z",
        ),
        TwinSnapshotCreateRequest(
            session_id="session-1",
            name="Halfway through the patrol",
            run_id="run-1",
            sim_time_s=30.0,
        ),
        TwinSnapshotResponse(snapshot=sample_snapshot(), created_at="2026-12-25T10:31:00.000Z"),
        TwinSnapshotListResponse(snapshots=[]),
        CoverageRecomputeRequest(venue_id="lab", grid=grid),
        AlgorithmBenchmarkRunRequest(
            algorithm_id="vi-rt",
            input=AlgorithmBenchmarkInput(run_id="run-1"),
            params={"max_bounces": 3},
        ),
        AlgorithmBenchmarkRunResponse(result=sample_algorithm_result()),
        AlgorithmListResponse(algorithms=[algorithm]),
        AlgorithmCompareResponse(results=[sample_algorithm_result()]),
        RealtimeStreamUpsertRequest(config=stream),
        RealtimeStreamResponse(
            config=stream,
            created_at="2026-12-25T10:00:00.000Z",
            updated_at="2026-12-25T10:00:00.000Z",
        ),
        RealtimeStreamListResponse(streams=[]),
        RealtimePollerCreateRequest(config=poller),
        RealtimePollerResponse(
            poller_id="poller-1",
            stream_id="site-lab-01",
            url="https://collector.example/events",
            poll_interval_ms=1000.0,
            timeout_ms=2000,
            header_names=["Authorization", "X-Stream"],
            created_at="2026-12-25T10:00:00.000Z",
            updated_at="2026-12-25T10:00:00.000Z",
        ),
        RealtimePollerListResponse(pollers=[]),
        TerminologyProfileUpsertRequest(
            profile=TerminologyProfile(
                profile_id="lab",
                version="1.0.0",
                name="Laboratory workbench",
                aliases={"User": ("登录操作员",)},
            )
        ),
        TerminologyProfileResponse(
            profile=TerminologyProfile(
                profile_id="lab", version="1.0.0", name="Laboratory workbench"
            ),
            sha256=SHA,
            created_at="2026-12-25T10:00:00.000Z",
        ),
        TerminologyProfileListResponse(profiles=[]),
        EngineBackendListResponse(
            backends=[EngineBackendStatus(backend=EngineBackendKind.PYTHON_REF, available=True)]
        ),
        # Realtime
        RealtimeEventBatch(
            stream_id="site-lab-01",
            events=(
                RealtimeEvent(
                    event_id="evt-000182",
                    seq=182,
                    timestamp_utc="2026-12-25T10:30:00.100Z",
                    object_id="dog-01",
                    interface_id="rf0",
                    event_type=RealtimeEventType.KINEMATICS,
                    payload={"position_m": [8.25, 3.4, 0.5]},
                ),
                RealtimeEvent(
                    event_id="evt-000183",
                    seq=183,
                    timestamp_utc="2026-12-25T10:30:00.100Z",
                    object_id="rru-live-1",
                    event_type=RealtimeEventType.RF_MEASUREMENT,
                    payload={"rsrp_dbm": -71.5},
                ),
            ),
        ),
        RealtimeIngestResult(stream_id="site-lab-01", received=2, live=1, future=1, rejections=()),
        RejectedRealtimeEvent(
            index=3,
            event_id="evt-000185",
            object_id="dog-99",
            reason="unknown_object",
            message="No Binding Map entry takes 'dog-99' to a node",
        ),
        stream,
        poller,
        RealtimeEntityState(
            node_id="dog-01",
            stream_id="site-lab-01",
            status=RealtimeEventStatus.LIVE,
            last_seq=182,
            last_event_timestamp_utc="2026-12-25T10:30:00.100Z",
            last_ingested_at_utc="2026-12-25T10:30:00.112Z",
            position_m=(8.25, 3.4, 0.5),
            velocity_mps=(1.2, 0.0, 0.0),
            payloads={"kinematics": {"position_m": [8.25, 3.4, 0.5]}},
        ),
        RealtimeStreamSnapshot(
            stream_id="site-lab-01",
            source_kind=RealtimeSourceKind.LIVE_FIELD,
            received=5,
            live=3,
            stale=1,
            rejected=1,
            last_event_timestamp_utc="2026-12-25T10:30:00.100Z",
        ),
    )


def models_among(*roots: BaseModel) -> dict[type[BaseModel], BaseModel]:
    """One sample of every model class reachable from ``roots`` through their fields."""
    found: dict[type[BaseModel], BaseModel] = {}

    def visit(value: Any) -> None:
        if isinstance(value, BaseModel):
            found.setdefault(type(value), value)
            for field in value.__dict__.values():
                visit(field)
        elif isinstance(value, dict):
            for item in value.values():
                visit(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                visit(item)

    for root in roots:
        visit(root)
    return found


COVERED = models_among(*samples())
COVERED_CLASSES = sorted(COVERED, key=lambda cls: cls.__name__)


def test_every_model_the_twin_contracts_define_is_written_out_above() -> None:
    """The tests below run over the samples: a model with no sample here would be tested
    nowhere, so the two modules may define nothing that the samples do not hold. The samples
    also reach the models a scene is built from, which were frozen before the twin."""
    import wsim.contracts.realtime as realtime
    import wsim.contracts.twin as twin

    defined = {
        cls
        for module in (twin, realtime)
        for cls in vars(module).values()
        if isinstance(cls, type)
        and cls.__name__ != "TwinFrozenModel"
        and issubclass(cls, FrozenModel)
        and cls.__module__ == module.__name__
    }

    assert defined <= set(COVERED)


@pytest.mark.parametrize("model", COVERED_CLASSES, ids=lambda cls: cls.__name__)
def test_a_model_crosses_a_boundary_and_comes_back_unchanged(model: type[BaseModel]) -> None:
    """As JSON text, the way a model is stored, sent to the console and read again."""
    sample = COVERED[model]

    restored = model.model_validate_json(sample.model_dump_json())

    assert restored == sample


@pytest.mark.parametrize("model", COVERED_CLASSES, ids=lambda cls: cls.__name__)
def test_a_model_is_frozen_and_refuses_a_field_it_does_not_know(
    model: type[BaseModel],
) -> None:
    """A field a model does not declare is a request that misunderstood the contract, or a
    contract that changed under a client: it is refused, not ignored and not stored."""
    sample = COVERED[model]

    with pytest.raises(ValidationError) as refused:
        model.model_validate({**sample.model_dump(mode="json"), "not_a_field_of_this_model": 1})
    assert [tuple(item["loc"]) for item in refused.value.errors()] == [
        ("not_a_field_of_this_model",)
    ]
    with pytest.raises(ValidationError):
        sample.not_a_field_of_this_model = 1  # type: ignore[attr-defined]


@pytest.mark.parametrize("model", COVERED_CLASSES, ids=lambda cls: cls.__name__)
def test_a_model_as_written_agrees_with_the_json_schema_it_publishes(
    model: type[BaseModel],
) -> None:
    """The console and external tools check against the JSON Schema: what the model accepts,
    the schema must accept too, or the two would disagree about what is valid."""
    sample = COVERED[model]

    jsonschema.validate(
        instance=json.loads(sample.model_dump_json()), schema=model.model_json_schema()
    )


# --------------------------------------------------------------------------
# The exported schemas, read against payloads written by hand
# --------------------------------------------------------------------------

#: The design's own example of a batch, as a collector would send it (Real-Time Event IDL v1).
IDL_EXAMPLE_BATCH: dict[str, Any] = {
    "schema_version": "1.0",
    "stream_id": "site-lab-01",
    "source_kind": "live_field",
    "events": [
        {
            "event_id": "evt-000182",
            "seq": 182,
            "timestamp_utc": "2026-12-25T10:30:00.100Z",
            "object_id": "dog-01",
            "interface_id": "rf0",
            "event_type": "kinematics",
            "payload": {
                "position_m": [8.25, 3.40, 0.50],
                "velocity_mps": [1.20, 0.00, 0.00],
                "attitude_deg": [0.0, 0.0, 90.0],
            },
        }
    ],
}

#: A small campus: one building, a river and a walking route.
VENUE_JSON: dict[str, Any] = {
    "venue_id": "campus",
    "version": "1.0.0",
    "name": "小园区",
    "kind": "campus_3d",
    "seed": 42,
    "bounds_m": [0.0, 400.0, 0.0, 300.0, 0.0, 90.0],
    "obstacles": [
        {
            "obstacle_id": "b1",
            "name": "Center building",
            "shape": "box",
            "position_m": [200.0, 150.0, 20.0],
            "size_m": [40.0, 30.0, 40.0],
            "material": "concrete",
            "attenuation_db": 18.0,
        }
    ],
    "scenery": [{"scenery_id": "river", "kind": "river", "points_m": [[0.0, 20.0], [400.0, 60.0]]}],
    "routes": [
        {
            "route_id": "loop",
            "waypoints_m": [[20.0, 20.0, 1.5], [380.0, 20.0, 1.5], [380.0, 280.0, 1.5]],
            "closed_loop": True,
            "default_speed_mps": 1.4,
        }
    ],
}

#: The campus as an experiment: the scenario written out above, one sampling at five seconds.
SCENE_BUNDLE_JSON: dict[str, Any] = {
    "bundle_id": "campus-walk",
    "name": "Campus walk",
    "venue": {"venue_id": "campus", "version": "1.0.0", "sha256": SHA},
    "scenario": SCENARIO_BEFORE_THE_TWIN,
    "timeline_actions": [
        {
            "action_id": "sample-1",
            "kind": "sample",
            "at_s": 5.0,
            "target_id": "n0",
            "params": {"metric": "sinr_db"},
        }
    ],
    "binding_map": {
        "raw_to_node_id": {"walker": "n0"},
        "raw_to_interface_id": {"rf": "rf0"},
        "raw_time_origin_iso": "2026-12-25T10:30:00.000Z",
    },
}

#: One window of a run, with what the playback draws from it.
PLAYBACK_FRAME_JSON: dict[str, Any] = {
    "window_index": 120,
    "start_s": 12.0,
    "stop_s": 12.1,
    "stations": [
        {
            "node_id": "rru-3",
            "online": True,
            "attached_terminals": 2,
            "downlink_throughput_mbps": 18.5,
            "uplink_throughput_mbps": 4.25,
            "prb_utilization": 0.62,
            "load": 0.4,
        }
    ],
    "terminals": [
        {
            "node_id": "dog-01",
            "position_m": [8.25, 3.4, 0.5],
            "serving_node_id": "rru-3",
            "rsrp_dbm": -71.5,
            "sinr_db": 12.0,
            "effective_throughput_mbps": 4.1,
            "queue_depth": 3,
            "lost_packets": 0,
            "retransmissions": 1,
            "mean_latency_ms": 8.2,
            "occluded": True,
            "occluding_obstacle_ids": ["partition"],
            "prb_used": 6,
            "handover_count": 0,
        }
    ],
    "handovers": [],
}

ALGORITHM_RESULT_JSON: dict[str, Any] = {
    "algorithm_id": "mc-fm",
    "algorithm_version": "1.0.0",
    "provenance": "Reference implementation of the demonstration script",
    "metrics": {
        "mae_db": {"value": 2.31, "origin": "measured", "unit": "dB"},
        "nmae_pct": {"value": 4.2, "origin": "modelled", "unit": "%"},
    },
    "curves": {"field": {"values": [-80.1, -79.8, -75.2], "origin": "measured", "unit": "dBm"}},
    "pipeline": [{"step_id": "reconstruct", "index": 0, "elapsed_ms": 12.5}],
    "input": {"venue_id": "lab", "seed": 42},
    "params": {"order": 2},
    "elapsed_ms": 12.5,
}

TERMINOLOGY_JSON: dict[str, Any] = {
    "profile_id": "high-speed",
    "version": "1.0.0",
    "name": "高速异构",
    "aliases": {
        "Base Station": ["gNB", "接入基站"],
        "Terminal Node": ["异构终端", "高速终端", "UE"],
        "User": ["平台用户"],
    },
}

EXPORTED: list[tuple[str, type[BaseModel], dict[str, Any]]] = [
    ("twin_venue.schema.json", TwinVenue, VENUE_JSON),
    ("twin_scene_bundle.schema.json", TwinSceneBundle, SCENE_BUNDLE_JSON),
    ("realtime_event_batch.schema.json", RealtimeEventBatch, IDL_EXAMPLE_BATCH),
    ("playback_frame.schema.json", PlaybackFrame, PLAYBACK_FRAME_JSON),
    ("algorithm_benchmark_result.schema.json", AlgorithmBenchmarkResult, ALGORITHM_RESULT_JSON),
    ("terminology_profile.schema.json", TerminologyProfile, TERMINOLOGY_JSON),
]


@pytest.mark.parametrize(
    ("filename", "model", "payload"),
    EXPORTED,
    ids=[filename for filename, _, _ in EXPORTED],
)
def test_an_exported_schema_accepts_what_its_model_accepts(
    filename: str, model: type[BaseModel], payload: dict[str, Any]
) -> None:
    """Each exported file is a contract a tool outside Python reads: what the model accepts,
    the file must accept, and what it reads back must be what went in."""
    jsonschema.validate(instance=payload, schema=schema_of(filename))

    assert model.model_validate(payload) == model.model_validate_json(json.dumps(payload))


def test_the_designs_own_batch_reads_as_the_event_it_describes() -> None:
    batch = RealtimeEventBatch.model_validate(IDL_EXAMPLE_BATCH)

    assert batch.schema_version == "1.0"
    assert batch.source_kind is RealtimeSourceKind.LIVE_FIELD
    [event] = batch.events
    assert event.event_type is RealtimeEventType.KINEMATICS
    assert event.payload["position_m"] == [8.25, 3.4, 0.5]
    assert (event.object_id, event.interface_id, event.seq) == ("dog-01", "rf0", 182)


def test_a_batch_declares_the_one_version_of_the_idl_the_platform_reads() -> None:
    """A collector that sends only a stream and its events sends version 1.0 of the IDL, from a
    live site. A batch that declares another version is refused, by the model and by the
    exported schema alike, before any of its events is read."""
    assert refusals(
        RealtimeEventBatch, {"stream_id": "s", "schema_version": "99.0", "events": []}
    ) == [("schema_version",)]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            instance={"stream_id": "s", "schema_version": "99.0"},
            schema=schema_of("realtime_event_batch.schema.json"),
        )

    batch = RealtimeEventBatch.model_validate({"stream_id": "site-lab-01", "events": []})

    assert batch.schema_version == "1.0"
    assert batch.source_kind is RealtimeSourceKind.LIVE_FIELD
    assert batch.events == ()


def test_a_venue_read_from_json_keeps_its_metres_and_its_defaults() -> None:
    venue = TwinVenue.model_validate(VENUE_JSON)

    assert venue.kind is VenueKind.CAMPUS_3D
    assert venue.bounds_m == (0.0, 400.0, 0.0, 300.0, 0.0, 90.0)
    [building] = venue.obstacles
    assert (building.position_m, building.size_m) == ((200.0, 150.0, 20.0), (40.0, 30.0, 40.0))
    assert (building.shape, building.material, building.attenuation_db) == ("box", "concrete", 18.0)
    # What the document left out is what a venue has when it is only a place.
    assert venue.site_boundary.has_live_site is False
    assert venue.gltf_assets == () and venue.precomputed_fields == ()
    assert venue.coordinate_system.basemap_uri is None
    assert venue.routes[0].closed_loop is True


def test_a_scene_read_from_json_holds_its_venue_its_scenario_and_its_script() -> None:
    bundle = TwinSceneBundle.model_validate(SCENE_BUNDLE_JSON)

    assert bundle.venue == TwinVenueRef(venue_id="campus", version="1.0.0", sha256=SHA)
    assert bundle.scenario == ScenarioSpec.model_validate(SCENARIO_BEFORE_THE_TWIN)
    [sampling] = bundle.timeline_actions
    assert (sampling.kind, sampling.at_s, sampling.target_id) == ("sample", 5.0, "n0")
    assert bundle.binding_map.raw_to_node_id == {"walker": "n0"}


def test_a_frame_read_from_json_keeps_its_station_its_terminal_and_its_times() -> None:
    frame = PlaybackFrame.model_validate(PLAYBACK_FRAME_JSON)

    assert (frame.window_index, frame.start_s, frame.stop_s) == (120, 12.0, 12.1)
    [terminal] = frame.terminals
    assert terminal.occluded is True and terminal.occluding_obstacle_ids == ("partition",)
    assert (terminal.rsrp_dbm, terminal.effective_throughput_mbps) == (-71.5, 4.1)
    [station] = frame.stations
    assert (station.attached_terminals, station.prb_utilization) == (2, 0.62)


def test_an_algorithm_result_read_from_json_says_which_numbers_were_measured() -> None:
    """The page tells a measured number from one the script modelled: each value says which."""
    result = AlgorithmBenchmarkResult.model_validate(ALGORITHM_RESULT_JSON)

    assert result.metrics["mae_db"].origin == "measured"
    assert result.metrics["nmae_pct"].origin == "modelled"
    assert result.curves["field"].values == (-80.1, -79.8, -75.2)
    assert result.pipeline[0].elapsed_ms == 12.5


def test_a_terminology_profile_read_from_json_keeps_each_term_with_its_own_aliases() -> None:
    profile = TerminologyProfile.model_validate(TERMINOLOGY_JSON)

    assert profile.aliases["terminal node"] == ("异构终端", "高速终端", "UE")
    assert profile.aliases["user"] == ("平台用户",)


# --------------------------------------------------------------------------
# The canonical digest of a model does not depend on how its objects were written
# --------------------------------------------------------------------------


def written_the_other_way_round(value: Any) -> Any:
    """A copy of ``value`` in which every object's keys come in the opposite order. The order
    of an array is kept: it is the order of the venue's obstacles or of a curve's values."""
    if isinstance(value, dict):
        return {key: written_the_other_way_round(value[key]) for key in reversed(list(value))}
    if isinstance(value, list):
        return [written_the_other_way_round(item) for item in value]
    return value


@pytest.mark.parametrize(
    ("model", "payload"),
    [(model, payload) for _, model, payload in EXPORTED],
    ids=[filename for filename, _, _ in EXPORTED],
)
def test_the_digest_of_a_model_is_the_same_however_its_objects_were_written(
    model: type[BaseModel], payload: dict[str, Any]
) -> None:
    """A venue is saved under the digest of its content, and a scene library finds a saved scene
    by it: two writes of the same content must give one digest, whichever way round the client
    wrote the keys of its objects."""
    written_one_way = model.model_validate(payload)
    written_the_other_way = model.model_validate(written_the_other_way_round(payload))

    assert written_one_way == written_the_other_way
    assert sha256_canonical(written_one_way) == sha256_canonical(written_the_other_way)


def test_the_digest_of_a_scene_tells_two_scenes_apart() -> None:
    """A digest that was the same for every scene would find every saved scene for any scene."""
    renamed = {**SCENE_BUNDLE_JSON, "name": "Another walk"}

    assert sha256_canonical(TwinSceneBundle.model_validate(renamed)) != sha256_canonical(
        TwinSceneBundle.model_validate(SCENE_BUNDLE_JSON)
    )


# --------------------------------------------------------------------------
# What the twin contracts refuse
# --------------------------------------------------------------------------


def refusals(model: type[BaseModel], payload: dict[str, Any]) -> list[tuple[str | int, ...]]:
    """Where a model refused ``payload``: one location for each thing it refused."""
    with pytest.raises(ValidationError) as refused:
        model.model_validate(payload)
    return [tuple(item["loc"]) for item in refused.value.errors()]


def refusals_in_json_text(model: type[BaseModel], payload: dict[str, Any]) -> list[tuple[Any, ...]]:
    """Where a model refused ``payload`` when it was read as JSON text: one location for each
    thing it refused."""
    with pytest.raises(ValidationError) as refused:
        model.model_validate_json(json.dumps(payload))
    return [tuple(item["loc"]) for item in refused.value.errors()]


def refusal_of(model: type[BaseModel], payload: dict[str, Any]) -> str:
    """What a model said when it refused ``payload`` at the model's own level."""
    with pytest.raises(ValidationError) as refused:
        model.model_validate(payload)
    [error] = [item for item in refused.value.errors() if item["loc"] == ()]
    return str(error["msg"])


def realtime_event(number: int, **changes: Any) -> dict[str, Any]:
    return {
        "event_id": f"evt-{number:06d}",
        "seq": number,
        "timestamp_utc": "2026-12-25T10:30:00.100Z",
        "object_id": "dog-01",
        "event_type": "kinematics",
        "payload": {"position_m": [8.25, 3.4, 0.5]},
        **changes,
    }


# -- Realtime events -------------------------------------------------------


def test_a_batch_of_five_thousand_events_is_read_and_one_more_is_refused_whole() -> None:
    """Five thousand is the most one batch holds: a push past it is refused before any of its
    events is taken in, not cut short at the limit."""
    five_thousand = [realtime_event(number) for number in range(5000)]

    assert (
        len(RealtimeEventBatch.model_validate({"stream_id": "s", "events": five_thousand}).events)
        == 5000
    )
    assert refusals(
        RealtimeEventBatch, {"stream_id": "s", "events": [*five_thousand, realtime_event(5000)]}
    ) == [("events",)]


@pytest.mark.parametrize("event_type", ["heartbeat", "KINEMATICS", "kinematic", ""])
def test_an_event_of_a_type_the_idl_does_not_define_is_refused(event_type: str) -> None:
    """The IDL defines five event types and no other: a sixth is not stored as an unknown kind
    to be worked out later."""
    assert refusals(
        RealtimeEventBatch,
        {"stream_id": "s", "events": [realtime_event(1), realtime_event(2, event_type=event_type)]},
    ) == [("events", 1, "event_type")]


def test_a_batch_from_a_source_that_is_neither_live_nor_a_replay_is_refused() -> None:
    assert refusals(RealtimeEventBatch, {"stream_id": "s", "source_kind": "simulation"}) == [
        ("source_kind",)
    ]
    replay = RealtimeEventBatch.model_validate({"stream_id": "s", "source_kind": "replay"})
    assert replay.source_kind is RealtimeSourceKind.REPLAY


@pytest.mark.parametrize(
    ("changes", "where"),
    [
        ({"seq": -1}, ("seq",)),
        ({"event_id": ""}, ("event_id",)),
        ({"object_id": ""}, ("object_id",)),
        ({"timestamp_utc": ""}, ("timestamp_utc",)),
        ({"payload": [8.25, 3.4, 0.5]}, ("payload",)),
    ],
)
def test_an_event_that_names_no_time_or_no_thing_or_carries_no_object_is_refused(
    changes: dict[str, Any], where: tuple[str, ...]
) -> None:
    """An event the platform cannot place in time or bind to anything is refused as an event;
    that it is refused is what the ingest service then records, with the reason."""
    assert refusals(
        RealtimeEventBatch, {"stream_id": "s", "events": [realtime_event(1, **changes)]}
    ) == [("events", 0, *where)]


def test_an_event_of_a_node_with_one_interface_need_not_name_it() -> None:
    event = RealtimeEvent.model_validate(realtime_event(1))

    assert event.interface_id is None
    assert RealtimeEvent.model_validate(realtime_event(1, interface_id="rf0")).interface_id == "rf0"


def test_an_ingest_result_accounts_for_every_event_it_received_once() -> None:
    """The counts of a result are read as shares of what was received: one event counted in two
    statuses, or in none, would make the data-access panel's numbers disagree with its list."""
    kept = RealtimeIngestResult.model_validate(
        {"stream_id": "s", "received": 3, "live": 1, "stale": 1, "future": 1}
    )
    assert (kept.live, kept.stale, kept.future, kept.rejected) == (1, 1, 1, 0)

    counted_twice = refusal_of(
        RealtimeIngestResult, {"stream_id": "s", "received": 3, "live": 2, "stale": 1, "future": 1}
    )
    assert "4" in counted_twice and "3" in counted_twice
    assert "received" in refusal_of(
        RealtimeIngestResult, {"stream_id": "s", "received": 3, "live": 1}
    )


def test_an_ingest_result_does_not_list_more_refused_events_than_it_counted() -> None:
    refusal = {"index": 0, "reason": "unknown_object"}

    assert "rejections" in refusal_of(
        RealtimeIngestResult, {"stream_id": "s", "received": 1, "live": 1, "rejections": [refusal]}
    )
    kept = RealtimeIngestResult.model_validate(
        {"stream_id": "s", "received": 1, "rejected": 1, "rejections": [refusal]}
    )
    assert kept.rejections[0].index == 0


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://collector.example/events",
        "gopher://collector.example/1",
        "collector.example/events",
        "https:///events",
        "events.json",
    ],
)
def test_a_poller_fetches_from_an_http_address_and_from_nothing_else(url: str) -> None:
    """A poller makes the gateway send a request to an address a user typed: one that names a
    file or another scheme would have the gateway read something else again."""
    assert refusals(RealtimePollerConfig, {"poller_id": "p", "stream_id": "s", "url": url}) == [
        ("url",)
    ]


def test_a_poller_may_fetch_over_http_or_https() -> None:
    for url in ("http://collector.example/events", "https://collector.example/events"):
        poller = RealtimePollerConfig.model_validate(
            {"poller_id": "p", "stream_id": "s", "url": url}
        )

        assert poller.url == url


def test_a_poller_is_refused_a_period_or_a_timeout_of_no_time() -> None:
    assert refusals(
        RealtimePollerConfig,
        {"poller_id": "p", "stream_id": "s", "url": "https://c.example/e", "poll_interval_ms": 0},
    ) == [("poll_interval_ms",)]
    assert refusals(
        RealtimePollerConfig,
        {"poller_id": "p", "stream_id": "s", "url": "https://c.example/e", "timeout_ms": 0},
    ) == [("timeout_ms",)]


# -- The venue -------------------------------------------------------------


@pytest.mark.parametrize(
    ("bounds_m", "axis"),
    [
        ([400.0, 0.0, 0.0, 300.0, 0.0, 90.0], "x"),
        ([0.0, 400.0, 300.0, 0.0, 0.0, 90.0], "y"),
        ([0.0, 400.0, 0.0, 300.0, 90.0, 0.0], "z"),
        ([0.0, 0.0, 0.0, 300.0, 0.0, 90.0], "x"),
        ([0.0, 400.0, 0.0, 300.0, 3.2, 3.2], "z"),
    ],
)
def test_a_venue_whose_bounds_enclose_no_volume_is_refused(
    bounds_m: list[float], axis: str
) -> None:
    """Each axis of a venue runs from a minimum to a greater maximum: bounds reversed, or of no
    extent, describe no place to put anything."""
    message = refusal_of(TwinVenue, {**VENUE_JSON, "bounds_m": bounds_m})

    assert f"'{axis}'" in message


def test_a_venue_is_refused_bounds_that_are_not_numbers() -> None:
    """A bound that is not a number cannot be compared with a position, so nothing could be said
    to be inside the venue or outside it."""
    assert refusals(
        TwinVenue, {**VENUE_JSON, "bounds_m": [0.0, 400.0, 0.0, 300.0, 0.0, "high"]}
    ) == [("bounds_m", 5)]


def test_a_venue_whose_bounds_are_infinite_is_refused() -> None:
    """A venue is a place with an edge: the playback and the coverage grid are drawn inside it."""
    text = json.dumps(VENUE_JSON).replace("90.0]", "1e999]")

    with pytest.raises(ValidationError):
        TwinVenue.model_validate_json(text)


@pytest.mark.parametrize("axis", [0, 1, 2])
@pytest.mark.parametrize("extent", [0.0, -1.0])
def test_an_obstacle_with_no_extent_on_an_axis_is_refused(axis: int, extent: float) -> None:
    """A body with no length, width or height is no body: a ray would not know whether it had
    passed through one."""
    size = [40.0, 30.0, 40.0]
    size[axis] = extent

    assert refusals(
        TwinVenue, {**VENUE_JSON, "obstacles": [{**VENUE_JSON["obstacles"][0], "size_m": size}]}
    ) == [("obstacles", 0, "size_m", axis)]


def test_a_polygon_obstacle_gives_its_corners_and_the_other_shapes_give_none() -> None:
    rack = VENUE_JSON["obstacles"][0]

    assert refusals(TwinVenue, {**VENUE_JSON, "obstacles": [{**rack, "shape": "polygon"}]}) == [
        ("obstacles", 0)
    ]
    two_corners = {**rack, "shape": "polygon", "footprint_m": [[0.0, 0.0], [1.0, 1.0]]}
    assert refusals(TwinVenue, {**VENUE_JSON, "obstacles": [two_corners]}) == [("obstacles", 0)]
    with_footprint = {**rack, "footprint_m": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]]}
    assert refusals(TwinVenue, {**VENUE_JSON, "obstacles": [with_footprint]}) == [("obstacles", 0)]
    polygon = {
        **rack,
        "shape": "polygon",
        "footprint_m": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
    }
    assert (
        TwinVenue.model_validate({**VENUE_JSON, "obstacles": [polygon]}).obstacles[0].shape
        == "polygon"
    )


def test_an_obstacle_may_be_fixed_without_being_the_sites_and_never_editable_once_it_is() -> None:
    rack = VENUE_JSON["obstacles"][0]

    assert refusals(
        TwinVenue, {**VENUE_JSON, "obstacles": [{**rack, "site_locked": True, "editable": True}]}
    ) == [("obstacles", 0)]
    fixed = TwinVenue.model_validate(
        {**VENUE_JSON, "obstacles": [{**rack, "editable": False}]}
    ).obstacles[0]
    assert (fixed.editable, fixed.site_locked) == (False, False)


@pytest.mark.parametrize(
    ("section", "thing"),
    [
        ("obstacles", VENUE_JSON["obstacles"][0]),
        ("scenery", VENUE_JSON["scenery"][0]),
        ("routes", VENUE_JSON["routes"][0]),
        ("gltf_assets", {"asset_sha256": SHA, "uri": "objects/venues/dog.glb"}),
        (
            "precomputed_fields",
            {"field_id": "rt-2g4", "uri": "objects/venues/rt.parquet", "artifact_sha256": SHA},
        ),
    ],
)
def test_two_things_of_one_kind_in_a_venue_do_not_go_by_one_name(
    section: str, thing: dict[str, Any]
) -> None:
    """An obstacle is named by a lock, a terminal's cover and a ray's hit; a route by an edit.
    Two of one name would leave it unsaid which one was meant."""
    assert "duplicate" in refusal_of(TwinVenue, {**VENUE_JSON, section: [thing, thing]})


def test_a_live_site_locks_only_obstacles_the_venue_holds() -> None:
    """A lock that names an obstacle nobody has protects nothing while saying that it does."""
    boundary = {
        "has_live_site": True,
        "locked_obstacle_ids": ["b1", "no-such-obstacle"],
    }

    assert "no-such-obstacle" in refusal_of(
        TwinVenue,
        {
            **VENUE_JSON,
            "site_boundary": boundary,
            "obstacles": [{**VENUE_JSON["obstacles"][0], "site_locked": True, "editable": False}],
        },
    )


def test_an_obstacle_is_site_locked_exactly_when_the_boundary_lists_it() -> None:
    """The flag on the obstacle and the list in the boundary are read as one statement. Were
    they allowed to disagree, the console would badge one thing and the gateway protect another."""
    rack = VENUE_JSON["obstacles"][0]
    live = {"has_live_site": True, "locked_obstacle_ids": ["b1"]}

    assert "b1" in refusal_of(TwinVenue, {**VENUE_JSON, "site_boundary": live, "obstacles": [rack]})
    assert "b1" in refusal_of(
        TwinVenue,
        {
            **VENUE_JSON,
            "site_boundary": {"has_live_site": True},
            "obstacles": [{**rack, "site_locked": True, "editable": False}],
        },
    )
    agreed = TwinVenue.model_validate(
        {
            **VENUE_JSON,
            "site_boundary": live,
            "obstacles": [{**rack, "site_locked": True, "editable": False}],
        }
    )
    assert agreed.obstacles[0].site_locked is True


def test_a_venue_with_no_live_site_locks_nothing() -> None:
    """What is locked belongs to the site; a venue that has no live site has nothing to protect,
    and a lock in it would refuse a change for no reason the user could see."""
    rack = VENUE_JSON["obstacles"][0]

    assert "no Live Site" in refusal_of(
        TwinVenue, {**VENUE_JSON, "site_boundary": {"locked_node_ids": ["n0"]}}
    )
    assert "no Live Site" in refusal_of(
        TwinVenue,
        {
            **VENUE_JSON,
            "site_boundary": {"locked_obstacle_ids": ["b1"]},
            "obstacles": [{**rack, "site_locked": True, "editable": False}],
        },
    )


# -- The scene -------------------------------------------------------------


def scene_payload(**changes: Any) -> dict[str, Any]:
    return {**SCENE_BUNDLE_JSON, **changes}


def test_a_scene_does_not_carry_a_boundary_of_its_own() -> None:
    """The boundary of a Live Site is the venue's and only the venue's. A scene that carried one
    of its own could be the weaker of the two: saved, or imported, without the site's locks, it
    would have unlocked the site for whoever opened it."""
    assert "site_boundary" not in TwinSceneBundle.model_fields
    assert "site_boundary" not in schema_of("twin_scene_bundle.schema.json")["properties"]

    assert refusals(TwinSceneBundle, scene_payload(site_boundary={"has_live_site": False})) == [
        ("site_boundary",)
    ]


def test_a_timeline_action_names_a_node_its_scenario_holds() -> None:
    """An action aimed at a node that is not there would never run, while the timeline showed
    it waiting to."""
    action = {"action_id": "move-1", "kind": "move", "at_s": 5.0, "target_id": "walker"}

    assert "walker" in refusal_of(TwinSceneBundle, scene_payload(timeline_actions=[action]))


def test_no_timeline_action_is_scheduled_after_the_scenario_ends() -> None:
    """The scenario runs for ten seconds: an action at eleven would never run."""
    late = {"action_id": "jam-1", "kind": "interference", "at_s": 10.5, "target_id": "n0"}
    last = {"action_id": "jam-1", "kind": "interference", "at_s": 10.0, "target_id": "n0"}

    assert "jam-1" in refusal_of(TwinSceneBundle, scene_payload(timeline_actions=[late]))
    assert (
        TwinSceneBundle.model_validate(scene_payload(timeline_actions=[last]))
        .timeline_actions[0]
        .at_s
        == 10.0
    )


def test_two_timeline_actions_do_not_go_by_one_name() -> None:
    action = {"action_id": "sample-1", "kind": "sample", "at_s": 5.0, "target_id": "n0"}

    assert "sample-1" in refusal_of(
        TwinSceneBundle, scene_payload(timeline_actions=[action, {**action, "at_s": 6.0}])
    )


# -- Playback --------------------------------------------------------------


@pytest.mark.parametrize(
    ("start_s", "stop_s"),
    [(12.1, 12.0), (12.0, 12.0), (15.0, 12.0), (12.0, 0.0)],
)
def test_a_window_that_holds_no_time_is_refused(start_s: float, stop_s: float) -> None:
    """A frame's window starts when the one before it ended and ends after it started: one of
    no duration would put two frames on one instant."""
    assert refusals(
        PlaybackFrame, {**PLAYBACK_FRAME_JSON, "start_s": start_s, "stop_s": stop_s}
    ) == [()]


@pytest.mark.parametrize("section", ["stations", "terminals"])
def test_a_frame_names_a_node_once(section: str) -> None:
    """The playback finds a node's reading in a frame by its name: two readings under one name
    would leave which one to draw to chance."""
    sample = PLAYBACK_FRAME_JSON[section][0]
    another = {**sample, "rsrp_dbm": -60.0} if section == "terminals" else {**sample, "load": 0.9}

    assert "duplicate" in refusal_of(
        PlaybackFrame, {**PLAYBACK_FRAME_JSON, section: [sample, another]}
    )


def test_a_frame_refuses_a_utilisation_above_one_or_a_negative_reading() -> None:
    """A utilisation is a share of what there is; a count of packets is never below zero."""
    station = {**PLAYBACK_FRAME_JSON["stations"][0], "prb_utilization": 1.2}
    assert refusals(PlaybackFrame, {**PLAYBACK_FRAME_JSON, "stations": [station]}) == [
        ("stations", 0, "prb_utilization")
    ]
    terminal = {**PLAYBACK_FRAME_JSON["terminals"][0], "effective_throughput_mbps": -1.0}
    assert refusals(PlaybackFrame, {**PLAYBACK_FRAME_JSON, "terminals": [terminal]}) == [
        ("terminals", 0, "effective_throughput_mbps")
    ]
    terminal = {**PLAYBACK_FRAME_JSON["terminals"][0], "queue_depth": -1}
    assert refusals(PlaybackFrame, {**PLAYBACK_FRAME_JSON, "terminals": [terminal]}) == [
        ("terminals", 0, "queue_depth")
    ]


def test_a_page_of_frames_is_refused_no_limit_and_an_index_before_the_first() -> None:
    assert refusals(
        PlaybackFramesPage, {"run_id": "run-1", "from_idx": 0, "limit": 0, "total_frames": 600}
    ) == [("limit",)]
    assert refusals(
        PlaybackFramesPage, {"run_id": "run-1", "from_idx": -1, "limit": 50, "total_frames": 600}
    ) == [("from_idx",)]


def test_a_physical_resource_block_span_is_refused_that_is_empty_or_starts_below_zero() -> None:
    allocation = {
        "slot_index": 0,
        "node_id": "dog-01",
        "link_direction": "uplink",
        "start_prb": 0,
        "prb_count": 6,
    }

    assert refusals(PrbAllocationEntry, {**allocation, "prb_count": 0}) == [("prb_count",)]
    assert refusals(PrbAllocationEntry, {**allocation, "start_prb": -1}) == [("start_prb",)]
    assert refusals(PrbAllocationEntry, {**allocation, "link_direction": "sidelink"}) == [
        ("link_direction",)
    ]


# -- Coverage fields -------------------------------------------------------


def test_the_bounds_of_a_coverage_grid_are_written_in_the_order_of_a_venues() -> None:
    """A grid's bounds are read as a venue's are: the least and the greatest ``x``, then the
    least and the greatest ``y``. Written in another order, the grid would cover a different
    area than the venue it was asked over."""
    grid = CoverageGridSpec(bounds_m=(0.0, 17.85, 0.0, 6.9), step_m=0.25)

    assert grid.bounds_m == (0.0, 17.85, 0.0, 6.9)
    assert VENUE_JSON["bounds_m"][:4] == [0.0, 400.0, 0.0, 300.0]


@pytest.mark.parametrize(
    ("bounds_m", "axis"),
    [
        ([17.85, 0.0, 0.0, 6.9], "x"),
        ([0.0, 17.85, 6.9, 0.0], "y"),
        ([0.0, 0.0, 0.0, 6.9], "x"),
        ([0.0, 17.85, 0.0, 0.0], "y"),
    ],
)
def test_a_coverage_grid_with_no_area_to_cover_is_refused(bounds_m: list[float], axis: str) -> None:
    assert f"'{axis}'" in refusal_of(CoverageGridSpec, {"bounds_m": bounds_m, "step_m": 0.25})


def field_payload(**changes: Any) -> dict[str, Any]:
    return {
        "field_id": "rt-2g4",
        "venue_id": "lab",
        "venue_version": "1.0.0",
        "grid": {"bounds_m": [0.0, 17.85, 0.0, 6.9], "step_m": 0.25},
        "source": "sionna_rt",
        "values": [[-85.5, -84.0, -83.2], [-80.1, -79.8, -79.9]],
        "confidence_level": "model_assumption",
        **changes,
    }


def test_a_coverage_field_is_refused_rows_of_different_lengths_or_no_points() -> None:
    """A field is read as a table, a row for each step in ``y``: a short row would put its last
    values under the wrong points."""
    assert refusals(CoverageFieldResponse, field_payload(values=[[-85.5, -84.0], [-80.1]])) == [
        ("values",)
    ]
    assert refusals(CoverageFieldResponse, field_payload(values=[])) == [("values",)]
    assert refusals(CoverageFieldResponse, field_payload(values=[[], []])) == [("values",)]


def test_a_coverage_field_is_refused_a_digest_that_is_not_one() -> None:
    assert refusals(CoverageFieldResponse, field_payload(artifact_sha256="not-a-digest")) == [
        ("artifact_sha256",)
    ]
    assert refusals(CoverageFieldResponse, field_payload(artifact_sha256=SHA.upper())) == [
        ("artifact_sha256",)
    ]


def test_a_coverage_delta_is_refused_rows_of_different_lengths() -> None:
    delta = {
        "baseline_field_id": "rt-2g4",
        "field_id": "rt-2g4-on-3",
        "grid": {"bounds_m": [0.0, 17.85, 0.0, 6.9], "step_m": 0.25},
        "delta_db": [[0.0, 0.2], [3.1, 6.0, 5.2]],
        "mean_delta_db": 2.48,
        "min_delta_db": 0.0,
        "max_delta_db": 6.0,
    }

    assert refusals(CoverageDeltaResponse, delta) == [("delta_db",)]


def test_a_coverage_delta_carries_the_confidence_of_its_field_unless_told_otherwise() -> None:
    """A delta is drawn on a card like any other reading, and a card says how far its numbers
    can be trusted: a delta that did not say would be the one number on the page without it."""
    delta = {
        "baseline_field_id": "rt-2g4",
        "field_id": "rt-2g4-on-3",
        "grid": {"bounds_m": [0.0, 17.85, 0.0, 6.9], "step_m": 0.25},
        "delta_db": [[0.0, 0.2], [3.1, 6.0]],
        "mean_delta_db": 2.48,
        "min_delta_db": 0.0,
        "max_delta_db": 6.0,
    }

    assumed = CoverageDeltaResponse.model_validate(delta)
    assert assumed.confidence_level is ConfidenceLevel.MODEL_ASSUMPTION
    calibrated = CoverageDeltaResponse.model_validate(
        {**delta, "confidence_level": "hybrid_calibrated"}
    )
    assert calibrated.confidence_level is ConfidenceLevel.HYBRID_CALIBRATED


def test_a_station_combination_is_refused_a_coverage_that_is_not_a_share() -> None:
    candidate = {
        "station_ids": ["rru-live-1"],
        "coverage_ratio": 1.01,
        "mean_effective_throughput_mbps": 4.2,
        "score": 0.9,
    }

    assert refusals(StationCombinationCandidate, candidate) == [("coverage_ratio",)]


def test_a_correlation_is_refused_outside_minus_one_and_one() -> None:
    assert refusals(CorrelationFactor, {"kind": "occlusion", "correlation": 1.5}) == [
        ("correlation",)
    ]
    assert refusals(CorrelationFactor, {"kind": "occlusion", "correlation": -1.5}) == [
        ("correlation",)
    ]
    assert (
        CorrelationFactor.model_validate({"kind": "occlusion", "correlation": -1.0}).correlation
        == -1.0
    )


def test_an_algorithm_value_must_say_whether_it_was_measured_modelled_or_archived() -> None:
    """The page tells a measured number from a modelled one in its legend: a value that does not
    say which it is could not be placed in either."""
    assert refusals(AlgorithmMetric, {"value": 4.2}) == [("origin",)]
    assert refusals(AlgorithmCurve, {"values": [1.0, 2.0], "origin": "estimated"}) == [("origin",)]
    assert refusals(
        AlgorithmPipelineStep, {"step_id": "solve", "index": 0, "elapsed_ms": -1.0}
    ) == [("elapsed_ms",)]


def test_an_algorithm_benchmark_input_may_name_a_run_a_venue_or_a_dataset() -> None:
    for payload in (
        {"run_id": "run-1"},
        {"venue_id": "lab"},
        {"dataset_uri": "objects/d.parquet", "dataset_sha256": SHA},
    ):
        assert AlgorithmBenchmarkInput.model_validate(
            payload
        ) == AlgorithmBenchmarkInput.model_validate(payload)
    assert AlgorithmBenchmarkInput().seed == 42


# -- The words the console uses ----------------------------------------------


@pytest.mark.parametrize(
    ("term", "alias"),
    [
        ("Terminal Node", "用户"),
        ("Terminal Node", "User"),
        ("Terminal Node", " user "),
        ("Terminal Node", "USER"),
        ("Terminal Node", "Ｕｓｅｒ"),
        ("Terminal Node", "user\u200b"),
        ("Terminal Node", "用户（步行）"),
        ("Terminal Node", "步行用户"),
        ("Terminal Node", "步行用户群"),
        ("Terminal Node", "步行终端（原称：步行用户）"),
        ("Terminal Node", "High-Speed User"),
        ("Terminal Node", "high-speed users"),
        ("Terminal Node", "User Equipment"),
        ("Base Station", "用户"),
        ("Run", "User"),
        ("Administrator", "Admin user"),
    ],
)
def test_no_term_but_the_signed_in_human_is_called_a_user(term: str, alias: str) -> None:
    """``User`` is the person signed in to the platform, in every vocabulary, so no other term
    has a label with the word for that person in it. A terminal or a base station given that
    word would have the console say that a simulated device submits jobs and owns runs."""
    with pytest.raises(ValidationError) as refused:
        TerminologyProfile(profile_id="p", version="1.0.0", name="P", aliases={term: (alias,)})

    assert "User" in str(refused.value.errors()[0]["msg"])


@pytest.mark.parametrize("term", ["User", "user", "Ｕｓｅｒ", "User ", "User\u200b"])
def test_the_signed_in_human_is_one_term_however_it_is_spelled(term: str) -> None:
    """Under the human's term alone the word for the human is a label, in narrow or fullwidth
    letters alike."""
    profile = TerminologyProfile(
        profile_id="p", version="1.0.0", name="P", aliases={term: ("用户", "User", "登录操作员")}
    )

    assert profile.aliases == {"user": ("用户", "User", "登录操作员")}


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Terminal Node", "terminal node"),
        ("Terminal Node", "Terminal Node "),
        ("Terminal Node", "Ｔｅｒｍｉｎａｌ　Ｎｏｄｅ"),
        ("Terminal Node", "Terminal\u200b Node"),
    ],
)
def test_two_spellings_of_one_term_are_not_kept_as_two(one: str, other: str) -> None:
    """Two keys that differ only in case, width or spacing name one term. Kept as two, the
    second would have replaced the first when the profile was read, without a word said."""
    profile = {"profile_id": "p", "version": "1.0.0", "name": "P"}

    refused = refusals(
        TerminologyProfile, {**profile, "aliases": {one: ("机器狗",), other: ("UE",)}}
    )
    assert refused == [("aliases",)]


def test_a_term_is_kept_under_one_key_and_its_labels_in_normal_form() -> None:
    """A term is kept under its name in lower case, and a label with its letters in fullwidth
    and a zero-width character in it is kept as the same label plainly written. A profile
    written on one keyboard then reads the same as the same profile written on another."""
    profile = TerminologyProfile(
        profile_id="p",
        version="1.0.0",
        name="P",
        aliases={"Terminal Node ": ("ＵＥ", "Terminal\u200bNode"), "Base Station": ("RRU",)},
    )

    assert profile.aliases == {
        "terminal node": ("UE", "TerminalNode"),
        "base station": ("RRU",),
    }


def test_the_digest_of_a_profile_does_not_depend_on_the_width_of_its_letters() -> None:
    """A profile is stored under the digest of its content: two writings of one profile are
    one profile, and find one record."""
    narrow = TerminologyProfile(
        profile_id="p", version="1.0.0", name="P", aliases={"Terminal Node": ("UE",)}
    )
    wide = TerminologyProfile(
        profile_id="p",
        version="1.0.0",
        name="P",
        aliases={"Ｔｅｒｍｉｎａｌ Ｎｏｄｅ": ("ＵＥ",)},
    )

    assert narrow == wide
    assert sha256_canonical(narrow) == sha256_canonical(wide)


def test_a_terminal_is_called_by_a_word_that_says_terminal() -> None:
    """A subject's document may call a walking terminal 步行用户. That word is not carried into
    the profile, not even as a note of what the term was first called: the label says what the
    thing is."""
    profile = TerminologyProfile(
        profile_id="p",
        version="1.0.0",
        name="P",
        aliases={"Terminal Node": ("步行终端", "UE", "机器狗")},
    )

    assert profile.aliases["terminal node"] == ("步行终端", "UE", "机器狗")


def test_a_terminology_profile_is_refused_a_term_with_no_name_or_a_blank_alias() -> None:
    profile = {"profile_id": "p", "version": "1.0.0", "name": "P"}

    unnamed = refusals(TerminologyProfile, {**profile, "aliases": {"": ("x",)}})
    assert len(unnamed) == 1 and unnamed[0][:2] == ("aliases", "")
    blank = refusals(TerminologyProfile, {**profile, "aliases": {"Run": ("  ",)}})
    assert len(blank) == 1 and blank[0][0] == "aliases" and blank[0][-1] == 0
    invisible = refusals(TerminologyProfile, {**profile, "aliases": {"\u200b": ("x",)}})
    assert len(invisible) == 1 and invisible[0][0] == "aliases"


def test_a_label_that_is_not_text_is_refused_as_a_request_error_and_not_a_crash() -> None:
    """A profile arrives as a request, and a label in it may be sent as a number, as nothing, as
    a switch or as a list. The model refuses it as a request that does not match the contract,
    which the gateway answers with a 400. An exception from outside the contract would be a 500,
    which tells the user that the platform failed where the request was at fault."""
    profile = {"profile_id": "p", "version": "1", "name": "n"}

    for not_text in (123, None, True, ["nested"]):
        payload = {**profile, "aliases": {"Run": [not_text]}}

        from_dict = refusals(TerminologyProfile, payload)
        from_text = refusals_in_json_text(TerminologyProfile, payload)

        assert [(where[0], where[-1]) for where in from_dict] == [("aliases", 0)], not_text
        assert [(where[0], where[-1]) for where in from_text] == [("aliases", 0)], not_text


def test_a_term_that_is_not_text_is_refused_as_a_request_error_and_not_a_crash() -> None:
    """A term is named by text. A request that names one by a number is refused as a request
    that does not match the contract, and the term is not kept under a name made of digits."""
    profile = {"profile_id": "p", "version": "1", "name": "n"}

    refused = refusals(TerminologyProfile, {**profile, "aliases": {123: ["x"]}})

    assert len(refused) == 1 and refused[0][0] == "aliases" and refused[0][-1] == "[key]"
    # In JSON text every key is text: the same profile is read, with the term kept as written.
    read = TerminologyProfile.model_validate_json(
        '{"profile_id": "p", "version": "1", "name": "n", "aliases": {"123": ["x"]}}'
    )
    assert read.aliases == {"123": ("x",)}


# -- A live edit ------------------------------------------------------------


def test_an_edit_that_sets_a_field_names_the_field() -> None:
    """A patch that sets nothing in particular would be applied to nothing in particular."""
    patch = {"target_kind": "node", "target_id": "rru-3", "value": False}

    assert refusals(LiveEditPatch, patch) == [()]
    assert refusals(LiveEditPatch, {**patch, "field": "  "}) == [()]
    for op in ("add", "remove"):
        assert LiveEditPatch.model_validate({**patch, "op": op}).op == op


def test_a_live_edit_is_refused_that_changes_nothing_or_counts_its_edit_from_zero() -> None:
    """Each edit of a session carries a number greater than the last, counted from one: edit
    zero is no edit, and an empty patch would queue a recomputation of an unchanged scene."""
    edit = {
        "session_id": "session-1",
        "edit_seq": 7,
        "base_run_id": "run-1",
        "edit_time_s": 12.0,
        "delta_patch": [
            {"target_kind": "node", "target_id": "rru-3", "field": "online", "value": False}
        ],
    }

    assert refusals(TwinLiveEditRequest, {**edit, "delta_patch": []}) == [("delta_patch",)]
    assert refusals(TwinLiveEditRequest, {**edit, "edit_seq": 0}) == [("edit_seq",)]
    assert refusals(TwinLiveEditRequest, {**edit, "edit_time_s": -1.0}) == [("edit_time_s",)]
    assert refusals(TwinLiveEditRequest, {**edit, "engine_backend": "fortran"}) == [
        ("engine_backend",)
    ]


# -- The job pipeline and the scheduler ---------------------------------------


def stage_event(**changes: Any) -> dict[str, Any]:
    return {
        "event_id": 41,
        "job_id": "job-8",
        "stage": "engine_run",
        "status": "started",
        "started_at": "2026-12-25T10:30:00.100Z",
        **changes,
    }


def test_a_stage_that_ended_says_when_and_how_long_it_took() -> None:
    """The pipeline page shows a call's duration: a finished stage without it would show a
    call that ended in no time."""
    ended = {"status": "succeeded", "finished_at": "2026-12-25T10:30:04.360Z", "elapsed_ms": 4260.0}

    assert refusals(JobStageEvent, stage_event(status="succeeded")) == [()]
    assert refusals(
        JobStageEvent, stage_event(**{k: v for k, v in ended.items() if k != "elapsed_ms"})
    ) == [()]
    assert refusals(
        JobStageEvent, stage_event(**{k: v for k, v in ended.items() if k != "finished_at"})
    ) == [()]
    assert JobStageEvent.model_validate(stage_event(**ended)).elapsed_ms == 4260.0


def test_a_stage_that_has_not_ended_does_not_say_when_it_ended() -> None:
    running = {"status": "started", "finished_at": "2026-12-25T10:30:04.360Z"}

    assert refusals(JobStageEvent, stage_event(**running)) == [()]
    assert JobStageEvent.model_validate(stage_event()).finished_at is None


def test_a_job_stage_event_is_refused_a_stage_or_a_state_outside_the_pipeline() -> None:
    assert refusals(JobStageEvent, stage_event(stage="cleanup")) == [("stage",)]
    assert refusals(JobStageEvent, stage_event(status="done")) == [("status",)]
    assert refusals(JobStageEvent, stage_event(started_at="")) == [("started_at",)]


def test_a_scheduler_patch_that_changes_nothing_is_refused() -> None:
    """An empty patch would write an Audit Record of a change that changed nothing."""
    assert refusals(SchedulerControlPatch, {}) == [()]
    assert refusals(SchedulerControlPatch, {"max_job_workers": None, "paused": None}) == [()]
    assert SchedulerControlPatch.model_validate({"paused": True}).paused is True


def test_a_scheduler_patch_is_refused_no_worker_at_all() -> None:
    assert refusals(SchedulerControlPatch, {"max_job_workers": 0}) == [("max_job_workers",)]


def test_an_engine_backend_status_that_cannot_run_says_why() -> None:
    """The workbench tells a user who asked for the containerized engine why it cannot have it;
    an unavailable backend with no reason would leave that unsaid."""
    assert "reason" in refusal_of(
        EngineBackendStatus, {"backend": "ns3_5g_lena", "available": False}
    )
    ready = EngineBackendStatus(backend=EngineBackendKind.PYTHON_REF, available=True)
    assert (ready.reason, ready.available) == (None, True)


# --------------------------------------------------------------------------
# The two seams: an algorithm offered to the comparison page, an engine that keeps checkpoints
# --------------------------------------------------------------------------


class PathSolver:
    """An algorithm plugin as a laboratory outside the platform writes one: a class with the one
    method the protocol asks for, and nothing of the platform's own."""

    def __init__(self) -> None:
        self.draws: list[float] = []

    def run_benchmark(
        self,
        inputs: AlgorithmBenchmarkInput,
        params: dict[str, Any],
        rng: DeterministicRng,
    ) -> AlgorithmBenchmarkResult:
        self.draws = [rng.random() for _ in range(2)]
        total = sum(self.draws)
        return AlgorithmBenchmarkResult(
            algorithm_id="path-solver",
            algorithm_version="0.3.0",
            metrics={"paths": AlgorithmMetric(value=total, origin="measured")},
            params=params,
            input=inputs,
        )


def test_an_algorithm_is_run_through_the_seam_with_an_input_its_parameters_and_a_seeded_rng() -> (
    None
):
    """The comparison page runs whatever algorithm plugin is registered through one signature.
    The same input, the same parameters and the same seed give the same result, on any host."""
    plugin: AlgorithmBenchmarkPlugin = PathSolver()
    inputs = AlgorithmBenchmarkInput(run_id="run-1")

    first = plugin.run_benchmark(inputs, {"order": 2}, SeededRng(7, "benchmark"))
    again = plugin.run_benchmark(inputs, {"order": 2}, SeededRng(7, "benchmark"))

    assert first == again
    assert (first.algorithm_id, first.params, first.input.run_id) == (
        "path-solver",
        {"order": 2},
        "run-1",
    )
    assert first.metrics["paths"].value > 0.0


class EngineWithCheckpoints(ReferenceDiscreteEventAdapter):
    """The Python engine as it will be once it keeps checkpoints: the engine it is, with the two
    methods by which an engine saves its state and takes it back."""

    time_s: float

    def save_checkpoint(self, out_path: Path) -> tuple[float, str]:
        state = canonical_json_bytes({"sim_time_s": self.time_s})
        out_path.write_bytes(state)
        return self.time_s, sha256_bytes(state)

    def load_checkpoint(self, checkpoint_path: Path, expected_sha256: str) -> float:
        state = checkpoint_path.read_bytes()
        if sha256_bytes(state) != expected_sha256:
            raise ArtifactIntegrityError("checkpoint content does not match its digest")
        self.time_s = float(json.loads(state)["sim_time_s"])
        return self.time_s


def test_an_engine_that_keeps_checkpoints_is_reached_as_any_engine_and_gives_back_its_state(
    tmp_path: Path,
) -> None:
    """A live edit is recomputed from the checkpoint before it. The engine is asked for one and
    hands back the time it was taken at and the digest of what it wrote; it takes a checkpoint
    back only when the content matches that digest."""
    engine = EngineWithCheckpoints()
    seam: CheckpointableEngineAdapter = engine
    engine.time_s = 12.0
    checkpoint = tmp_path / "checkpoint.json"

    taken_at, digest = seam.save_checkpoint(checkpoint)

    assert taken_at == 12.0
    assert digest == sha256_bytes(canonical_json_bytes({"sim_time_s": 12.0}))
    engine.time_s = 30.0
    assert seam.load_checkpoint(checkpoint, digest) == 12.0
    assert engine.time_s == 12.0
    with pytest.raises(ArtifactIntegrityError):
        seam.load_checkpoint(checkpoint, "0" * 64)

    # It is an engine like any other: the runner reaches it through the engine seam alone.
    as_an_engine: SimulationEngineAdapter = seam
    assert as_an_engine.engine_image_digest()


def methods_of(seam: type[Any]) -> set[str]:
    """The names a seam asks whoever implements it for, which are its public ones."""
    return {name for name in dir(seam) if not name.startswith("_")}


def test_an_engine_that_keeps_checkpoints_is_asked_for_two_things_more_than_any_engine() -> None:
    """Saving a checkpoint and loading one are all that the seam adds: everything else of it is
    the engine seam, so nothing that runs an engine needs to know which kind it holds."""
    engine_methods = methods_of(SimulationEngineAdapter)
    checkpoint_methods = methods_of(CheckpointableEngineAdapter)

    assert engine_methods < checkpoint_methods
    assert checkpoint_methods - engine_methods == {"save_checkpoint", "load_checkpoint"}


def test_an_algorithm_plugin_is_asked_for_one_thing() -> None:
    assert methods_of(AlgorithmBenchmarkPlugin) == {"run_benchmark"}


# --------------------------------------------------------------------------
# What the package exports
# --------------------------------------------------------------------------


def test_every_model_the_twin_the_realtime_and_the_constellation_contracts_define_is_exported() -> (
    None
):
    """A worker reaches a contract as ``wsim.contracts.TwinVenue``, and a constellation as
    ``wsim.contracts.Constellation``. A model defined in a module of the contracts but left out of
    the package's exports is one that import fails on, or that ``from wsim.contracts import *``
    does not bring."""
    import wsim.contracts as contracts
    import wsim.contracts.constellation as constellation
    import wsim.contracts.realtime as realtime
    import wsim.contracts.twin as twin

    for module in (twin, realtime, constellation):
        for name, cls in vars(module).items():
            if (
                isinstance(cls, type)
                and cls is not FrozenModel
                and issubclass(cls, FrozenModel)
                and cls.__module__ == module.__name__
            ):
                assert name in contracts.__all__, name
                assert getattr(contracts, name) is cls, name
    for name in (
        "EngineBackendKind",
        "VenueKind",
        "RealtimeEventType",
        "RealtimeSourceKind",
        "RealtimeEventStatus",
        "SiteBoundaryLockedError",
        "EngineUnavailableError",
        "AlgorithmBenchmarkPlugin",
        "CheckpointableEngineAdapter",
        # The Feeder Station a constellation has when it names none: a document, not a model.
        "PARK_FEEDER_STATION",
    ):
        assert name in contracts.__all__, name
    assert contracts.PARK_FEEDER_STATION is constellation.PARK_FEEDER_STATION


def test_a_session_opens_on_the_python_engine_in_windows_of_100_ms_unless_asked_otherwise() -> None:
    request = TwinSessionCreateRequest.model_validate({"bundle": SCENE_BUNDLE_JSON})

    assert (request.engine_backend, request.window_ms) == (EngineBackendKind.PYTHON_REF, 100)
    assert refusals(
        TwinSessionCreateRequest,
        {**request.model_dump(mode="json"), "engine_backend": "fortran"},
    ) == [("engine_backend",)]
    assert refusals(
        TwinSessionCreateRequest, {**request.model_dump(mode="json"), "window_ms": 0}
    ) == [("window_ms",)]


def test_a_poller_answer_names_its_headers_but_has_nowhere_to_say_what_they_hold() -> None:
    """A poller's authorization header carries a credential. The answer the console reads has
    a field for each header's name and no field that could hold a header's value, so that no
    route can return one by accident."""
    assert set(RealtimePollerResponse.model_fields) == {
        "poller_id",
        "stream_id",
        "url",
        "poll_interval_ms",
        "timeout_ms",
        "header_names",
        "enabled",
        "created_at",
        "updated_at",
    }
    answer = RealtimePollerResponse(
        poller_id="poller-1",
        stream_id="site-lab-01",
        url="https://collector.example/events",
        poll_interval_ms=1000.0,
        timeout_ms=2000,
        header_names=["Authorization"],
        created_at="2026-12-25T10:00:00.000Z",
        updated_at="2026-12-25T10:00:00.000Z",
    )

    assert "Authorization" in answer.model_dump_json()


# --------------------------------------------------------------------------
# A number that is not finite has no place in a twin contract
# --------------------------------------------------------------------------

#: A value that stands where a number goes, to be written as JSON text for a number Python
#: cannot write in the usual way.
NUMBER = "__A_NUMBER__"

TYPED_NUMBER_PLACEMENTS: list[tuple[str, type[BaseModel], Callable[[Any], dict[str, Any]]]] = [
    (
        "obstacle.position_m",
        TwinVenue,
        lambda v: {
            **VENUE_JSON,
            "obstacles": [{**VENUE_JSON["obstacles"][0], "position_m": [v, 0, 0]}],
        },
    ),
    (
        "obstacle.size_m",
        TwinVenue,
        lambda v: {
            **VENUE_JSON,
            "obstacles": [{**VENUE_JSON["obstacles"][0], "size_m": [40, 30, v]}],
        },
    ),
    (
        "obstacle.rotation_deg",
        TwinVenue,
        lambda v: {
            **VENUE_JSON,
            "obstacles": [{**VENUE_JSON["obstacles"][0], "rotation_deg": [0, v, 0]}],
        },
    ),
    (
        "obstacle.attenuation_db",
        TwinVenue,
        lambda v: {
            **VENUE_JSON,
            "obstacles": [{**VENUE_JSON["obstacles"][0], "attenuation_db": v}],
        },
    ),
    (
        "route.waypoints_m",
        TwinVenue,
        lambda v: {
            **VENUE_JSON,
            "routes": [
                {**VENUE_JSON["routes"][0], "waypoints_m": [[v, 20.0, 1.5], [380.0, 20.0, 1.5]]}
            ],
        },
    ),
    ("frame.stop_s", PlaybackFrame, lambda v: {**PLAYBACK_FRAME_JSON, "stop_s": v}),
    (
        "grid.height_m",
        CoverageGridSpec,
        lambda v: {"bounds_m": [0.0, 17.85, 0.0, 6.9], "step_m": 0.25, "height_m": v},
    ),
    ("field.values", CoverageFieldResponse, lambda v: field_payload(values=[[v, -84.0]])),
    ("delta.delta_db", CoverageDeltaResponse, lambda v: delta_payload(delta_db=[[v]])),
    (
        "poller.poll_interval_ms",
        RealtimePollerConfig,
        lambda v: {
            "poller_id": "p",
            "stream_id": "s",
            "url": "https://collector.example/events",
            "poll_interval_ms": v,
        },
    ),
]

#: The fields that hold whatever a collector, a scene or the console puts in them. A number in
#: one of these is checked nowhere by a field's type, so it is checked where it sits.
OPEN_NUMBER_PLACEMENTS: list[tuple[str, type[BaseModel], Callable[[Any], dict[str, Any]]]] = [
    (
        "event.payload, in a list",
        RealtimeEvent,
        lambda v: realtime_event(1, payload={"position_m": [8.25, v, 0.5]}),
    ),
    (
        "event.payload, in a list of objects",
        RealtimeEvent,
        lambda v: realtime_event(1, payload={"neighbors": [{"cell_id": "c1", "rsrp_dbm": v}]}),
    ),
    (
        "entity.payloads",
        RealtimeEntityState,
        lambda v: {
            "node_id": "dog-01",
            "stream_id": "s",
            "status": "live",
            "payloads": {"kinematics": {"speed_mps": v}},
        },
    ),
    (
        "action.params",
        TimelineAction,
        lambda v: {
            "action_id": "a",
            "kind": "move",
            "at_s": 0.0,
            "target_id": "n",
            "params": {"path": [[v]]},
        },
    ),
    (
        "snapshot.state",
        TwinSnapshot,
        lambda v: {
            "snapshot_id": "s",
            "name": "Halfway",
            "session_id": "session-1",
            "state": {"camera": {"azimuth_deg": v}},
        },
    ),
    (
        "edit.value",
        LiveEditPatch,
        lambda v: {
            "target_kind": "obstacle",
            "target_id": "partition",
            "field": "size_m",
            "value": [0.2, 6.9, v],
        },
    ),
    (
        "estimate.estimate",
        TwinLiveEditEstimateResponse,
        lambda v: {
            "session_id": "session-1",
            "edit_seq": 1,
            "job_id": "job-1",
            "estimate": {"dog-01": {"sinr_db": v}},
        },
    ),
    (
        "result.params",
        AlgorithmBenchmarkResult,
        lambda v: {"algorithm_id": "mc-fm", "algorithm_version": "1.0.0", "params": {"order": v}},
    ),
    (
        "call.request_summary",
        JobStageEvent,
        lambda v: {
            "event_id": 1,
            "job_id": "job-1",
            "stage": "engine_run",
            "status": "started",
            "started_at": "2026-12-25T10:30:00.000Z",
            "request_summary": {"window_ms": v},
        },
    ),
]

NOT_FINITE = [("NaN", "NaN"), ("Infinity", "Infinity"), ("-Infinity", "-Infinity")]


def written_as_json(payload: dict[str, Any], token: str) -> str:
    """``payload`` as JSON text with the number placeholder written as ``token``, the way Python
    writes a float that is not finite."""
    return json.dumps(payload).replace(f'"{NUMBER}"', token)


def delta_payload(**changes: Any) -> dict[str, Any]:
    return {
        "baseline_field_id": "rt-2g4",
        "field_id": "rt-2g4-on-3",
        "grid": {"bounds_m": [0.0, 17.85, 0.0, 6.9], "step_m": 0.25},
        "delta_db": [[0.0, 0.2], [3.1, 6.0]],
        "mean_delta_db": 2.48,
        "min_delta_db": 0.0,
        "max_delta_db": 6.0,
        **changes,
    }


NUMBER_PLACEMENTS = TYPED_NUMBER_PLACEMENTS + OPEN_NUMBER_PLACEMENTS


@pytest.mark.parametrize("placement", NUMBER_PLACEMENTS, ids=lambda item: item[0])
@pytest.mark.parametrize(
    ("name", "value"), [("NaN", math.nan), ("Infinity", math.inf), ("-Infinity", -math.inf)]
)
def test_a_number_that_is_not_finite_is_refused_wherever_it_sits(
    placement: tuple[str, type[BaseModel], Callable[[Any], dict[str, Any]]],
    name: str,
    value: float,
) -> None:
    """A number that is NaN or infinite compares with nothing and sorts nowhere: a position, a
    reading or a duration that held one would say nothing, and a canonical digest would depend
    on how a writer spelled it. Python writes such a number into a model as plainly as any
    other, so the model refuses it."""
    _, model, put = placement

    with pytest.raises(ValidationError) as refused:
        model.model_validate(put(value))

    assert "finite" in str(refused.value.errors()[0]["msg"]).lower(), name


@pytest.mark.parametrize("placement", NUMBER_PLACEMENTS, ids=lambda item: item[0])
@pytest.mark.parametrize(("name", "token"), NOT_FINITE)
def test_a_number_that_is_not_finite_is_refused_in_the_json_text_a_model_is_read_from(
    placement: tuple[str, type[BaseModel], Callable[[Any], dict[str, Any]]],
    name: str,
    token: str,
) -> None:
    """JSON has no way to write such a number, yet the text ``NaN`` is read as one. It is
    refused as the model is read, and not stored to fail later at a comparison or a digest."""
    _, model, put = placement

    with pytest.raises(ValidationError) as refused:
        model.model_validate_json(written_as_json(put(NUMBER), token))

    assert "finite" in str(refused.value.errors()[0]["msg"]).lower(), name


@pytest.mark.parametrize(
    "model",
    [
        VenueObstacle,
        VenueRoute,
        PlaybackFrame,
        CoverageGridSpec,
        CoverageFieldResponse,
        CoverageDeltaResponse,
        RealtimePollerConfig,
    ],
    ids=lambda cls: cls.__name__,
)
def test_a_model_that_refuses_a_number_that_is_not_finite_still_takes_the_others(
    model: type[BaseModel],
) -> None:
    """A valid value is written to JSON text and read back as the same value."""
    sample = COVERED[model]

    assert model.model_validate_json(sample.model_dump_json()) == sample


def test_every_model_of_the_twin_contracts_refuses_a_number_that_is_not_finite() -> None:
    """The rule is a property of the base every twin contract shares, so that a model added
    later has it without being remembered. A model of the gateway that carries a twin contract
    is one of them: an answer is read back by the console, and a request comes from it."""
    import wsim.contracts as contracts
    import wsim.contracts.gateway_api as gateway_api
    import wsim.contracts.realtime as realtime
    import wsim.contracts.twin as twin

    def models_of(module: Any) -> list[type[Any]]:
        return [
            cls
            for cls in vars(module).values()
            if isinstance(cls, type)
            and hasattr(cls, "model_fields")
            and cls.__module__ == module.__name__
            and cls.__name__ != "TwinFrozenModel"
        ]

    of_the_twin = [*(models_of(twin)), *(models_of(realtime))]
    of_the_gateway = [
        cls
        for name, cls in vars(gateway_api).items()
        if isinstance(cls, type)
        and cls.__module__ == gateway_api.__name__
        and name.startswith(
            ("Twin", "Coverage", "Algorithm", "Realtime", "Terminology", "EngineBackend")
        )
    ]

    assert len(of_the_twin) == 56
    assert len(of_the_gateway) == 28
    for cls in [*of_the_twin, *of_the_gateway]:
        assert issubclass(cls, contracts.TwinFrozenModel), cls.__name__


def test_the_base_of_the_twin_contracts_is_frozen_and_refuses_a_field_it_does_not_know() -> None:
    """The base keeps what every frozen contract has: nothing in it can be changed after it is
    made, and a field it does not declare is refused."""
    with pytest.raises(ValidationError):
        TwinFrozenModel(not_a_field_of_this_model=1)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        TwinFrozenModel.model_construct(not_a_field_of_this_model=1).__setattr__("x", 1)


# --------------------------------------------------------------------------
# The scene library: saved scenes, apart from the sessions that work on them
# --------------------------------------------------------------------------


def save_scene(
    conn: sqlite3.Connection,
    bundle_id: str = "lab-patrol",
    venue_version: str = "1.0.0",
    digest: str = "a" * 64,
    owner: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO twin_scene_bundles (bundle_id, name, venue_id, venue_version, sha256,"
        " scene_json, owner_user_id)"
        " VALUES (?, 'Laboratory: AGV patrol', 'lab', ?, ?, '{}', ?)",
        (bundle_id, venue_version, digest, owner),
    )


def test_a_saved_scene_belongs_to_a_stored_version_of_a_venue_and_to_a_registered_user() -> None:
    """A scene is saved for a venue the store holds: one saved against a version that is not
    there would open on nothing. It belongs to the user who saved it, unless the platform
    ships it."""
    conn = sqlite3.connect(":memory:")
    store_schema(conn)

    with pytest.raises(sqlite3.IntegrityError):
        save_scene(conn, venue_version="9.9.9")
    conn.execute(
        "INSERT INTO venues (venue_id, version, kind, name, sha256, venue_json)"
        " VALUES ('lab', '1.0.0', 'indoor_lab', 'Laboratory', ?, '{}')",
        ("b" * 64,),
    )
    with pytest.raises(sqlite3.IntegrityError):
        save_scene(conn, owner="missing-user")
    conn.execute("INSERT INTO users (user_id, username, password_hash) VALUES ('u1', 'alice', 'h')")
    save_scene(conn, owner="u1")
    with pytest.raises(sqlite3.IntegrityError):
        save_scene(conn)  # a bundle_id names one saved scene

    # The same scene may be saved under another name: its digest is what finds it by.
    save_scene(conn, bundle_id="lab-patrol-again")
    assert conn.execute("SELECT count(*) FROM twin_scene_bundles").fetchone()[0] == 2


def test_a_saved_scene_is_found_by_its_venue_its_owner_and_its_digest() -> None:
    """The scene library lists the scenes of one version of a venue and of one user, and finds
    a saved scene again by the digest of what is being saved: each is a read that goes through
    a column, and each column leads an index."""
    conn = sqlite3.connect(":memory:")
    store_schema(conn)

    def columns_of(index: str) -> list[str]:
        return [row[2] for row in conn.execute(f"PRAGMA index_info({index})").fetchall()]

    assert columns_of("idx_twin_scene_bundles_venue") == ["venue_id", "venue_version"]
    assert columns_of("idx_twin_scene_bundles_owner") == ["owner_user_id"]
    assert columns_of("idx_twin_scene_bundles_sha256") == ["sha256"]


def test_a_store_on_disk_from_before_the_scene_library_gains_its_table_and_keeps_what_it_held(
    tmp_path: Path,
) -> None:
    """A store opened on a host that ran the release before the scene library has that release's
    tables on disk. The schema file is applied when the store opens, as it always is: the
    library's table is added, and the sessions and venues already there are as they were. A
    database of that release is made here by applying the schema file and removing the one table
    it did not have."""
    path = tmp_path / "authority.sqlite3"
    conn = sqlite3.connect(path)
    store_schema(conn)
    conn.executescript("DROP TABLE twin_scene_bundles;")
    conn.execute(
        "INSERT INTO venues (venue_id, version, kind, name, sha256, venue_json)"
        " VALUES ('lab', '1.0.0', 'indoor_lab', 'Laboratory', ?, '{}')",
        ("b" * 64,),
    )
    conn.execute(
        "INSERT INTO twin_sessions (session_id, venue_id, venue_version, scenario_id, scene_json)"
        " VALUES ('session-1', 'lab', '1.0.0', 'laboratory', '{}')"
    )
    conn.commit()
    assert "twin_scene_bundles" not in tables_of(conn)
    conn.close()

    reopened = sqlite3.connect(path)
    store_schema(reopened)

    assert tables_of(reopened) == set(STORE_TABLES)
    assert reopened.execute(
        "SELECT session_id, venue_id, scenario_id FROM twin_sessions"
    ).fetchall() == [("session-1", "lab", "laboratory")]
    with pytest.raises(sqlite3.IntegrityError):
        save_scene(reopened, venue_version="9.9.9")
    save_scene(reopened)
    assert reopened.execute("SELECT bundle_id FROM twin_scene_bundles").fetchall() == [
        ("lab-patrol",)
    ]
    reopened.close()
