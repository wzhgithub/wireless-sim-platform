/**
 * What says how far a number on a twin page may be trusted (features 4 and 69): where the number
 * comes from — the engine, an estimate shown while the engine recomputes, or a Live Site reporting
 * as it happens — the run's ConfidenceLevel, and one sentence on what the numbers hold for.
 *
 * The level is a word in a tag, never a colour alone. Its sentence is the badge's description: a
 * reader with a pointer reads it on hover, and a page writes it out beside the badge wherever the
 * numbers ask to be read with care (the `explain` of a card's heading, an export's panel).
 */

import type { ReactElement } from "react"
import { confidenceLevelLabel } from "../../results/runData"
import { cn } from "../../lib/utils"
import { Badge, StatusTag } from "../../ui/kit"
import type { Tone } from "../../ui/kit"
import type { ConfidenceLevel, EngineBackendKind } from "../api/types"

/** Where a number comes from. */
export type ConfidenceSource =
  /** The engine computed it. */
  | "engine"
  /** An instant estimate, shown while the exact recomputation waits its turn. */
  | "estimate"
  /** An instant estimate, shown while the exact recomputation runs. */
  | "recomputing"
  /** A Live Site reported it as it happened. */
  | "live"

export interface ConfidenceBadgeProps {
  readonly level: ConfidenceLevel
  readonly source?: ConfidenceSource
  /** The engine that computed the numbers, when the run says which; not shown of a live reading. */
  readonly engineBackend?: EngineBackendKind
  /** Writes the sentence on what the numbers hold for beside the badge, and not only on hover. */
  readonly explain?: boolean
  readonly className?: string
}

const SOURCE_LABEL: Readonly<Record<ConfidenceSource, string>> = {
  engine: "引擎计算",
  estimate: "估算中 · 精确重算排队中",
  recomputing: "估算中 · 精确重算运行中",
  live: "实测（实时）",
}

const SOURCE_TONE: Readonly<Record<ConfidenceSource, Tone>> = {
  engine: "neutral",
  // An estimate is still being replaced: its mark breathes, as what is still going does.
  estimate: "processing",
  recomputing: "processing",
  live: "success",
}

/** A measurement is good news; a number the model had to reach for is a caution; the rest is plain. */
const TONE_OF_LEVEL: Readonly<Record<ConfidenceLevel, Tone>> = {
  measured_replay: "success",
  hybrid_calibrated: "neutral",
  model_assumption: "neutral",
  extrapolated_or_fallback: "warning",
}

const ENGINE_LABEL: Readonly<Record<EngineBackendKind, string>> = {
  python_ref: "Python 引擎",
  ns3_5g_lena: "ns-3 + 5G-LENA 引擎",
}

/** The confidence level a run's manifest names, or null when it names one the console has not heard of. */
export function confidenceLevelOf(value: string): ConfidenceLevel | null {
  const levels: readonly ConfidenceLevel[] = ["measured_replay", "hybrid_calibrated", "model_assumption", "extrapolated_or_fallback"]
  return levels.find((level) => level === value) ?? null
}

/** One sentence on what a number of a confidence level may be trusted for: the model's boundary. */
export function confidenceBoundary(level: ConfidenceLevel): string {
  const sentences: Readonly<Record<ConfidenceLevel, string>> = {
    measured_replay: "数字来自实测记录的回放，只适用于实测覆盖到的时间与位置。",
    hybrid_calibrated: "模型已用实测数据校准：在实测点附近可信，离实测点越远越依赖模型。",
    model_assumption: "数字由仿真模型在给定假设下算出，未经实测校准，只说明模型自身的结论。",
    extrapolated_or_fallback: "数字来自外推或回退模型，已超出模型的适用范围，仅供参考。",
  }
  return sentences[level]
}

const ESTIMATE_BOUNDARY =
  "这些数字是按当前的几何与链路预算即时估算的，不是引擎算出的；引擎的精确结果算完后会自动替换它们。"
const LIVE_BOUNDARY = "数字来自现场设备的实时上报，不是仿真结果。"

/** How a number of these origins may be trusted, in one sentence. */
function boundaryOf(level: ConfidenceLevel, source: ConfidenceSource): string {
  if (source === "estimate" || source === "recomputing") {
    return ESTIMATE_BOUNDARY
  }
  return source === "live" ? LIVE_BOUNDARY : confidenceBoundary(level)
}

/** Says where a number comes from and how far it may be trusted. */
export function ConfidenceBadge({
  level,
  source = "engine",
  engineBackend,
  explain = false,
  className,
}: ConfidenceBadgeProps): ReactElement {
  const boundary = boundaryOf(level, source)
  return (
    <span
      role="note"
      aria-label="数据来源与置信级别"
      title={boundary}
      className={cn("inline-flex max-w-full flex-wrap items-center gap-1.5", className)}
    >
      {source === "engine" ? (
        <>
          <StatusTag tone={TONE_OF_LEVEL[level]}>{confidenceLevelLabel(level)}</StatusTag>
          <Badge>{SOURCE_LABEL.engine}</Badge>
        </>
      ) : (
        <StatusTag tone={SOURCE_TONE[source]}>{SOURCE_LABEL[source]}</StatusTag>
      )}
      {engineBackend !== undefined && source !== "live" && <Badge>{ENGINE_LABEL[engineBackend]}</Badge>}
      {explain && <span className="w-full text-xs leading-5 text-muted-foreground">{boundary}</span>}
    </span>
  )
}
