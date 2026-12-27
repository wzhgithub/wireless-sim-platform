/**
 * The 试验 domain: the gateway's experiment answers as the console reads them,
 * the paths the experiment pages send and link, the request that submits an
 * experiment (an experiment job through POST /api/v1/jobs), the dry-run that
 * validates a scenario first (POST /api/v1/validate), the reader that builds an
 * `ExperimentSpec` out of the sweep form's drafts, and the Chinese labels a user
 * sees. The shapes mirror `wsim/contracts/gateway_api.py` (`ExperimentSummary`,
 * `ExperimentDetail`, `ExperimentVariant`) and the `ExperimentSpec` of
 * `wsim/contracts/models.py`.
 */

import type { GatewayClient } from "../../api/gatewayClient"
import type { Tone } from "../../ui/kit"
import { formatCount, formatDb, formatKnobValue, formatRatio } from "../../results/metrics"
import type { SimulationMetricsSummaryJson } from "../../results/runData"
import type { ErrorEnvelopeJson, JobResource } from "../jobs/jobsApi"

// -- shapes -------------------------------------------------------------------

/** One experiment of the listing, as GET /api/v1/experiments answers it. */
export interface ExperimentSummaryJson {
  readonly experiment_id: string
  readonly status: string
  readonly run_count: number
  readonly succeeded_run_count: number
  /** The user the experiment belongs to; null only for one of the pre-console era. */
  readonly submitted_by_user_id: string | null
  readonly created_at: string
  /** When the experiment ended; null while it is still running. */
  readonly finished_at: string | null
}

/** One variant — one run of the sweep — as the experiment detail carries it. */
export interface ExperimentVariantJson {
  readonly variant_id: string
  readonly index: number
  /** The swept parameters' dotted paths and the values this run got. */
  readonly sweep_values: Readonly<Record<string, unknown>>
  readonly seed: number
  readonly status: string
  readonly run_id: string | null
  readonly metrics: SimulationMetricsSummaryJson | null
  readonly error: ErrorEnvelopeJson | null
}

/** One experiment with its variants, as GET /api/v1/experiments/{id} answers. */
export interface ExperimentDetailJson extends ExperimentSummaryJson {
  readonly scenario_id: string
  /** Empty when the gateway does not know the experiment's variants (no comparison). */
  readonly variants: ReadonlyArray<ExperimentVariantJson>
}

/** What GET /api/v1/validate answers for one scenario. */
export interface ValidateResponseJson {
  readonly valid: boolean
  readonly error: ErrorEnvelopeJson | null
}

/** The ExperimentSpec the sweep form builds and an experiment job carries. */
export interface ExperimentSpecJson {
  readonly experiment_id: string
  readonly scenario: Readonly<Record<string, unknown>>
  readonly sweep_params: Readonly<Record<string, readonly unknown[]>>
  readonly seed_list: readonly number[]
  readonly max_cpu_workers: number
  readonly gpu_worker_slots: number
}

// -- paths --------------------------------------------------------------------

export interface ExperimentsQuery {
  readonly limit?: number
  /** The previous page's last experiment_id; only older experiments come back. */
  readonly before?: string
}

/** The experiments listing path, with its query in a fixed order. */
export function experimentsPath(query: ExperimentsQuery = {}): string {
  const params: string[] = []
  if (query.limit !== undefined) {
    params.push(`limit=${query.limit}`)
  }
  if (query.before !== undefined) {
    params.push(`before=${encodeURIComponent(query.before)}`)
  }
  return params.length === 0 ? "/api/v1/experiments" : `/api/v1/experiments?${params.join("&")}`
}

/** The gateway path of one experiment. */
export function experimentResourcePath(experimentId: string): string {
  return `/api/v1/experiments/${experimentId}`
}

// -- requests -----------------------------------------------------------------

/** One page of the user's experiments, newest first. */
export async function fetchExperimentsPage(
  client: GatewayClient,
  query: ExperimentsQuery = {},
): Promise<ExperimentSummaryJson[]> {
  return client.request<ExperimentSummaryJson[]>("GET", experimentsPath(query))
}

/** One experiment with its variants; another user's is the 404 an unknown one gets. */
export async function fetchExperiment(
  client: GatewayClient,
  experimentId: string,
): Promise<ExperimentDetailJson> {
  return client.request<ExperimentDetailJson>("GET", experimentResourcePath(experimentId))
}

