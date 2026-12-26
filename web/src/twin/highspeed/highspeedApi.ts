/**
 * The high-speed workbench's door to the gateway (features 48 and 71): the preset of the corridor,
 * the scene library the factory's demonstrations are read from, the session a run opens and the job
 * it queues, and two runs set side by side.
 *
 * Each request goes through the console's own {@link GatewayClient.request}, so it carries the
 * session's credentials and the CSRF header, and every refusal comes back as one typed error. A
 * session asked of an engine the host cannot run is refused by the gateway with 503
 * `ENGINE_UNAVAILABLE`, and a job that names such an engine is left on record as cancelled with
 * that code: the containerized engine never silently gives way to the Python one.
 */

import type { GatewayClient } from "../../api/gatewayClient"
import type { JobResource } from "../../pages/jobs/jobsApi"
import { fetchJob } from "../../pages/jobs/jobsApi"
import type {
  EngineBackendKind,
  TwinSceneBundleJson,
  TwinSceneBundleListResponseJson,
  TwinSceneBundleResponseJson,
  TwinSessionResponseJson,
} from "../api/types"

export const HIGH_SPEED_PRESET_PATH = "/api/v1/twin/presets/high-speed-heterogeneous"
export const SCENES_PATH = "/api/v1/twin/scenes"
export const SESSIONS_PATH = "/api/v1/twin/sessions"
export const COMPARE_RUNS_PATH = "/api/v1/twin/compare"

/** The standard preset: twenty base stations and a thousand heterogeneous terminals over sixty seconds. */
export function fetchHighSpeedPreset(client: GatewayClient): Promise<TwinSceneBundleResponseJson> {
  return client.request<TwinSceneBundleResponseJson>("GET", HIGH_SPEED_PRESET_PATH)
}

/** The scene library, narrowed to one venue when `venueId` names one. */
export function fetchScenes(client: GatewayClient, venueId?: string): Promise<TwinSceneBundleListResponseJson> {
  return client.request<TwinSceneBundleListResponseJson>("GET", venueId === undefined ? SCENES_PATH : `${SCENES_PATH}?venue_id=${encodeURIComponent(venueId)}`)
}

/** One saved scene, with everything it holds. */
export function fetchScene(client: GatewayClient, bundleId: string): Promise<TwinSceneBundleResponseJson> {
  return client.request<TwinSceneBundleResponseJson>("GET", `${SCENES_PATH}/${encodeURIComponent(bundleId)}`)
}

export interface OpenSessionRequest {
  readonly bundle: TwinSceneBundleJson
  readonly engineBackend: EngineBackendKind
  readonly windowMs: number
}

/** Opens a twin session on a scene, on the engine asked for. One this host cannot run is a 503 and no session. */
export function openSession(client: GatewayClient, request: OpenSessionRequest): Promise<TwinSessionResponseJson> {
  return client.request<TwinSessionResponseJson>("POST", SESSIONS_PATH, {
    bundle: request.bundle,
    engine_backend: request.engineBackend,
    window_ms: request.windowMs,
  })
}

/** Queues the run of a session's scene. Answers the job, still pending. */
export function runSession(client: GatewayClient, sessionId: string): Promise<JobResource> {
  return client.request<JobResource>("POST", `${SESSIONS_PATH}/${encodeURIComponent(sessionId)}/run`)
}

/** The job as it stands. A job of another user is the same 404 an unknown one gets. */
export function readJob(client: GatewayClient, jobId: string): Promise<JobResource> {
  return fetchJob(client, jobId)
}

/** One run as the comparison table reads it (`RunComparison`). */
export interface RunComparisonJson {
  readonly run_id: string
  readonly scenario_id: string
  readonly engine_backend: string
  readonly confidence_level: string
  /** What the run measured, by the name of the quantity; null where it has no value for one. */
  readonly metrics: Readonly<Record<string, number | null>>
  readonly unit: Readonly<Record<string, string>>
}

/** One quantity of one run against the baseline's (`MetricDelta`). */
export interface MetricDeltaJson {
  readonly metric: string
  readonly baseline: number | null
  readonly value: number | null
  /** The difference; null when either run has no value for the quantity. */
  readonly delta: number | null
  readonly unit: string
}

/** Several runs on one table, each with its distance from the baseline (`CompareRunsResponse`). */
export interface CompareRunsResponseJson {
  readonly baseline_run_id: string
  readonly runs: readonly RunComparisonJson[]
  readonly deltas: Readonly<Record<string, readonly MetricDeltaJson[]>>
  /** Whether every run was made on the same engine backend and with the same confidence. */
  readonly comparable: boolean
}

export interface CompareRunsRequest {
  readonly run_ids: readonly string[]
  readonly baseline_run_id?: string | null
}

/** Puts runs side by side, each against a baseline, from what each archived: no estimate in it. */
export function compareRuns(client: GatewayClient, request: CompareRunsRequest): Promise<CompareRunsResponseJson> {
  return client.request<CompareRunsResponseJson>("POST", COMPARE_RUNS_PATH, {
    run_ids: request.run_ids,
    ...(request.baseline_run_id === undefined || request.baseline_run_id === null ? {} : { baseline_run_id: request.baseline_run_id }),
  })
}
