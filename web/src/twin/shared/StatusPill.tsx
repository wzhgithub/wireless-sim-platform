/**
 * The state of a run or a job in one word (feature 6). A job's status and a run's runner state
 * are both read here, so that one state reads the same wherever a twin page shows it. A state
 * the console does not know is shown as the gateway wrote it, rather than as nothing.
 */

import type { ReactElement } from "react"
import { StatusTag } from "../../ui/kit"
import type { Tone } from "../../ui/kit"

const WORD_OF_STATUS: Readonly<Record<string, string>> = {
  // A job's status
  pending: "排队中",
  running: "运行中",
  succeeded: "已完成",
  failed: "失败",
  cancelled: "已取消",
  // A run's runner state
  created: "已创建",
  validating: "校验中",
  validation_failed: "校验失败",
  building_scenario: "编译中",
  build_failed: "编译失败",
  ready: "就绪",
  finalizing: "收尾中",
  timeout: "超时",
  run_failed: "运行失败",
  artifact_failed: "归档失败",
}

const TONE_OF_STATUS: Readonly<Record<string, Tone>> = {
  pending: "warning",
  running: "processing",
  succeeded: "success",
  ready: "success",
  failed: "error",
  cancelled: "neutral",
  created: "neutral",
  validating: "processing",
  validation_failed: "error",
  building_scenario: "processing",
  build_failed: "error",
  finalizing: "processing",
  timeout: "error",
  run_failed: "error",
  artifact_failed: "error",
}

export interface StatusPillProps {
  /** A job's status or a run's runner state, as the gateway writes it. */
  readonly status: string
  readonly className?: string
}

/** The state of a run or a job in a word, on a ground of the colour that state has. */
export function StatusPill({ status, className }: StatusPillProps): ReactElement {
  return (
    <StatusTag tone={TONE_OF_STATUS[status] ?? "neutral"} className={className}>
      {WORD_OF_STATUS[status] ?? status}
    </StatusTag>
  )
}
