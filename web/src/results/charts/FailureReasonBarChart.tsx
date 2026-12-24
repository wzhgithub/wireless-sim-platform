/**
 * The distribution of one run's failed hops, drawn from the gateway's chart data
 * (GET /api/v1/runs/{run_id}/charts, ``failure_reasons``) as a bar chart, with
 * the same values as a table under it — the text alternative a reader without
 * the picture needs, and what the tests read, since the simulated browser draws
 * nothing. A run that lost no hop shows an empty notice instead of a blank area.
 *
 * The reasons have no order a colour could carry, so every bar wears the one
 * colour the failures wear — the theme's error colour, a state colour that
 * means "lost", never a rank — and the counts live in the bar length alone.
 * The bars are capped at 24px, rounded at the data end and square at the
 * baseline. A bar is a large filled area, so its fill is a lighter wash of the
 * error colour (the full saturation would be the loudest thing on a quiet
 * page) with the solid error colour as its thin rim, the state word kept crisp;
 * the chart's text and rules come from the theme, so the drawing reads in the
 * dark scheme too.
 */

import { useMemo } from "react"
import type { ReactElement } from "react"
import { useChartTheme } from "../../ui/chartTheme"
import { ChartTable, EChartFigure, withAlpha } from "./EChartFigure"
import { EmptyNotice } from "../RequestStates"
import { formatCount } from "../metrics"

/** One failure reason and how many hops failed for it, as the gateway counts them. */
export interface FailureReasonDatum {
  readonly reason: string
  readonly count: number
}

/** The chart's own labels for the unified failure reason codes the platform sends. */
const REASON_LABELS: Readonly<Record<string, string>> = {
  UNREGISTERED: "未注册",
  NO_ROUTE: "无路由",
  NO_SLOT: "无可用时隙",
  HALF_DUPLEX_BLOCKED: "半双工受阻",
  LINK_OUTAGE: "链路中断",
  NODE_FAILED: "节点失效",
  HEADER_SYNC_FAILED: "帧头同步失败",
  LOW_SINR: "SINR 过低",
  CRC_FAILED: "CRC 校验失败",
  JAMMING_DOMINANT: "干扰压制",
  DATA_GAP_UNAVAILABLE: "实测数据缺口",
  CONTROL_TIMEOUT_FALLBACK: "控制超时回退",
}

/** The Chinese name of one failure reason, or the code itself when it is new to the console. */
export function failureReasonLabel(reason: string): string {
  return REASON_LABELS[reason] ?? reason
}

export interface FailureReasonBarChartProps {
  /** The counts the gateway computed, most frequent first. */
  readonly data: ReadonlyArray<FailureReasonDatum>
  /** The figure's caption; the chart's own name when not given. */
  readonly caption?: string
}

/** The failure-reason bar chart with its table of the same values. */
export function FailureReasonBarChart({ data, caption }: FailureReasonBarChartProps): ReactElement {
  const title = caption ?? "失败原因分布"
  const chart = useChartTheme()
  // Past four reasons the labels tilt 20° to fit, and a tilted label reaches further
  // down than an upright one — the width of its longest word swung under the axis —
  // so the grid gives the tilt its room and the words never graze the panel's edge.
  const tiltLabels = data.length > 4
  const option = useMemo(
    () => ({
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        backgroundColor: chart.tooltipBackground,
        borderColor: chart.tooltipBorder,
        textStyle: { color: chart.text },
        axisPointer: { type: "shadow", shadowStyle: { color: chart.grid } },
      },
      grid: { left: 48, right: 24, top: 24, bottom: tiltLabels ? 72 : 48 },
      xAxis: {
        type: "category",
        data: data.map((item) => failureReasonLabel(item.reason)),
        axisLabel: { color: chart.mutedText, interval: 0, rotate: tiltLabels ? 20 : 0 },
        axisLine: { lineStyle: { color: chart.grid } },
        axisTick: { show: false },
      },
      yAxis: {
        type: "value",
        minInterval: 1,
        axisLabel: { color: chart.mutedText },
        splitLine: { lineStyle: { color: chart.grid, type: "solid", width: 1 } },
      },
      series: [
        {
          type: "bar",
          data: data.map((item) => item.count),
          // The wash keeps the fill quiet; the solid rim keeps the state word.
          itemStyle: {
            color: withAlpha(chart.error, 0.75),
            borderColor: chart.error,
            borderWidth: 1,
            borderRadius: [4, 4, 0, 0],
          },
          barMaxWidth: 24,
        },
      ],
    }),
    [data, tiltLabels, chart],
  )

  if (data.length === 0) {
    // Beside the SINR figure the two chart panels stretch to one height, so the
    // empty state takes the column's room and the pair still reads as a pair.
    return (
      <div className="flex flex-1 flex-col [&>div]:flex-1">
        <EmptyNotice title="没有失败的数据包" hint="本次运行没有失败原因可以统计。" />
      </div>
    )
  }

  return (
    <figure className="chart-plot">
      <EChartFigure option={option} ariaLabel="失败原因分布柱状图" />
      <ChartTable caption={title} columns={["失败原因", "次数"]}>
        {data.map((item) => (
          <tr key={item.reason}>
            <td>{failureReasonLabel(item.reason)}</td>
            <td className="cell-number">{formatCount(item.count)}</td>
          </tr>
        ))}
      </ChartTable>
    </figure>
  )
}
