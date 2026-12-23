/**
 * SINR over the course of one run, drawn from the gateway's chart data
 * (GET /api/v1/runs/{run_id}/charts, ``sinr_over_time``) as a line chart of the
 * delivered and the lost hops, with the same values summarized as a table beside
 * it — the text alternative a reader without the picture needs, and what the
 * tests read, since the simulated browser draws nothing. (A run with thousands
 * of hops would make a per-point table unusable, so the table carries each
 * series' shape: how many points, over which span, and the smallest, largest
 * and mean SINR.) A run with no measured SINR shows an empty notice instead.
 */

import { useMemo } from "react"
import type { ReactElement } from "react"
import { EmptyNotice } from "../RequestStates"
import { formatDb, formatSeconds } from "../metrics"
import { EChartFigure } from "./EChartFigure"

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
  const option = useMemo(
    () => ({
      backgroundColor: "transparent",
      grid: { left: 56, right: 24, top: 32, bottom: 48 },
      legend: { data: Object.values(SERIES_NAMES), textStyle: { color: "#8a8f98" } },
      tooltip: { trigger: "axis" },
      xAxis: {
        type: "value",
        name: "时间 (s)",
        nameTextStyle: { color: "#8a8f98" },
        axisLabel: { color: "#8a8f98" },
        axisLine: { lineStyle: { color: "#8a8f98" } },
      },
      yAxis: {
        type: "value",
        name: "有效 SINR (dB)",
        nameTextStyle: { color: "#8a8f98" },
        axisLabel: { color: "#8a8f98" },
        splitLine: { lineStyle: { color: "#5b64724d" } },
      },
      series: [
        {
          name: SERIES_NAMES.delivered,
          type: "line",
          data: data.delivered.map((point) => [point[0], point[1]]),
          showSymbol: false,
          itemStyle: { color: "#1d4ed8" },
        },
        {
          name: SERIES_NAMES.lost,
          type: "line",
          data: data.lost.map((point) => [point[0], point[1]]),
          showSymbol: false,
          itemStyle: { color: "#b42318" },
        },
      ],
    }),
    [data],
  )

  const hasPoints = data.delivered.length > 0 || data.lost.length > 0
  if (!hasPoints) {
    return <EmptyNotice title="没有 SINR 记录" hint="本次运行没有带有效 SINR 的数据包。" />
  }

  return (
    <figure className="chart-figure">
      <EChartFigure option={option} ariaLabel="SINR 随时间变化折线图" />
      <table className="chart-data-table">
        <caption>{title}</caption>
        <thead>
          <tr>
            <th scope="col">分组</th>
            <th scope="col">点数</th>
            <th scope="col">起始时间</th>
            <th scope="col">结束时间</th>
            <th scope="col">最小 SINR</th>
            <th scope="col">最大 SINR</th>
            <th scope="col">平均 SINR</th>
          </tr>
        </thead>
        <tbody>
          {summaries.map((summary) => (
            <tr key={summary.key}>
              <td>{summary.name}</td>
              <td>{summary.points}</td>
              <td>{summary.firstTimeS === null ? "—" : formatSeconds(summary.firstTimeS)}</td>
              <td>{summary.lastTimeS === null ? "—" : formatSeconds(summary.lastTimeS)}</td>
              <td>{formatDb(summary.minSinrDb)}</td>
              <td>{formatDb(summary.maxSinrDb)}</td>
              <td>{formatDb(summary.meanSinrDb)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <figcaption className="visually-hidden">{title}</figcaption>
    </figure>
  )
}
