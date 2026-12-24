/**
 * The plumbing every chart of the console draws with: one labelled region that
 * ECharts takes over and renders into a canvas element it creates itself —
 * never markup the gateway's content security policy would refuse (no inline
 * script, nothing from another origin; a canvas drawn by the console's own
 * script is exactly what the policy allows) — and the bare table a chart is
 * read from without the picture.
 *
 * A browser that cannot draw (the tests' simulated browser among them) gets no
 * canvas and no error: the figure stays an empty labelled region, and every
 * chart that uses this figure also renders the same values as a table beside
 * it, which is what a reader without the picture — and every test — reads.
 */

import { useEffect, useRef } from "react"

import type { DataTableColumnLike } from "../../ui/kit"
import type { ReactElement, ReactNode } from "react"
import * as echarts from "echarts/core"
import { BarChart, LineChart } from "echarts/charts"
import { GridComponent, LegendComponent, TooltipComponent } from "echarts/components"
import { CanvasRenderer } from "echarts/renderers"
import type { EChartsCoreOption } from "echarts/core"
import { cn } from "../../lib/utils"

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

/**
 * Lays an alpha over one of the theme's colours: the lighter step a large mark
 * wears where its full saturation would shout (a wide bar, say), with the solid
 * colour kept for the mark's rim. Answers the colour unchanged when it is no
 * plain `#rrggbb` (an `rgba()` of the theme's own keeps its own alpha), so a
 * caller never mutates a colour the theme has already tuned.
 */
export function withAlpha(colour: string, alpha: number): string {
  if (!/^#[0-9a-fA-F]{6}$/.test(colour)) {
    return colour
  }
  const [r = 0, g = 0, b = 0] = [1, 3, 5].map((index) =>
    Number.parseInt(colour.slice(index, index + 2), 16),
  )
  return `rgba(${r}, ${g}, ${b}, ${alpha})`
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
    let observer: ResizeObserver | null = null
    try {
      chart = echarts.init(element, undefined, { renderer: "canvas" })
      chart.setOption(option)
      // The drawing follows the panel it sits in: a window the reader makes
      // wider or narrower redraws at the new size.
      if (typeof ResizeObserver === "function") {
        observer = new ResizeObserver(() => {
          try {
            chart?.resize()
          } catch {
            // already gone
          }
        })
        observer.observe(element)
      }
    } catch {
      // No canvas to draw on (a simulated browser, say): the table beside the
      // figure carries the values, so the reader loses the picture, not the data.
      try {
        observer?.disconnect()
      } catch {
        // nothing to undo
      }
      try {
        chart?.dispose()
      } catch {
        // nothing to undo
      }
      chart = null
    }
    return () => {
      try {
        observer?.disconnect()
      } catch {
        // already gone
      }
      try {
        chart?.dispose()
      } catch {
        // already gone
      }
    }
  }, [option])

  return <div ref={holder} role="img" aria-label={ariaLabel} className="chart-canvas" />
}

export interface ChartTableProps {
  /** The table's name: read in place of a caption. */
  readonly caption: string
  /** The columns, in order — a name alone, or a name with the classes its header carries; the
   * chart, or the page, gives the rows. */
  readonly columns: readonly DataTableColumnLike[]
  readonly className?: string
  /** The rows, each a `tr` of as many cells as there are columns. */
  readonly children: ReactNode
}

/**
 * The table a chart's values are read from: the kit's DataTable in shape, but
 * without a card of its own — a chart's figure already sits in a named panel,
 * and a surface inside a surface would draw one hairline too many. Its cells
 * keep one line each (`.chart-table`), and the whole table scrolls sideways
 * when the panel is narrower than its columns. (A part to bring into the kit,
 * beside DataTable.)
 */
export function ChartTable({ caption, columns, className, children }: ChartTableProps): ReactElement {
  return (
    <div className={cn("chart-table min-w-0 overflow-x-auto", className)}>
      <table className="console-table w-full border-collapse text-left">
        <caption className="visually-hidden">{caption}</caption>
        <thead>
          <tr>
            {columns.map((column, index) => {
              const label = typeof column === "string" ? column : column.label
              const classes = typeof column === "string" ? undefined : column.className
              return (
                // The column's place goes into the key: a table may name two columns alike.
                <th key={`${index}-${label}`} scope="col" className={classes}>
                  {label}
                </th>
              )
            })}
          </tr>
        </thead>
        <tbody className="divide-y divide-border">{children}</tbody>
      </table>
    </div>
  )
}