/**
 * Dry-runs one scenario's compilation before anything is submitted: the sweep
 * form asks this first, so a scenario the platform cannot build is reported
 * here, with the gateway's own reason, before an experiment job exists.
 */
export async function validateScenario(
  client: GatewayClient,
  scenario: Readonly<Record<string, unknown>>,
): Promise<ValidateResponseJson> {
  return client.request<ValidateResponseJson>("POST", "/api/v1/validate", { scenario })
}

/** Submits an experiment job; answers the job, still pending, naming the experiment. */
export async function submitExperimentJob(
  client: GatewayClient,
  experiment: Readonly<Record<string, unknown>>,
): Promise<JobResource> {
  return client.request<JobResource>("POST", "/api/v1/jobs", { job_kind: "experiment", experiment })
}

// -- building an ExperimentSpec out of the sweep form ---------------------------

/** One swept parameter as the form holds it: its dotted path and its values' text. */
export interface SweepParamDraft {
  readonly path: string
  /** The values, separated by commas, as the user typed them. */
  readonly valuesText: string
}

/** The sweep form's drafts, before the spec is built out of them. */
export interface SweepSpecDraft {
  readonly experimentId: string
  /** The scenario document as one plain specification object, or null when none parsed. */
  readonly scenario: Readonly<Record<string, unknown>> | null
  readonly params: ReadonlyArray<SweepParamDraft>
  readonly seedsText: string
  readonly maxCpuWorkers: number
  readonly gpuWorkerSlots: number
}

export type SpecBuildResult =
  | { readonly ok: true; readonly spec: ExperimentSpecJson }
  | { readonly ok: false; readonly error: string }

/** Reads one swept value the way the user wrote it: a number, a flag, or text. */
export function parseSweepValue(text: string): unknown {
  const trimmed = text.trim()
  if (trimmed === "true") {
    return true
  }
  if (trimmed === "false") {
    return false
  }
  if (trimmed !== "" && Number.isFinite(Number(trimmed))) {
    return Number(trimmed)
  }
  return trimmed
}

/** Reads the seeds the user typed: one or more integers separated by commas. */
export function parseSeedList(text: string): { ok: true; seeds: number[] } | { ok: false; error: string } {
  const items = text.split(",").map((item) => item.trim()).filter((item) => item !== "")
  if (items.length === 0) {
    return { ok: false, error: "种子列表必须是一个或多个整数，用逗号分隔。" }
  }
  const seeds: number[] = []
  for (const item of items) {
    if (!/^-?\d+$/.test(item)) {
      return { ok: false, error: `种子列表里的“${item}”不是整数；种子必须是一个或多个整数，用逗号分隔。` }
    }
    seeds.push(Number(item))
  }
  return { ok: true, seeds }
}

/**
 * Builds the ExperimentSpec out of the sweep form's drafts. Every problem is a
 * Chinese sentence of the console's own — nothing is submitted until this
 * answers ok, and the scenario is validated with the gateway afterwards.
 */
export function buildExperimentSpec(draft: SweepSpecDraft): SpecBuildResult {
  if (draft.scenario === null) {
    return { ok: false, error: "请先在上方提供一份场景文档（上传或编辑）。" }
  }
  const experimentId = draft.experimentId.trim()
  if (experimentId === "") {
    return { ok: false, error: "请填写试验编号。" }
  }
  const given = draft.params.filter((param) => param.path.trim() !== "" || param.valuesText.trim() !== "")
  if (given.length === 0) {
    return { ok: false, error: "请至少添加一个扫描参数。" }
  }
  const sweepParams: Record<string, unknown[]> = {}
  for (const param of given) {
    const path = param.path.trim()
    if (path === "") {
      return { ok: false, error: "请填写每个扫描参数的路径，例如 environment.propagation.params.exponent。" }
    }
    if (path in sweepParams) {
      return { ok: false, error: `扫描参数的路径重复了：${path}。` }
    }
    const values = param.valuesText
      .split(",")
      .map((item) => item.trim())
      .filter((item) => item !== "")
      .map(parseSweepValue)
    if (values.length === 0) {
      return { ok: false, error: `请为扫描参数 ${path} 填写至少一个取值。` }
    }
    sweepParams[path] = values
  }
  const seeds = parseSeedList(draft.seedsText)
  if (!seeds.ok) {
    return seeds
  }
  if (!Number.isInteger(draft.maxCpuWorkers) || draft.maxCpuWorkers < 1) {
    return { ok: false, error: "CPU 工作进程上限至少为 1。" }
  }
  if (!Number.isInteger(draft.gpuWorkerSlots) || draft.gpuWorkerSlots < 1) {
    return { ok: false, error: "GPU 推理槽位至少为 1。" }
  }
  return {
    ok: true,
    spec: {
      experiment_id: experimentId,
      scenario: draft.scenario,
      sweep_params: sweepParams,
      seed_list: seeds.seeds,
      max_cpu_workers: draft.maxCpuWorkers,
      gpu_worker_slots: draft.gpuWorkerSlots,
    },
  }
}

