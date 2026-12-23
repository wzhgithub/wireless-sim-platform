/**
 * The 运行 domain the result pages share: the gateway's run answers as the console
 * reads them (the manifest, the metrics, the chart data, the control decisions),
 * the paths those live at and the raw files download from, the Chinese labels of
 * the values a run carries, and the one request the gateway client cannot send —
 * reading a download's checksum from its ETag header — as a helper of its own.
 *
 * The shapes mirror `wsim/contracts/gateway_api.py` (`RunChartsResponse`,
 * `ControlDecisionsPage`, `RunMetricsResponse`) and the `RunManifest` of
 * `wsim/contracts/models.py`; the manifest's type lists only what the console
 * reads, the gateway answers more.
 */

import { GatewayError } from "../api/gatewayClient"
import type { GatewayClient } from "../api/gatewayClient"

// -- shapes -------------------------------------------------------------------

/** What one run measured, as the manifest and the metrics route carry it. */
export interface SimulationMetricsSummaryJson {
  readonly total_e2e_packets_sent: number
  readonly total_e2e_packets_delivered: number
  readonly e2e_delivery_ratio: number
  readonly total_hop_transmissions: number
  readonly total_hop_successes: number
  readonly mean_e2e_delay_ms: number
  readonly mean_sinr_db: number | null
  readonly failure_reason_counts: Readonly<Record<string, number>>
  readonly interference_edges_evaluated: number
  readonly control_decisions_count: number
  readonly control_fallback_count: number
}

/** One run's manifest, as GET /api/v1/runs/{run_id} answers inside `manifest`. */
export interface RunManifestJson {
  readonly run_id: string
  readonly scenario_id: string
  readonly experiment_id: string | null
  readonly parent_run_id: string | null
  readonly replay_mode: "live_reexec" | "action_log_replay"
  readonly runner_state: string
  readonly termination_reason: string
  readonly confidence_level: string
  readonly metrics_summary: SimulationMetricsSummaryJson
  /** The checksum of each trace the run has, keyed by its category. */
  readonly artifact_checksums: Readonly<Record<string, string>>
  readonly base_seed: number
}

/** What GET /api/v1/runs/{run_id}/metrics answers. */
export interface RunMetricsJson {
  readonly run_id: string
  readonly confidence_level: string
  readonly metrics: SimulationMetricsSummaryJson
  readonly analysis_reports: Readonly<Record<string, unknown>>
}

/** One failure reason and how many hops failed for it. */
export interface FailureReasonCountJson {
  readonly reason: string
  readonly count: number
}

/** The two series of the SINR chart: (time in seconds, SINR in dB) pairs. */
export interface SinrSeriesJson {
  readonly delivered: ReadonlyArray<readonly [number, number]>
  readonly lost: ReadonlyArray<readonly [number, number]>
}

/** What GET /api/v1/runs/{run_id}/charts answers. */
export interface RunChartsJson {
  readonly run_id: string
  readonly failure_reasons: ReadonlyArray<FailureReasonCountJson>
  readonly sinr_over_time: SinrSeriesJson
}

/** One knob write a control decision carried. */
export interface ControlActionJson {
  readonly target_id: string
  readonly knob_writes: Readonly<Record<string, unknown>>
  readonly reason: string
}

/** One control decision, as the run's control replay log records it. */
export interface ControlDecisionEntryJson {
  readonly sim_time_s: number
  readonly stage_name: string
  readonly instance_id: string
  readonly target_ids: ReadonlyArray<string>
  readonly actions: ReadonlyArray<ControlActionJson>
  readonly fallback_triggered: boolean
  readonly fallback_reason: string
}

/** One page of a run's control decisions. */
export interface ControlDecisionsPageJson {
  readonly run_id: string
  readonly total: number
  readonly offset: number
  readonly entries: ReadonlyArray<ControlDecisionEntryJson>
}

// -- paths --------------------------------------------------------------------

/** The gateway path of one run's manifest. */
export function runPath(runId: string): string {
  return `/api/v1/runs/${runId}`
}

/** The gateway path of one run's metrics and analyzer reports. */
export function runMetricsPath(runId: string): string {
  return `/api/v1/runs/${runId}/metrics`
}

