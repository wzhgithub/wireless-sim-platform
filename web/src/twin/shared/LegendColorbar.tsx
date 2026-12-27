/**
 * The legend of a colour scale (feature 66): what a colour says on the twin's pages — how strong
 * a signal is, how busy a base station's Physical Resource Blocks are, how far a coverage field
 * moved from its baseline, and how far a number may be trusted.
 *
 * The scales follow the rules every chart of the console keeps. How much of something there is
 * (signal, load) is one hue from light to dark, never a rainbow; a difference about a baseline
 * (coverage against the baseline it was set from) is two hues that read as opposite with a
 * neutral middle; and the confidence levels are a fixed set of words, each with its own mark, so
 * that colour is never the only sign. The colours are the chart theme's, in the scheme the page
 * is drawn in.
 */

import { Box, Radio, SlidersHorizontal, TriangleAlert } from "lucide-react"
import type { ReactElement } from "react"
import { useChartTheme } from "../../ui/chartTheme"
import { cn } from "../../lib/utils"
import type { ConfidenceLevel } from "../api/types"
import { confidenceLevelLabel } from "../../results/runData"

export type LegendScale = "rsrp" | "sinr" | "prb" | "throughput" | "delta" | "confidence"

interface Tick {
  /** Where the tick stands along the bar. */
  readonly at: `${number}%`
  /** What that end of the scale means, where the scale has a word for it. */
  readonly word?: string
  readonly value: string
}

interface ValueScale {
  readonly name: string
  /** A magnitude in one hue, or a difference about a baseline. */
  readonly kind: "sequential" | "diverging"
  readonly ticks: readonly Tick[]
}

const VALUE_SCALES: Readonly<Record<Exclude<LegendScale, "confidence" | "throughput">, ValueScale>> = {
  rsrp: {
    name: "RSRP 色标（dBm）",
    kind: "sequential",
    ticks: [
      { at: "0%", word: "弱", value: "-110" },
      { at: "50%", value: "-90" },
      { at: "100%", value: "-70", word: "强" },
    ],
  },
  sinr: {
    name: "SINR 色标（dB）",
    kind: "sequential",
    ticks: [
      { at: "0%", word: "差", value: "0" },
      { at: "50%", value: "15" },
      { at: "100%", value: "30", word: "好" },
    ],
  },
  prb: {
    name: "PRB 负载色标",
    kind: "sequential",
    ticks: [
      { at: "0%", word: "空闲", value: "0%" },
      { at: "50%", value: "50%" },
      { at: "100%", value: "100%", word: "满载" },
    ],
  },
  delta: {
    name: "覆盖差值色标（dB）",
    kind: "diverging",
    ticks: [
      { at: "0%", word: "变差", value: "-10" },
      { at: "50%", word: "持平", value: "0" },
      { at: "100%", value: "+10", word: "变好" },
    ],
  },
}

/** How each confidence level is drawn: a mark and the tone of its word, as everywhere in the console. */
const CONFIDENCE_MARKS: Readonly<Record<ConfidenceLevel, { readonly Icon: typeof Radio; readonly className: string }>> = {
  measured_replay: { Icon: Radio, className: "text-success-text" },
  hybrid_calibrated: { Icon: SlidersHorizontal, className: "text-foreground" },
  model_assumption: { Icon: Box, className: "text-muted-foreground" },
  extrapolated_or_fallback: { Icon: TriangleAlert, className: "text-warning-text" },
}

const CONFIDENCE_ORDER: readonly ConfidenceLevel[] = [
  "measured_replay",
  "hybrid_calibrated",
  "model_assumption",
  "extrapolated_or_fallback",
]

/** The scale of a throughput field: one hue from nothing to the top a page gives, 100 Mbit/s where it gives none. */
export const DEFAULT_MOST_MBPS = 100

export interface LegendColorbarProps {
  readonly scale: LegendScale
  /** The top of the scale of a throughput field, in Mbit/s; the other scales have ends of their own. */
  readonly maxMbps?: number
  readonly className?: string
}

/** What a colour says on a scale, from one end of it to the other. */
export function LegendColorbar({ scale, className, maxMbps = DEFAULT_MOST_MBPS }: LegendColorbarProps): ReactElement {
  const theme = useChartTheme()

  if (scale === "confidence") {
    return (
      <ul aria-label="置信级别" role="group" className={cn("flex flex-wrap gap-x-4 gap-y-1 text-xs leading-5", className)}>
        {CONFIDENCE_ORDER.map((level) => {
          const { Icon, className: markClass } = CONFIDENCE_MARKS[level]
          return (
            <li key={level} className="flex items-center gap-1.5">
              <Icon aria-hidden="true" className={`size-3.5 shrink-0 ${markClass}`} />
              {confidenceLevelLabel(level)}
            </li>
          )
        })}
      </ul>
    )
  }

  const definition: ValueScale =
    scale === "throughput"
      ? {
          name: "吞吐量色标（Mbit/s）",
          kind: "sequential",
          ticks: [
            { at: "0%", word: "低", value: "0" },
            { at: "50%", value: String(maxMbps / 2) },
            { at: "100%", value: String(maxMbps), word: "高" },
          ],
        }
      : VALUE_SCALES[scale]
  return (
    <div role="group" aria-label={definition.name} className={cn("flex min-w-0 flex-col gap-1.5 text-xs leading-5", className)}>
      <div
        aria-hidden="true"
        className="h-2 w-full rounded-full"
        style={{ background: gradientOf(definition.kind, theme.primary, theme.palette[1], theme.palette[3], theme.surface) }}
      />
      <ol className="flex justify-between tabular-nums text-muted-foreground">
        {definition.ticks.map((tick) => (
          <li key={tick.at} className="flex flex-col">
            {tick.word !== undefined && <span>{tick.word}</span>}
            <span>{tick.value}</span>
          </li>
        ))}
      </ol>
    </div>
  )
}

/** The bar of a scale: one hue laid from the surface to its full colour, or two about a neutral middle. */
function gradientOf(
  kind: ValueScale["kind"],
  hue: string,
  cool: string,
  warm: string,
  surface: string,
): string {
  if (kind === "diverging") {
    return `linear-gradient(to right, ${warm}, color-mix(in srgb, ${warm} 16%, ${surface}) 42%, ${surface} 50%, color-mix(in srgb, ${cool} 16%, ${surface}) 58%, ${cool})`
  }
  return `linear-gradient(to right, color-mix(in srgb, ${hue} 14%, ${surface}), ${hue})`
}