// -- the comparison views' shared values ----------------------------------------

/** The ends a metric's axis is drawn between, where the metric has ends of its own. */
export interface ComparisonAxis {
  readonly min: number
  readonly max: number
}

/** One metric the comparison table and the line chart can show, and its formatting. */
export interface ComparisonMetric {
  /** The field of the run's metrics summary. */
  readonly key: string
  /** The metric's Chinese name. */
  readonly label: string
  /**
   * The ends its axis is drawn between, where the metric has them: a share of the whole is between
   * none of it and all of it. A metric without ends has its axis start where its numbers are.
   */
  readonly axis?: ComparisonAxis
  format(value: number): string
}

/** Shows a delay in milliseconds the way the shared formatting shows a measure. */
function formatDelayMs(value: number): string {
  return `${Number(value.toFixed(2))} ms`
}

/** The metrics the experiment page offers, in the order the select lists them. */
export const COMPARISON_METRICS: readonly ComparisonMetric[] = [
  { key: "e2e_delivery_ratio", label: "端到端送达率", format: formatRatio, axis: { min: 0, max: 1 } },
  { key: "total_e2e_packets_delivered", label: "送达包数", format: formatCount },
  { key: "total_e2e_packets_sent", label: "发送包数", format: formatCount },
  { key: "mean_sinr_db", label: "平均 SINR", format: (value) => formatDb(value) },
  { key: "mean_e2e_delay_ms", label: "平均端到端时延", format: formatDelayMs },
]

/** The metric with one key, or the first one when the key is unknown. */
export function comparisonMetricOf(key: string): ComparisonMetric {
  return COMPARISON_METRICS.find((metric) => metric.key === key) ?? COMPARISON_METRICS[0]!
}

/**
 * The ends the chart's axis of one metric is drawn between, or null where the metric has none: a
 * delivery ratio is a share of the whole, so its axis runs from none to all of it — drawn from
 * where its numbers alone are, a run that delivered everything stood on an axis that read on past
 * the whole. A count, a level or a delay has no whole to be a share of, and its axis starts where
 * its numbers are.
 */
export function comparisonAxisOf(key: string): ComparisonAxis | null {
  return comparisonMetricOf(key).axis ?? null
}

/** The swept parameters' paths, in the order they first appear across the variants. */
export function sweepParamPathsOf(variants: ReadonlyArray<ExperimentVariantJson>): string[] {
  const paths: string[] = []
  for (const variant of variants) {
    for (const path of Object.keys(variant.sweep_values)) {
      if (!paths.includes(path)) {
        paths.push(path)
      }
    }
  }
  return paths
}

/** One variant's swept values as text: every path with the value it got. */
export function formatSweepValues(values: Readonly<Record<string, unknown>>): string {
  const entries = Object.entries(values)
  if (entries.length === 0) {
    return "—"
  }
  return entries.map(([path, value]) => `${path}=${formatKnobValue(value)}`).join("；")
}

// -- the labels a user reads ----------------------------------------------------

/** The Chinese name of an experiment's status; an unknown name passes through. */
export function experimentStatusLabel(status: string): string {
  const labels: Readonly<Record<string, string>> = {
    running: "运行中",
    succeeded: "已完成",
    failed: "失败",
  }
  return labels[status] ?? status
}

/** The colour an experiment's state is shown in — the listing's and the detail page's, so a status reads the same on both. */
export const TONE_OF_EXPERIMENT_STATUS: Readonly<Record<string, Tone>> = {
  running: "processing",
  succeeded: "success",
  failed: "error",
}

/** The Chinese name of one variant run's status; an unknown name passes through. */
export function variantStatusLabel(status: string): string {
  const labels: Readonly<Record<string, string>> = {
    pending: "排队中",
    running: "运行中",
    succeeded: "已完成",
    failed: "失败",
    cancelled: "已取消",
  }
  return labels[status] ?? status
}
