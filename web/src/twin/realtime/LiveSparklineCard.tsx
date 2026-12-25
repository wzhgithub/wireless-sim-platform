/**
 * A reading as a small curve (feature 33): the newest values of one measure of one node, with the
 * latest written large. A card says where its readings come from, and never leaves that to be
 * guessed: a Live Site's own report carries the mark "实测（实时）"; a playback's reading carries the
 * ConfidenceLevel of the run it was measured in.
 *
 * The curve is drawn in SVG rather than by a chart library, so that a page may show a dozen of
 * them and redraw each as its readings arrive. It says its latest value to a reader who hears the
 * page, since a curve alone says nothing.
 */

import type { ReactElement } from "react"
import { useChartTheme } from "../../ui/chartTheme"
import { formatWithUnit } from "../datacenter/format"
import { placeBetween } from "../datacenter/scale"
import { ConfidenceBadge } from "../shared/ConfidenceBadge"
import type { ConfidenceLevel } from "../api/types"

/** Where a card's readings come from. */
export type SparklineSource =
  /** A Live Site reported them as they happened. */
  | { readonly kind: "live" }
  /** A run measured them, and the playback read them. */
  | { readonly kind: "playback"; readonly level: ConfidenceLevel }

export interface LiveSparklineCardProps {
  /** What is read, as `node · measure`. */
  readonly title: string
  readonly values: readonly number[]
  readonly unit: string
  readonly source: SparklineSource
  readonly className?: string
}

/** How the curve is drawn, in its own units. */
const WIDTH = 160
const HEIGHT = 44
const PAD = 3

/** The points of the curve, as the chart's own coordinates. */
function pointsOf(values: readonly number[]): string {
  if (values.length === 0) {
    return ""
  }
  const low = Math.min(...values)
  const high = Math.max(...values)
  // A reading the scale cannot place, because it or the scale's ends are not finite numbers, is left out of the curve.
  return values
    .flatMap((value, index) => {
      const place = placeBetween(value, low, high)
      if (place === null) {
        return []
      }
      const x = PAD + (values.length === 1 ? (WIDTH - 2 * PAD) / 2 : (index / (values.length - 1)) * (WIDTH - 2 * PAD))
      const y = HEIGHT - PAD - place * (HEIGHT - 2 * PAD)
      return [`${x.toFixed(2)},${y.toFixed(2)}`]
    })
    .join(" ")
}

/** One measure of one node as a small curve, with its latest value and where it comes from. */
export function LiveSparklineCard({ title, values, unit, source, className }: LiveSparklineCardProps): ReactElement {
  const theme = useChartTheme()
  const latest = values.at(-1)
  const description =
    latest === undefined ? `${title}：还没有读数` : `${title}：最新 ${formatWithUnit(latest, unit)}，共 ${values.length} 个读数`
  return (
    <li className={`flex min-w-0 flex-col gap-2 rounded-xl border border-border bg-card p-3 shadow-card ${className ?? ""}`}>
      <div className="flex min-w-0 items-start justify-between gap-2">
        <p className="min-w-0 truncate text-xs font-medium text-muted-foreground">{title}</p>
        <p className="shrink-0 text-sm leading-5 font-semibold tabular-nums text-foreground">{latest === undefined ? "—" : formatWithUnit(latest, unit)}</p>
      </div>
      <svg
        role="img"
        aria-label={`${title} 迷你曲线`}
        aria-description={description}
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        width={WIDTH}
        height={HEIGHT}
        className="block h-11 w-full max-w-40"
        preserveAspectRatio="none"
      >
        {values.length === 1 && (
          <circle cx={WIDTH / 2} cy={HEIGHT / 2} r={2.5} fill={source.kind === "live" ? theme.success : theme.primary} />
        )}
        {values.length > 1 && (
          <polyline
            points={pointsOf(values)}
            fill="none"
            stroke={source.kind === "live" ? theme.success : theme.primary}
            strokeWidth={2}
            strokeLinejoin="round"
            strokeLinecap="round"
          />
        )}
      </svg>
      <ConfidenceBadge level={source.kind === "live" ? "measured_replay" : source.level} source={source.kind === "live" ? "live" : "engine"} />
    </li>
  )
}
