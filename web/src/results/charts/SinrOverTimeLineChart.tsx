/**
 * SINR over the course of one run, drawn from the gateway's chart data
 * (GET /api/v1/runs/{run_id}/charts, ``sinr_over_time``) as a line chart of the
 * delivered and the lost hops, with the same values summarized as a table under
 * it — the text alternative a reader without the picture needs, and what the
 * tests read, since the simulated browser draws nothing. (A run with thousands
 * of hops would make a per-point table unusable, so the table carries each
 * series' shape: how many points, over which span, and the smallest, largest
 * and mean SINR.) A run with no measured SINR shows an empty notice instead.
 *
 * The two series are told apart by the two hues the palette validator passes in
 * both schemes — the theme's primary (its lighter step where the dark ground
 * needs it, the same rule the theme applies to a link) and its error colour for
 * the lost hops — never the good/bad pair green and red, which a colour-blind
 * reader cannot tell apart. A legend names the two series, the lines are 2px
 * with round caps, and a hover dot carries a ring of the surface colour so it
 * stays legible where the series cross. The text and the rules come from the
 * theme, so the drawing reads in the dark scheme too.
 */

import { useMemo } from "react"
import type { ReactElement } from "react"
import { useChartTheme } from "../../ui/chartTheme"
import { ChartTable, EChartFigure, readableMarkColour } from "./EChartFigure"
import { EmptyNotice } from "../RequestStates"
import { formatCount, formatDb, formatSeconds } from "../metrics"

/** One (time in seconds, effective SINR in dB) pair, exactly as the gateway sends it. */
export type SinrSeriesPoint = readonly [number, number]

/** The two series of a run's SINR chart, exactly as the gateway sends them. */
export interface SinrSeriesData {
  readonly delivered: ReadonlyArray<SinrSeriesPoint>
  readonly lost: ReadonlyArray<SinrSeriesPoint>
}

/** The text shape of one series: what the summary table shows and the tests read. */
export interface SinrSeriesSummary {
  readonly key: "delivered" | "lost"
  readonly name: string
  readonly points: number
  readonly firstTimeS: number | null
  readonly lastTimeS: number | null
  readonly minSinrDb: number | null
  readonly maxSinrDb: number | null
  readonly meanSinrDb: number | null
}

const SERIES_NAMES: Readonly<Record<SinrSeriesSummary["key"], string>> = {
  delivered: "已送达",
  lost: "丢失",
}

/** Summarizes each series of the chart: the same values, readable as text. */
export function summarizeSinrSeries(data: SinrSeriesData): SinrSeriesSummary[] {
  const series: SinrSeriesSummary[] = []
  for (const key of ["delivered", "lost"] as const) {
    const points = data[key]
    if (points.length === 0) {
      series.push({
        key,
        name: SERIES_NAMES[key],
        points: 0,
        firstTimeS: null,
        lastTimeS: null,
        minSinrDb: null,
        maxSinrDb: null,
        meanSinrDb: null,
      })
      continue
    }
    const sinrs = points.map((point) => point[1])
    const mean = sinrs.reduce((sum, value) => sum + value, 0) / sinrs.length
    series.push({
      key,
      name: SERIES_NAMES[key],
      points: points.length,
      firstTimeS: points[0]?.[0] ?? null,
      lastTimeS: points[points.length - 1]?.[0] ?? null,
      minSinrDb: Math.min(...sinrs),
      maxSinrDb: Math.max(...sinrs),
      meanSinrDb: mean,
    })
  }
  return series
}

export interface SinrOverTimeLineChartProps {
  /** The pairs the gateway computed, in simulation order. */
  readonly data: SinrSeriesData
  /** The figure's caption; the chart's own name when not given. */
  readonly caption?: string
}

