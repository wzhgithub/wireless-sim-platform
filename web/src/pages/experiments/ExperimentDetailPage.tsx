/**
 * The page of one experiment: the experiment's summary, then the comparison of
 * its runs — one row per variant with the swept values it got, its seed, its
 * status, its main metrics in the shared formatting, and the way to the run's
 * own page (design summary 4.2) — and a line chart of one chosen metric against
 * one chosen sweep parameter, both chosen by the user, drawn with the shared
 * chart figure and readable as a table of the same values beside it.
 *
 * An experiment whose variants the gateway does not know (one archived without
 * a gateway job) is said to have no comparison — the summary stands alone
 * instead of an empty table. The page asks again every couple of seconds while
 * the experiment is still running (design summary 8.4).
 *
 * The page is built from the console's shared parts: a header, a summary panel
 * that leads with the experiment's numbers, a table of its runs, and a chart
 * panel whose two choices are the console's own drop-down lists.
 */

import { useCallback, useEffect, useMemo, useState } from "react"
import type { ReactElement } from "react"
import { useParams } from "react-router-dom"
import { theme } from "antd"
import { EChartFigure, readableMarkColour } from "../../results/charts/EChartFigure"
import type { EChartsCoreOption } from "echarts/core"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { formatCount, formatDb, formatKnobValue, formatRatio, formatUtcTime } from "../../results/metrics"
import { useGatewayClient } from "../../session/SessionContext"
import {
  DataTable,
  DescriptionList,
  LabeledField,
  PageHeader,
  Panel,
  SelectBox,
  StatCard,
  StatGrid,
  StatusTag,
  TextLink,
} from "../../ui/kit"
import type { Tone } from "../../ui/kit"
import { runPagePath } from "../jobs/jobsApi"
import { useIntervalRefresh } from "../jobs/useIntervalRefresh"
import type { ExperimentDetailJson, ExperimentVariantJson } from "./experimentsApi"
import {
  COMPARISON_METRICS,
  comparisonMetricOf,
  experimentStatusLabel,
  fetchExperiment,
  formatSweepValues,
  sweepParamPathsOf,
  TONE_OF_EXPERIMENT_STATUS,
  variantStatusLabel,
} from "./experimentsApi"
import "./experiments.css"

/** How often the page asks again while the experiment is still running. */
export const EXPERIMENT_REFRESH_INTERVAL_MS = 2000

/** How a number the chart cannot use shows up in the table: as a dash. */
const DASH = "—"

/** The colour one run's state is shown in. */
const TONE_OF_VARIANT_STATUS: Readonly<Record<string, Tone>> = {
  pending: "warning",
  running: "processing",
  succeeded: "success",
  failed: "error",
  cancelled: "neutral",
}

/** The comparison table's columns, in the order the rows give their cells. */
const VARIANT_COLUMNS: readonly string[] = [
  "扫描参数取值",
  "种子",
  "状态",
  "送达包数",
  "送达率",
  "平均 SINR",
  "平均时延",
  "操作",
]

/** The page of one experiment. */
export function ExperimentDetailPage(): ReactElement {
  const params = useParams()
  const experimentId = params.experimentId ?? ""
  const client = useGatewayClient()
  const [detail, setDetail] = useState<ExperimentDetailJson | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [metricKey, setMetricKey] = useState(COMPARISON_METRICS[0]?.key ?? "e2e_delivery_ratio")
  const [paramPathChoice, setParamPathChoice] = useState("")

  const load = useCallback(async (): Promise<void> => {
    try {
      const answer = await fetchExperiment(client, experimentId)
      setDetail(answer)
      setError(null)
    } catch (caught) {
      setError(caught)
    }
  }, [client, experimentId])

  useEffect(() => {
    if (experimentId !== "") {
      void load()
    }
  }, [load, experimentId])

  const watching = detail?.status === "running"
  useIntervalRefresh(() => void load(), watching ? EXPERIMENT_REFRESH_INTERVAL_MS : null)

  if (experimentId === "") {
    return <ErrorNotice error={new Error("no experiment id in the address")} />
  }
  if (error !== null) {
    return (
      <section className="experiments-page">
        <PageHeader title="试验" />
        <ErrorNotice error={error} notFoundMessage="没有这个试验，或者它不属于当前用户。" onRetry={() => void load()} />
      </section>
    )
  }
  if (detail === null) {
    return (
      <section className="experiments-page">
        <PageHeader title="试验" />
        <LoadingNotice label="正在加载试验…" />
      </section>
    )
  }
  return <ExperimentDetail detail={detail} metricKey={metricKey} onMetricKey={setMetricKey} paramPathChoice={paramPathChoice} onParamPath={setParamPathChoice} />
}

