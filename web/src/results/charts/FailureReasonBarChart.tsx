/**
 * The distribution of one run's failed hops, drawn from the gateway's chart data
 * (GET /api/v1/runs/{run_id}/charts, ``failure_reasons``) as a bar chart, with
 * the same values as a table beside it — the text alternative a reader without
 * the picture needs, and what the tests read, since the simulated browser draws
 * nothing. A run that lost no hop shows an empty notice instead of a blank area.
 */

import { useMemo } from "react"
import type { ReactElement } from "react"
import { EmptyNotice } from "../RequestStates"
import { formatCount } from "../metrics"
import { EChartFigure } from "./EChartFigure"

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
  const option = useMemo(
    () => ({
      backgroundColor: "transparent",
      grid: { left: 48, right: 24, top: 24, bottom: 48 },
      xAxis: {
        type: "category",
        data: data.map((item) => failureReasonLabel(item.reason)),
        axisLabel: { color: "#8a8f98", interval: 0, rotate: data.length > 4 ? 20 : 0 },
        axisLine: { lineStyle: { color: "#8a8f98" } },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: "#8a8f98" },
        splitLine: { lineStyle: { color: "#5b64724d" } },
      },
      series: [
        {
          type: "bar",
          data: data.map((item) => item.count),
          itemStyle: { color: "#b42318" },
        },
      ],
    }),
    [data],
  )

  if (data.length === 0) {
    return <EmptyNotice title="没有失败的数据包" hint="本次运行没有失败原因可以统计。" />
  }

  return (
    <figure className="chart-figure">
      <EChartFigure option={option} ariaLabel="失败原因分布柱状图" />
      <table className="chart-data-table">
        <caption>{title}</caption>
        <thead>
          <tr>
            <th scope="col">失败原因</th>
            <th scope="col">次数</th>
          </tr>
        </thead>
        <tbody>
          {data.map((item) => (
            <tr key={item.reason}>
              <td>{failureReasonLabel(item.reason)}</td>
              <td>{formatCount(item.count)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <figcaption className="visually-hidden">{title}</figcaption>
    </figure>
  )
}
