/**
 * What the call records of a job say about the six stages of the pipeline (feature 54).
 *
 * A stage is lit, timed and described only from the records the platform wrote while the work of
 * that stage was really done. Nothing here keeps a state of its own or moves one on by itself: the
 * same records always give the same picture, and a job that has stopped leaves its stages as they
 * were.
 */

import type { JobStageEventJson, JobStageName } from "../api/types"
import { csvText } from "../datacenter/exports"
import type { SpreadsheetValue } from "../datacenter/exports"

/** The six stages a job passes through, in order, with what each one is in words. */
export interface PipelineStage {
  readonly stage: JobStageName
  /** The stage's short name. */
  readonly label: string
  /** What the platform does in the stage. */
  readonly detail: string
}

export const PIPELINE_STAGES: readonly PipelineStage[] = [
  { stage: "gateway_ingest", label: "网关受理", detail: "远程作业网关受理" },
  { stage: "compile_validate", label: "编译校验", detail: "场景与场所编译校验" },
  { stage: "materialize", label: "物化", detail: "物化与射线计算" },
  { stage: "engine_run", label: "引擎执行", detail: "引擎仿真执行（Python / 5G-LENA）" },
  { stage: "analyze_verify", label: "分析验证", detail: "分析聚合与结果验证" },
  { stage: "archive", label: "归档", detail: "归档与清单落库" },
]

/** How a stage of the followed job stands, as its records give it. */
export type StageState = "done" | "running" | "failed" | "waiting"

/** The word a stage's state is shown in. */
export const STAGE_WORD: Readonly<Record<StageState, string>> = {
  done: "已完成",
  running: "进行中",
  failed: "失败",
  waiting: "未开始",
}

/** The state a single record gives its stage. */
export function stageStateOf(event: JobStageEventJson): StageState {
  return event.status === "succeeded" ? "done" : event.status === "failed" ? "failed" : "running"
}

/** A job's call records, oldest first. */
export type JobRecords = readonly JobStageEventJson[]

/** The latest record of each stage of a job, in the order of the pipeline; null where the stage left none. */
export function stageRecordsOf(records: JobRecords): readonly (JobStageEventJson | null)[] {
  return PIPELINE_STAGES.map(({ stage }) => {
    const ofStage = records.filter((event) => event.stage === stage)
    return ofStage.at(-1) ?? null
  })
}

/** How a job stands as a whole: it ended, it is still going, or a stage of it failed. */
export function jobStateOf(records: JobRecords): "succeeded" | "failed" | "running" {
  const states = stageRecordsOf(records).map((event) => (event === null ? "waiting" : stageStateOf(event)))
  if (states.includes("failed")) {
    return "failed"
  }
  return states.every((state) => state === "done") ? "succeeded" : "running"
}

/** The jobs among records, newest first: the one whose newest record is newest leads. */
export function jobIdsOf(records: readonly JobStageEventJson[]): readonly string[] {
  const newest = new Map<string, number>()
  for (const event of records) {
    newest.set(event.job_id, Math.max(newest.get(event.job_id) ?? 0, event.event_id))
  }
  return [...newest.entries()].sort(([, a], [, b]) => b - a).map(([jobId]) => jobId)
}

/** The ids of the jobs a filter narrows records to: those naming one of `ids` in the field `field`. */
export function jobIdsNaming(records: readonly JobStageEventJson[], field: "run_id" | "trace_id", ids: readonly string[]): ReadonlySet<string> {
  const wanted = new Set(ids)
  return new Set(records.filter((event) => event[field] !== null && wanted.has(event[field] as string)).map((event) => event.job_id))
}

/** The word a call record's status is shown in. */
export function callStatusWord(status: JobStageEventJson["status"]): string {
  return status === "succeeded" ? "已完成" : status === "failed" ? "失败" : "进行中"
}

/** The columns the gateway's export of call records names, in its order. */
export const EVENT_EXPORT_COLUMNS: readonly string[] = [
  "event_id",
  "job_id",
  "run_id",
  "trace_id",
  "stage",
  "status",
  "api_path",
  "started_at",
  "finished_at",
  "elapsed_ms",
  "request_summary",
  "response_summary",
]

/** One call record as a row of the export: the same cells the gateway writes, in its order. */
export function eventRow(event: JobStageEventJson): readonly SpreadsheetValue[] {
  return [
    event.event_id,
    event.job_id,
    event.run_id ?? "",
    event.trace_id,
    event.stage,
    event.status,
    event.api_path,
    event.started_at,
    event.finished_at ?? "",
    event.elapsed_ms === null ? "" : event.elapsed_ms.toFixed(3),
    JSON.stringify(event.request_summary),
    JSON.stringify(event.response_summary),
  ]
}

/**
 * The call records as CSV, written in the browser with the columns of the gateway's own export.
 * Every cell is made safe for a spreadsheet first: a text that begins as a formula does is written
 * as text, so that opening the file runs nothing.
 */
export function eventsCsv(records: readonly JobStageEventJson[]): string {
  return csvText([...EVENT_EXPORT_COLUMNS], records.map(eventRow))
}