interface ExperimentDetailProps {
  readonly detail: ExperimentDetailJson
  readonly metricKey: string
  onMetricKey(key: string): void
  readonly paramPathChoice: string
  onParamPath(path: string): void
}

/** One experiment's summary, comparison table and comparison chart. */
function ExperimentDetail({
  detail,
  metricKey,
  onMetricKey,
  paramPathChoice,
  onParamPath,
}: ExperimentDetailProps): ReactElement {
  const paramPaths = useMemo(() => sweepParamPathsOf(detail.variants), [detail.variants])
  const paramPath = paramPathChoice === "" ? (paramPaths[0] ?? "") : paramPathChoice

  return (
    <section className="experiments-page">
      <PageHeader
        title={`试验 ${detail.experiment_id}`}
        description="这次试验各次运行的对比：扫描参数取值、种子、状态和主要指标。"
      />
      <Panel label="试验概要">
        <StatGrid>
          <StatCard label="运行数" value={String(detail.run_count)} />
          <StatCard label="成功数" value={String(detail.succeeded_run_count)} />
        </StatGrid>
        <DescriptionList
          items={[
            {
              label: "状态",
              content: (
                <StatusTag tone={TONE_OF_EXPERIMENT_STATUS[detail.status] ?? "neutral"}>
                  {experimentStatusLabel(detail.status)}
                </StatusTag>
              ),
            },
            { label: "场景", content: detail.scenario_id },
            { label: "创建时间", content: formatUtcTime(detail.created_at) },
            { label: "结束时间", content: detail.finished_at === null ? DASH : formatUtcTime(detail.finished_at) },
          ]}
        />
      </Panel>

      {detail.variants.length === 0 ? (
        <Panel label="对比">
          <p className="panel-hint">网关不知道这次试验各次运行的扫描参数，因此没有可对比的运行记录。</p>
        </Panel>
      ) : (
        <>
          <Panel label="运行对比">
            <DataTable caption="运行对比" columns={VARIANT_COLUMNS}>
              {detail.variants.map((variant) => (
                <VariantRow key={variant.variant_id} variant={variant} />
              ))}
            </DataTable>
          </Panel>
          <ComparisonChart
            variants={detail.variants}
            paramPaths={paramPaths}
            paramPath={paramPath}
            onParamPath={onParamPath}
            metricKey={metricKey}
            onMetricKey={onMetricKey}
          />
        </>
      )}
    </section>
  )
}

/** One row of the comparison table: one run of the sweep, as the user scans it. */
function VariantRow({ variant }: { variant: ExperimentVariantJson }): ReactElement {
  const metrics = variant.metrics
  return (
    <tr>
      <td>{formatSweepValues(variant.sweep_values)}</td>
      <td>{variant.seed}</td>
      <td>
        <StatusTag tone={TONE_OF_VARIANT_STATUS[variant.status] ?? "neutral"}>
          {variantStatusLabel(variant.status)}
        </StatusTag>
        {variant.error !== null && (
          <>
            <p className="variant-row-error">
              这次运行失败了
              <code>{variant.error.error_code}</code>
              <span className="error-detail">网关返回：{variant.error.message}</span>
            </p>
          </>
        )}
      </td>
      <td>{metrics === null ? DASH : formatCount(metrics.total_e2e_packets_delivered)}</td>
      <td>{metrics === null ? DASH : formatRatio(metrics.e2e_delivery_ratio)}</td>
      <td>{metrics === null ? DASH : formatDb(metrics.mean_sinr_db)}</td>
      <td>{metrics === null ? DASH : `${Number(metrics.mean_e2e_delay_ms.toFixed(2))} ms`}</td>
      <td>
        {variant.run_id !== null && (
          <TextLink to={runPagePath(variant.run_id)} aria-label={`查看运行 ${variant.run_id} 详情`}>
            运行详情
          </TextLink>
        )}
      </td>
    </tr>
  )
}

interface ComparisonChartProps {
  readonly variants: ReadonlyArray<ExperimentVariantJson>
  readonly paramPaths: readonly string[]
  readonly paramPath: string
  onParamPath(path: string): void
  readonly metricKey: string
  onMetricKey(key: string): void
}

/** One (parameter value, metric value) point the chart and its table share. */
interface ComparisonPoint {
  readonly variantId: string
  readonly paramValue: unknown
  readonly metricValue: number
}

