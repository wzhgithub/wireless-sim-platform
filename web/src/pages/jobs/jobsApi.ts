/**
 * The 作业 domain: the gateway's job answers as the console reads them, the paths
 * the job pages send and link, and the small readers that pull a finished job's
 * product (its run, its experiment, its error) out of the job's result — plus
 * the Chinese labels a user sees. The shapes mirror `wsim/contracts/gateway_api.py`
 * (`JobResponse`) and what the gateway's service records in `result`; a field the
 * gateway does not answer yet (`created_at`) is typed optional and shown as a dash.
 */

import type { GatewayClient } from "../../api/gatewayClient"
import type { Tone } from "../../ui/kit"

export type JobKindJson = "single_run" | "experiment" | "reproduce"
export type JobStatusJson = "pending" | "running" | "succeeded" | "failed" | "cancelled"
export type ReplayModeJson = "action_log_replay" | "live_reexec"

/** One job as GET /api/v1/jobs and GET /api/v1/jobs/{job_id} answer. */
export interface JobResource {
  readonly job_id: string
  readonly idempotency_key: string
  readonly job_kind: JobKindJson
  readonly status: JobStatusJson
  /** The scenario, run or experiment the job targets; empty for a submitted single run. */
  readonly target_ref_id: string
  readonly submitted_host: string
  readonly error_code: string | null
  /** What the job produced or stopped on; see the readers below. */
  readonly result: Readonly<Record<string, unknown>>
  /** The user the job belongs to; null only for a job of the pre-console era. */
  readonly submitted_by_user_id: string | null
  /** When the job was submitted. The gateway's listing does not answer it yet. */
  readonly created_at?: string
}

/** The refusal a failed job stopped on, as its result carries it. */
export interface ErrorEnvelopeJson {
  readonly error_code: string
  readonly message: string
  readonly details: Readonly<Record<string, unknown>>
}

// -- paths -------------------------------------------------------------------

export interface JobsQuery {
  readonly status?: JobStatusJson
  readonly limit?: number
  /** The previous page's last job_id; only older jobs come back. */
  readonly before?: string
}

/** The jobs listing path, with its query in a fixed order. */
export function jobsPath(query: JobsQuery = {}): string {
  const params: string[] = []
  if (query.status !== undefined) {
    params.push(`status=${query.status}`)
  }
  if (query.limit !== undefined) {
    params.push(`limit=${query.limit}`)
  }
  if (query.before !== undefined) {
    params.push(`before=${encodeURIComponent(query.before)}`)
  }
  return params.length === 0 ? "/api/v1/jobs" : `/api/v1/jobs?${params.join("&")}`
}

/** The gateway path of one job. */
export function jobResourcePath(jobId: string): string {
  return `/api/v1/jobs/${jobId}`
}

/** The gateway path that reproduces one run. */
export function reproducePath(runId: string): string {
  return `/api/v1/runs/${runId}/reproduce`
}

/** The console's own route of one job's page. */
export function jobPagePath(jobId: string): string {
  return `/jobs/${jobId}`
}

/** The console's own route of one run's page. */
export function runPagePath(runId: string): string {
  return `/runs/${runId}`
}

/** The console's own route of one experiment's page. */
export function experimentPagePath(experimentId: string): string {
  return `/experiments/${experimentId}`
}

// -- requests ----------------------------------------------------------------

/** One page of the user's jobs, newest first. */
export async function fetchJobsPage(client: GatewayClient, query: JobsQuery = {}): Promise<JobResource[]> {
  return client.request<JobResource[]>("GET", jobsPath(query))
}

/** One job of the signed-in user; another user's is the same 404 an unknown one gets. */
export async function fetchJob(client: GatewayClient, jobId: string): Promise<JobResource> {
  return client.request<JobResource>("GET", jobResourcePath(jobId))
}

