/**
 * The figure every chart of the console draws into: one labelled region that
 * ECharts takes over and renders into a canvas element it creates itself —
 * never markup the gateway's content security policy would refuse (no inline
 * script, nothing from another origin; a canvas drawn by the console's own
 * script is exactly what the policy allows).
 *
 * A browser that cannot draw (the tests' simulated browser among them) gets no
 * canvas and no error: the figure stays an empty labelled region, and every
 * chart that uses this figure also renders the same values as a table beside
 * it, which is what a reader without the picture — and every test — reads.
 */

import { useEffect, useRef } from "react"
import type { ReactElement } from "react"
import * as echarts from "echarts/core"
import { BarChart, LineChart } from "echarts/charts"
import { GridComponent, LegendComponent, TooltipComponent } from "echarts/components"
import { CanvasRenderer } from "echarts/renderers"
import type { EChartsCoreOption } from "echarts/core"

// Only the pieces the console's charts use, so the bundle stays small and keeps
// the security policy (nothing here reaches for eval or another origin).
echarts.use([BarChart, LineChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])

/**
 * Reads one colour's contrast against another, on the WCAG 2 ratio — the measure
 * behind the theme's own choice of a link colour: on the dark ground the primary
 * colour is a step too quiet, and its hover step reads. Answers null when a
 * colour is not a plain `#rrggbb` (a theme colour may be an `rgba()`), so the
 * caller keeps the theme's plain choice rather than guessing.
 */
export function hexContrast(first: string, second: string): number | null {
  const luminanceOf = (colour: string): number | null => {
    if (!/^#[0-9a-fA-F]{6}$/.test(colour)) {
      return null
    }
    const channels = [1, 3, 5].map((index) =>
      Number.parseInt(colour.slice(index, index + 2), 16) / 255,
    )
    const [r = 0, g = 0, b = 0] = channels.map((channel) =>
      channel <= 0.04045 ? channel / 12.92 : Math.pow((channel + 0.055) / 1.055, 2.4),
    )
    return 0.2126 * r + 0.7152 * g + 0.0722 * b
  }
  const firstLuminance = luminanceOf(first)
  const secondLuminance = luminanceOf(second)
  if (firstLuminance === null || secondLuminance === null) {
    return null
  }
  const [lighter, darker] =
    firstLuminance >= secondLuminance ? [firstLuminance, secondLuminance] : [secondLuminance, firstLuminance]
  return (lighter + 0.05) / (darker + 0.05)
}

/**
 * Picks from the theme the first colour that reads as a mark on the surface the
 * chart draws on (3:1, the least a mark asks), with the theme's own fallback
 * rule for a dark ground: the primary colour's hover step is the lighter one.
 * The candidates are in the theme's own order, so a colour is never picked by
 * rank — only the first one the surface lets read is taken.
 */
export function readableMarkColour(surface: string, candidates: readonly string[]): string {
  for (const candidate of candidates) {
    const ratio = hexContrast(candidate, surface)
    if (ratio === null || ratio >= 3) {
      return candidate
    }
  }
  return candidates[candidates.length - 1] ?? ""
}

export interface EChartFigureProps {
  /** The chart's option, in ECharts' own shape. */
  readonly option: EChartsCoreOption
  /** What the region is, for a reader who cannot see the drawing. */
  readonly ariaLabel: string
}

/** One labelled region a chart renders into, or an empty one when drawing fails. */
export function EChartFigure({ option, ariaLabel }: EChartFigureProps): ReactElement {
  const holder = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    const element = holder.current
    if (element === null) {
      return
    }
    let chart: ReturnType<typeof echarts.init> | null = null
    try {
      chart = echarts.init(element, undefined, { renderer: "canvas" })
      chart.setOption(option)
    } catch {
      // No canvas to draw on (a simulated browser, say): the table beside the
      // figure carries the values, so the reader loses the picture, not the data.
      try {
        chart?.dispose()
      } catch {
        // nothing to undo
      }
      chart = null
    }
    return () => {
      try {
        chart?.dispose()
      } catch {
        // already gone
      }
    }
  }, [option])

  return <div ref={holder} role="img" aria-label={ariaLabel} className="chart-canvas" />
}