/** The line chart of one metric against one sweep parameter, with its table. */
function ComparisonChart({
  variants,
  paramPaths,
  paramPath,
  onParamPath,
  metricKey,
  onMetricKey,
}: ComparisonChartProps): ReactElement {
  // The drawing's colours come from the component library's theme, so the chart
  // reads as well on the dark scheme as on the light one.
  const { token } = theme.useToken()
  const metric = comparisonMetricOf(metricKey)
  const points = useMemo<ComparisonPoint[]>(() => {
    const rows: ComparisonPoint[] = []
    for (const variant of variants) {
      if (!(paramPath in variant.sweep_values) || variant.metrics === null) {
        continue
      }
      const value = variant.metrics[metricKey as keyof typeof variant.metrics]
      if (typeof value === "number" && Number.isFinite(value)) {
        rows.push({ variantId: variant.variant_id, paramValue: variant.sweep_values[paramPath], metricValue: value })
      }
    }
    return rows
  }, [variants, paramPath, metricKey])

  const option = useMemo<EChartsCoreOption>(() => {
    const axisTextColour = token.colorTextSecondary
    const gridLine = { lineStyle: { color: token.colorSplit } }
    // The line has to read on the chart's ground, dark scheme included,
    // where the plain primary colour falls under a mark's 3:1.
    const lineColour = readableMarkColour(token.colorBgContainer, [
      token.colorPrimary,
      token.colorPrimaryHover,
    ])
    const numeric = points.every((point) => typeof point.paramValue === "number")
    const xAxis =
      numeric || points.length === 0
        ? { type: "value", name: paramPath, nameTextStyle: { color: axisTextColour }, axisLabel: { color: axisTextColour }, splitLine: gridLine }
        : { type: "category", data: points.map((point) => String(point.paramValue)), name: paramPath, nameTextStyle: { color: axisTextColour }, axisLabel: { color: axisTextColour }, splitLine: gridLine }
    return {
      backgroundColor: "transparent",
      grid: { left: 64, right: 24, top: 32, bottom: 64 },
      // The tooltip reads the theme's own colours, as the run page's charts draw theirs,
      // so it reads as well on the dark scheme as on the light one.
      tooltip: {
        trigger: "axis",
        backgroundColor: token.colorBgElevated,
        borderColor: token.colorBorderSecondary,
        textStyle: { color: token.colorText },
        axisPointer: { type: "line", lineStyle: { color: token.colorBorder } },
      },
      xAxis,
      yAxis: {
        type: "value",
        name: metric.label,
        nameTextStyle: { color: axisTextColour },
        axisLabel: { color: axisTextColour },
        splitLine: { lineStyle: { color: token.colorSplit } },
      },
      series: [
        {
          name: metric.label,
          type: "line",
          data: points.map((point) => [point.paramValue, point.metricValue]),
          showSymbol: true,
          lineStyle: { color: lineColour, width: 2, cap: "round", join: "round" },
          itemStyle: { color: lineColour },
        },
      ],
    }
  }, [points, paramPath, metric, token])

  const caption = `${metric.label}随 ${paramPath} 变化`

  return (
    <Panel label="对比图">
      <div className="chart-controls">
        <LabeledField label="指标">
          <SelectBox value={metricKey} onChange={(event) => onMetricKey(event.target.value)}>
            {COMPARISON_METRICS.map((candidate) => (
              <option key={candidate.key} value={candidate.key}>
                {candidate.label}
              </option>
            ))}
          </SelectBox>
        </LabeledField>
        <LabeledField label="扫描参数">
          <SelectBox value={paramPath} onChange={(event) => onParamPath(event.target.value)}>
            {paramPaths.map((path) => (
              <option key={path} value={path}>
                {path}
              </option>
            ))}
          </SelectBox>
        </LabeledField>
      </div>
      {points.length === 0 ? (
        <p className="panel-hint">所选指标在这些运行里没有可画的值。</p>
      ) : (
        <figure className="chart-plot">
          <EChartFigure option={option} ariaLabel="对比折线图" />
          <DataTable caption={caption} columns={["运行", paramPath, metric.label]} className="chart-table">
            {points.map((point) => (
              <tr key={point.variantId}>
                <td>{point.variantId}</td>
                <td>{formatKnobValue(point.paramValue)}</td>
                <td>{metric.format(point.metricValue)}</td>
              </tr>
            ))}
          </DataTable>
        </figure>
      )}
    </Panel>
  )
}