/** Asks the gateway to reproduce one run; answers the new job, still pending. */
export async function submitReproduction(
  client: GatewayClient,
  runId: string,
  replayMode: ReplayModeJson,
): Promise<JobResource> {
  return client.request<JobResource>("POST", reproducePath(runId), { replay_mode: replayMode })
}

// -- what a job's result carries ----------------------------------------------

/** The run a finished single-run or reproduction job produced, or null. */
export function jobRunId(job: JobResource): string | null {
  const runId = job.result["run_id"]
  return typeof runId === "string" ? runId : null
}

/** The scenario the job ran, once the gateway knows it, or null while it runs. */
export function jobScenarioId(job: JobResource): string | null {
  const scenarioId = job.result["scenario_id"]
  return typeof scenarioId === "string" ? scenarioId : null
}

/** The experiment an experiment job belongs to: its target from submission on. */
export function jobExperimentId(job: JobResource): string | null {
  return job.job_kind === "experiment" && job.target_ref_id !== "" ? job.target_ref_id : null
}

/** The refusal a failed job stopped on, or null. */
export function jobError(job: JobResource): ErrorEnvelopeJson | null {
  const error = job.result["error"]
  if (typeof error !== "object" || error === null) {
    return null
  }
  const envelope = error as Readonly<Record<string, unknown>>
  if (typeof envelope["error_code"] !== "string" || typeof envelope["message"] !== "string") {
    return null
  }
  const details =
    typeof envelope["details"] === "object" && envelope["details"] !== null
      ? (envelope["details"] as Readonly<Record<string, unknown>>)
      : {}
  return { error_code: envelope["error_code"], message: envelope["message"], details }
}

/** One experiment report's summary, as an experiment job's result carries it. */
export interface ExperimentSummaryJson {
  readonly experiment_id: string
  readonly status: string
  readonly scenario_id: string
  readonly run_count: number
  readonly succeeded: number
  readonly failed: number
}

/** The experiment summary a finished experiment job carries, or null. */
export function jobExperimentSummary(job: JobResource): ExperimentSummaryJson | null {
  if (jobExperimentId(job) === null) {
    return null
  }
  const result = job.result
  return {
    experiment_id: job.target_ref_id,
    status: typeof result["status"] === "string" ? result["status"] : "",
    scenario_id: jobScenarioId(job) ?? "",
    run_count: typeof result["run_count"] === "number" ? result["run_count"] : 0,
    succeeded: typeof result["succeeded"] === "number" ? result["succeeded"] : 0,
    failed: typeof result["failed"] === "number" ? result["failed"] : 0,
  }
}

// -- whether a job still needs watching ---------------------------------------

/** A job the page should keep asking about: it has not ended yet. */
export function isActiveJob(job: JobResource): boolean {
  return job.status === "pending" || job.status === "running"
}

// -- the labels a user reads ---------------------------------------------------

/** The Chinese name of a job's kind. */
export function jobKindLabel(kind: JobKindJson): string {
  const labels: Readonly<Record<JobKindJson, string>> = {
    single_run: "单次运行",
    experiment: "试验",
    reproduce: "复现运行",
  }
  return labels[kind]
}

/** The Chinese name of a job's status. */
export function jobStatusLabel(status: JobStatusJson): string {
  const labels: Readonly<Record<JobStatusJson, string>> = {
    pending: "排队中",
    running: "运行中",
    succeeded: "已完成",
    failed: "失败",
    cancelled: "已取消",
  }
  return labels[status]
}

/** The colour a job's state is shown in — the listing's and the detail page's, so a status reads the same on both. */
export const TONE_OF_JOB_STATUS: Readonly<Record<JobStatusJson, Tone>> = {
  pending: "warning",
  running: "processing",
  succeeded: "success",
  failed: "error",
  cancelled: "neutral",
}

/** The Chinese name of a replay mode. */
export function replayModeLabel(mode: ReplayModeJson): string {
  const labels: Readonly<Record<ReplayModeJson, string>> = {
    action_log_replay: "按记录回放控制决策",
    live_reexec: "重新执行仿真",
  }
  return labels[mode]
}
