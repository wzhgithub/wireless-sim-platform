/**
 * Fixtures of the job pipeline's answers, in the exact JSON the contracts of
 * `wsim/contracts/twin.py` document and the recorder of `wsim/scheduler/pipeline.py` writes: the
 * call records of a job through the six stages of the pipeline, the scheduler as its
 * administrator's page reads it, and a run's manifest with the plugins it locked.
 */

import type { JobStageEventJson, JobStageName } from "../api/types"
import type { JobResource } from "../../pages/jobs/jobsApi"
import { runManifestFixture } from "../../testing/jobFixtures"

export const PIPELINE_STAGE_NAMES: readonly JobStageName[] = [
  "gateway_ingest",
  "compile_validate",
  "materialize",
  "engine_run",
  "analyze_verify",
  "archive",
]

/** One call record, as the recorder writes it while the stage really runs. */
export function stageEventFixture(overrides: Partial<JobStageEventJson> = {}): JobStageEventJson {
  return {
    event_id: 1,
    job_id: "job-1",
    run_id: "run-1",
    trace_id: "trace-1",
    stage: "gateway_ingest",
    status: "succeeded",
    api_path: "/api/v1/jobs",
    started_at: "2026-12-26T02:00:00.100000Z",
    finished_at: "2026-12-26T02:00:00.112000Z",
    elapsed_ms: 12,
    request_summary: {},
    response_summary: {},
    ...overrides,
  }
}

interface JobShape {
  readonly jobId: string
  readonly runId: string | null
  readonly traceId: string
  /** How many of the six stages left a record that ended. */
  readonly through: number
  /** The stage after those is still running, and has a record that has not ended. */
  readonly running?: boolean
  readonly minute: string
}

/** What each stage of a single run was given and answered, as the recorder summarises it. */
function summariesOf(stage: JobStageName, job: JobShape): Pick<JobStageEventJson, "api_path" | "request_summary" | "response_summary"> {
  const base = { api_path: "", request_summary: {}, response_summary: {} }
  switch (stage) {
    case "gateway_ingest":
      return {
        api_path: "/api/v1/jobs",
        request_summary: { job_kind: "single_run", scenario_id: "high-speed-hetero", scenario_sha256: "a".repeat(64), engine_backend: "python_ref", parent_run_id: null, venue_ref: "high-speed-hetero@1.0.0", window_ms: 100, session_id: null, edit_seq: null },
        response_summary: { job_id: job.jobId, status: "pending" },
      }
    case "compile_validate":
      return { ...base, request_summary: { parent_run_id: null }, response_summary: { build_plan_digest: "b".repeat(64), materialized_ir_count: 2, locked_plugins: 3, control_instances: 1 } }
    case "materialize":
      return { ...base, request_summary: { plugins: ["plugins_examples.geometry_propagation"] }, response_summary: { computed: 2, served_from_cache: 0 } }
    case "engine_run":
      return { ...base, request_summary: { phase: "run" }, response_summary: { state: "results_collected" } }
    case "analyze_verify":
      // A credential is never kept in a call record: the gateway writes its mark in the place of the value.
      return { ...base, request_summary: { phase: "traces" }, response_summary: { records_verified: 1200, authorization: "[redacted]" } }
    default:
      return { ...base, request_summary: { phase: "manifest" }, response_summary: { run_id: job.runId, runner_state: "succeeded", build_plan_digest: "b".repeat(64), artifacts: ["packet_trace", "event_trace"] } }
  }
}

/** The call records of one job, oldest first: `through` stages that ended, and one still running when asked. */
export function jobEventsFixture(job: JobShape): JobStageEventJson[] {
  return PIPELINE_STAGE_NAMES.flatMap((stage, index) => {
    const ended = index < job.through
    const running = job.running === true && index === job.through
    if (!ended && !running) {
      return []
    }
    const second = String(index + 1).padStart(2, "0")
    return [
      stageEventFixture({
        event_id: Number(`${job.minute}${String(index + 1).padStart(2, "0")}`),
        job_id: job.jobId,
        // The records of a job share its run id once there is one: a finished job's all do.
        run_id: job.through === 6 ? job.runId : null,
        trace_id: job.traceId,
        stage,
        status: ended ? "succeeded" : "started",
        started_at: `2026-12-26T02:${job.minute}:${second}.000000Z`,
        finished_at: ended ? `2026-12-26T02:${job.minute}:${second}.500000Z` : null,
        elapsed_ms: ended ? 500 + index * 137.25 : null,
        ...summariesOf(stage, job),
      }),
    ]
  })
}

/** A finished job and one still in its engine run, as `GET /api/v1/twin/pipeline/events` lists them. */
export function pipelineEventsFixture(): JobStageEventJson[] {
  return [
    ...jobEventsFixture({ jobId: "job-1", runId: "run-1", traceId: "trace-1", through: 6, minute: "00" }),
    ...jobEventsFixture({ jobId: "job-2", runId: "run-2", traceId: "trace-2", through: 3, running: true, minute: "01" }),
  ]
}

/** The job scheduler as `GET /api/v1/admin/scheduler` answers it (`SchedulerAdminStatus`). */
export function schedulerStatusFixture(overrides: Partial<Record<string, number | boolean | null>> = {}): Record<string, number | boolean | null> {
  return {
    max_job_workers: 2,
    paused: false,
    jobs_pending: 0,
    jobs_running: 1,
    gpu_worker_slots: 1,
    gpu_slots_in_use: null,
    active_workers: 1,
    ...overrides,
  }
}

/** The job a diagnostic step queues, as `POST /api/v1/admin/scheduler/diagnostic-step` answers it. */
export function diagnosticJobFixture(overrides: Partial<JobResource> = {}): JobResource {
  return {
    job_id: "job-diag",
    idempotency_key: "diagnostic:usr-admin:9f2c",
    job_kind: "single_run",
    status: "pending",
    target_ref_id: "",
    submitted_host: "gateway-diagnostic",
    error_code: null,
    result: {},
    submitted_by_user_id: "usr-admin",
    ...overrides,
  }
}

/** A plugin a run locked, as a run's manifest lists it (`LockedPlugin`). */
export interface LockedPluginJson {
  readonly plugin_id: string
  readonly version: string
  readonly kind: string
  readonly manifest_sha256: string
  readonly dependencies_lock_hash: string
}

/** The manifest of a run with the plugins it locked; a control policy among them when `policy` names one. */
export function lockedRunManifestFixture(
  runId: string,
  policy: { readonly pluginId: string; readonly version: string } | null = null,
) {
  return {
    ...runManifestFixture({ run_id: runId }),
    locked_plugins: [
      { plugin_id: "plugins_examples.twin_window_analyzer", version: "1.0.0", kind: "analyzer", manifest_sha256: "c".repeat(64), dependencies_lock_hash: "d".repeat(64) },
      ...(policy === null
        ? []
        : [{ plugin_id: policy.pluginId, version: policy.version, kind: "control_policy", manifest_sha256: "e".repeat(64), dependencies_lock_hash: "f".repeat(64) }]),
    ],
  }
}
