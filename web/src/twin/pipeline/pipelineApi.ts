/**
 * The job pipeline's door to the gateway (feature 54): the call records a job leaves through the
 * six stages of the platform's real work, their export, and — an Administrator's alone — the job
 * scheduler's state and controls and the smallest job there is.
 *
 * Each request goes through the console's own {@link GatewayClient.request}, so it carries the
 * session's credentials and the CSRF header, and every refusal comes back as one typed error. The
 * scheduler's routes refuse anyone but an Administrator with 403 and write the refused attempt
 * down, so a page asks them only for an Administrator.
 */

import { GatewayError } from "../../api/gatewayClient"
import type { GatewayClient } from "../../api/gatewayClient"
import type { JobResource } from "../../pages/jobs/jobsApi"
import type { JobStageEventJson, SchedulerControlStatusJson } from "../api/types"

export const PIPELINE_EVENTS_PATH = "/api/v1/twin/pipeline/events"
export const SCHEDULER_PATH = "/api/v1/admin/scheduler"
export const DIAGNOSTIC_STEP_PATH = "/api/v1/admin/scheduler/diagnostic-step"

/** What narrows the call records to one chain: a job, the run it made, or its trace. Blank values name nothing. */
export interface TraceFilter {
  readonly job_id?: string
  readonly run_id?: string
  readonly trace_id?: string
}

/** The filter as a route's query, in a fixed order; a value that is blank names nothing. */
function traceQuery(filter: TraceFilter): string {
  const pairs = [["job_id", filter.job_id], ["run_id", filter.run_id], ["trace_id", filter.trace_id]].flatMap(
    ([name, value]) => (value === undefined || value.trim() === "" ? [] : [`${name}=${encodeURIComponent(value.trim())}`]),
  )
  return pairs.join("&")
}

/** Where a chain's call records are read. */
export function pipelineEventsPath(filter: TraceFilter = {}): string {
  const query = traceQuery(filter)
  return query === "" ? PIPELINE_EVENTS_PATH : `${PIPELINE_EVENTS_PATH}?${query}`
}

/** Where a chain's call records are exported from, as CSV or as JSON. */
export function pipelineExportPath(format: "csv" | "json", filter: TraceFilter = {}): string {
  const query = traceQuery(filter)
  return `${PIPELINE_EVENTS_PATH}/export?format=${format}${query === "" ? "" : `&${query}`}`
}

/** The call records of the jobs the signed-in user submitted (every job for an Administrator), oldest first. */
export function fetchPipelineEvents(client: GatewayClient, filter: TraceFilter = {}): Promise<JobStageEventJson[]> {
  return client.request<JobStageEventJson[]>("GET", pipelineEventsPath(filter))
}

/** What the gateway's JSON export of the call records carries: the records whole, with their digest. */
export interface PipelineExportJson {
  readonly format: string
  readonly record_count: number
  readonly records_sha256: string
  readonly records: readonly JobStageEventJson[]
}

/** The gateway's own export of a chain's call records, as one JSON document. */
export function fetchPipelineExportJson(client: GatewayClient, filter: TraceFilter = {}): Promise<PipelineExportJson> {
  return client.request<PipelineExportJson>("GET", pipelineExportPath("json", filter))
}

/**
 * Asks the gateway for its export of a chain's call records as CSV.
 *
 * The console's client answers a request with JSON and nothing else, and a CSV is not JSON: the
 * gateway's CSV comes back to the page as the client's typed word for a body it cannot read, at
 * the status the gateway answered. That word is not a refusal — {@link isUnreadableAnswer} tells it
 * from one — and the page then writes the CSV itself from the same records.
 */
export async function fetchPipelineExportCsv(client: GatewayClient, filter: TraceFilter = {}): Promise<string> {
  return client.request<string>("GET", pipelineExportPath("csv", filter))
}

/** Whether the gateway answered a request with a body the console's client cannot read — the CSV that was asked for — and not with a refusal. */
export function isUnreadableAnswer(error: unknown): boolean {
  return error instanceof GatewayError && error.status >= 200 && error.status < 300 && error.code === ""
}

/** The job scheduler as its administrator's page reads it: the control status of the frozen contract, and how many workers hold a job. */
export interface SchedulerAdminStatusJson extends SchedulerControlStatusJson {
  readonly active_workers: number
}

/** The scheduler as it stands. An Administrator's alone: anyone else is refused with 403. */
export function fetchSchedulerStatus(client: GatewayClient): Promise<SchedulerAdminStatusJson> {
  return client.request<SchedulerAdminStatusJson>("GET", SCHEDULER_PATH)
}

/** What is changed about the scheduler. A field left out is left as it is; one of them is given. */
export interface SchedulerPatch {
  readonly max_job_workers?: number
  readonly paused?: boolean
}

/**
 * Sets how many jobs run at once, or pauses or resumes the scheduler. The route reads its body
 * strictly: `max_job_workers` must be a JSON number that is a whole number from 1 to 32, and
 * `paused` a JSON boolean; anything else is a 400 and changes nothing.
 */
export function patchScheduler(client: GatewayClient, patch: SchedulerPatch): Promise<SchedulerAdminStatusJson> {
  return client.request<SchedulerAdminStatusJson>("PATCH", SCHEDULER_PATH, patch)
}

/** Queues the smallest job there is — one short run of two nodes — so that the pipeline is seen whole. An Administrator's alone. */
export function triggerDiagnosticStep(client: GatewayClient): Promise<JobResource> {
  return client.request<JobResource>("POST", DIAGNOSTIC_STEP_PATH)
}