/** The SINR-over-time line chart with its summary of the same values. */
export function SinrOverTimeLineChart({
  data,
  caption,
}: SinrOverTimeLineChartProps): ReactElement {
  const title = caption ?? "SINR 随时间变化"
  const summaries = summarizeSinrSeries(data)
  const chart = useChartTheme()
  const option = useMemo(() => {
    const ink = chart.mutedText
    const deliveredColour = readableMarkColour(chart.surface, [
      chart.primary,
      chart.palette[5],
    ])
    return {
      backgroundColor: "transparent",
      color: [deliveredColour, chart.error],
      legend: { data: Object.values(SERIES_NAMES), top: 0, textStyle: { color: ink } },
      tooltip: {
        trigger: "axis",
        backgroundColor: chart.tooltipBackground,
        borderColor: chart.tooltipBorder,
        textStyle: { color: chart.text },
        axisPointer: { type: "line", lineStyle: { color: chart.grid } },
      },
      grid: { left: 56, right: 24, top: 32, bottom: 48 },
      xAxis: {
        type: "value",
        name: "时间 (s)",
        nameTextStyle: { color: ink },
        axisLabel: { color: ink },
        axisLine: { lineStyle: { color: chart.grid } },
        axisTick: { show: false },
        // The time axis keeps its labels and its baseline; the grid is the value axis's
        // horizontal hairlines alone, in both schemes at the theme's own quietness.
        splitLine: { show: false },
      },
      yAxis: {
        type: "value",
        name: "有效 SINR (dB)",
        nameTextStyle: { color: ink },
        axisLabel: { color: ink },
        splitLine: { lineStyle: { color: chart.grid, type: "solid", width: 1 } },
      },
      series: [
        {
          name: SERIES_NAMES.delivered,
          type: "line",
          data: data.delivered.map((point) => [point[0], point[1]]),
          showSymbol: false,
          symbol: "circle",
          symbolSize: 8,
          lineStyle: { color: deliveredColour, width: 2, cap: "round", join: "round" },
          itemStyle: { color: deliveredColour, borderColor: chart.surface, borderWidth: 2 },
          emphasis: { focus: "series" },
        },
        {
          name: SERIES_NAMES.lost,
          type: "line",
          data: data.lost.map((point) => [point[0], point[1]]),
          showSymbol: false,
          symbol: "circle",
          symbolSize: 8,
          lineStyle: { color: chart.error, width: 2, cap: "round", join: "round" },
          itemStyle: { color: chart.error, borderColor: chart.surface, borderWidth: 2 },
          emphasis: { focus: "series" },
        },
      ],
    }
  }, [data, chart])

  const hasPoints = data.delivered.length > 0 || data.lost.length > 0
  if (!hasPoints) {
    // Beside the failure-reason figure the two chart panels stretch to one
    // height, so the empty state takes the column's room and the pair still
    // reads as a pair.
    return (
      <div className="flex flex-1 flex-col [&>div]:flex-1">
        <EmptyNotice title="没有 SINR 记录" hint="本次运行没有带有效 SINR 的数据包。" />
      </div>
    )
  }

  return (
    <figure className="chart-plot">
      <EChartFigure option={option} ariaLabel="SINR 随时间变化折线图" />
      <ChartTable
        caption={title}
        columns={["分组", "点数", "起始时间", "结束时间", "最小 SINR", "最大 SINR", "平均 SINR"]}
      >
        {summaries.map((summary) => (
          <tr key={summary.key}>
            <td>{summary.name}</td>
            <td className="cell-number">{formatCount(summary.points)}</td>
            <td className="cell-number">
              {summary.firstTimeS === null ? "—" : formatSeconds(summary.firstTimeS)}
            </td>
            <td className="cell-number">
              {summary.lastTimeS === null ? "—" : formatSeconds(summary.lastTimeS)}
            </td>
            <td className="cell-number">{formatDb(summary.minSinrDb)}</td>
            <td className="cell-number">{formatDb(summary.maxSinrDb)}</td>
            <td className="cell-number">{formatDb(summary.meanSinrDb)}</td>
          </tr>
        ))}
      </ChartTable>
    </figure>
  )
}