/** The gateway path of one run's two charts' data. */
export function runChartsPath(runId: string): string {
  return `/api/v1/runs/${runId}/charts`
}

/** The gateway path of one page of a run's control decisions. */
export function runControlDecisionsPath(runId: string, limit: number, offset: number): string {
  return `/api/v1/runs/${runId}/control-decisions?limit=${limit}&offset=${offset}`
}

/** The raw file of a run the download route serves, by its path segment. */
export type RunArtifact = "packet-trace" | "event-trace" | "control-log" | "run-manifest" | "archive"

/** The path a download link hands the browser, on the gateway's own origin. */
export function runArtifactDownloadPath(runId: string, artifact: RunArtifact): string {
  return `/api/v1/runs/${runId}/files/${artifact}`
}

/** The manifest key that carries one trace download's checksum. */
export const TRACE_MANIFEST_KEYS: Readonly<
  Record<"packet-trace" | "event-trace" | "control-log", string>
> = {
  "packet-trace": "packet_trace",
  "event-trace": "event_trace",
  "control-log": "control_replay_log",
}

// -- requests -----------------------------------------------------------------

/** One run's manifest; another user's run is the same 404 an unknown one gets. */
export async function fetchRunManifest(client: GatewayClient, runId: string): Promise<RunManifestJson> {
  const answer = await client.request<{ readonly manifest: RunManifestJson }>("GET", runPath(runId))
  return answer.manifest
}

/** One run's metrics and analyzer reports. */
export async function fetchRunMetrics(client: GatewayClient, runId: string): Promise<RunMetricsJson> {
  return client.request<RunMetricsJson>("GET", runMetricsPath(runId))
}

/** One run's two charts' data, computed on the host from its packet trace. */
export async function fetchRunCharts(client: GatewayClient, runId: string): Promise<RunChartsJson> {
  return client.request<RunChartsJson>("GET", runChartsPath(runId))
}

/** One page of a run's control decisions; a run without a control loop is a 404. */
export async function fetchControlDecisionsPage(
  client: GatewayClient,
  runId: string,
  limit: number,
  offset: number,
): Promise<ControlDecisionsPageJson> {
  return client.request<ControlDecisionsPageJson>(
    "GET",
    runControlDecisionsPath(runId, limit, offset),
  )
}

/**
 * Reads a download's checksum (its strong ETag) with a HEAD request — the one
 * thing the gateway client cannot hand over, since it answers bodies only and
 * this is a header. The request is a read, so the session cookie is all the
 * gateway asks of it; the header rides along for stand-ins that check every
 * non-GET request. Answers null when the artifact is absent or the probe fails;
 * the page then shows a dash instead of a checksum.
 */
export async function probeArtifactChecksum(
  fetchImpl: typeof fetch,
  path: string,
): Promise<string | null> {
  let response: Response
  try {
    response = await fetchImpl(path, {
      method: "HEAD",
      credentials: "include",
      headers: { "X-CSRF-Token": "wsim-console" },
    })
  } catch {
    return null
  }
  if (!response.ok) {
    return null
  }
  return response.headers.get("ETag")?.replace(/^"|"$/g, "") ?? null
}

// -- the labels a user reads ----------------------------------------------------

/** The Chinese name of a run's confidence level. */
export function confidenceLevelLabel(level: string): string {
  const labels: Readonly<Record<string, string>> = {
    measured_replay: "实测回放",
    hybrid_calibrated: "混合校准",
    model_assumption: "模型假定",
    extrapolated_or_fallback: "外推或回退",
  }
  return labels[level] ?? level
}

/** The Chinese name of a run's replay mode. */
export function runReplayModeLabel(mode: string): string {
  const labels: Readonly<Record<string, string>> = {
    live_reexec: "重新执行仿真",
    action_log_replay: "按记录回放控制决策",
  }
  return labels[mode] ?? mode
}

/** Whether the error is the 404 that means "no such data for this run". */
export function isNotFound(error: unknown): error is GatewayError {
  return error instanceof GatewayError && error.status === 404
}
