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
