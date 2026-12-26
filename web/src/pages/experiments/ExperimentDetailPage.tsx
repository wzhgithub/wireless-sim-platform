/**
 * The page of one experiment: it leads with what a person came for — the
 * comparison of its runs and the chart against the swept parameter. Above
 * them, directly under the heading, stand the experiment's numbers (its runs,
 * those that succeeded, those that failed, each on a tint as the reference
 * pages set a number) with its status, scenario and times as one strip of
 * labelled values under them — no panel of their own. Then the comparison of
 * its runs — one row per variant with the swept values it got, its seed, its
 * status, its main metrics in the shared formatting, and the way to the run's
 * own page (design summary 4.2) — and a line chart of one chosen metric
 * against one chosen sweep parameter, both chosen at the chart card's top
 * right, drawn with the shared chart figure and readable as a table of the
 * same values under it.
 *
 * An experiment whose variants the gateway does not know (one archived without
 * a gateway job) is said to have no comparison — the summary stands alone
 * instead of an empty table. The page asks again every couple of seconds while
 * the experiment is still running (design summary 8.4).
 *
 * The page is built from the console's shared parts: a header, the numbers a
 * page leads with and the fields of one record set directly on the page, a
 * table of its runs, and a chart panel whose two choices are the console's own
 * drop-down lists. Its tables sit inside their panels without cards of their
 * own — the borderless chart table the run page draws — so no panel frames a
 * card inside itself.
 */

import { useCallback, useEffect, useMemo, useState } from "react"
import type { ReactElement } from "react"
import { useParams } from "react-router-dom"
import { CircleCheck, CircleX, Layers } from "lucide-react"
import { useChartTheme } from "../../ui/chartTheme"
import { ChartTable } from "../../results/charts/EChartFigure"
import { EChartFigure, readableMarkColour } from "../../results/charts/EChartFigure"
import type { EChartsCoreOption } from "echarts/core"
import { EmptyNotice, ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { formatCount, formatDb, formatKnobValue, formatRatio, formatUtcTime } from "../../results/metrics"
import { useGatewayClient } from "../../session/SessionContext"
import {
  DescriptionList,
  PageHeader,
  Panel,
  SelectBox,
  StatCard,
  StatGrid,
  StatusTag,
  TextLink,
} from "../../ui/kit"
import type { DataTableColumnLike, Tone } from "../../ui/kit"
import { runPagePath } from "../jobs/jobsApi"
import { useIntervalRefresh } from "../jobs/useIntervalRefresh"
import type { ExperimentDetailJson, ExperimentVariantJson } from "./experimentsApi"
import {
  COMPARISON_METRICS,
  comparisonAxisOf,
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

/** Shows a delay in milliseconds the way the shared formatting shows a measure. */
function formatDelayMs(value: number): string {
  return `${Number(value.toFixed(2))} ms`
}

/** One metric cell's text: the shared formatting of the value a run measured, or the dash of a
 * field the gateway left out of the summary (a run that measured none of it, say) — a cell never
 * reads a field that is not there, so one absent measure costs its dash and not the page. */
function metricText(value: number | null | undefined, format: (value: number) => string): string {
  return value === null || value === undefined ? DASH : format(value)
}

/** The colour one run's state is shown in. */
const TONE_OF_VARIANT_STATUS: Readonly<Record<string, Tone>> = {
  pending: "warning",
  running: "processing",
  succeeded: "success",
  failed: "error",
  cancelled: "neutral",
}

/** The comparison table's columns, in the order the rows give their cells. The seed, the four
 * metrics and the action hold one short value each, and are only as wide as it (`w-px` on the
 * header, the value kept on one line, the numbers' headers right-aligned under their cells); the
 * status holds a tag or a failed run's reason, as wide as whichever it holds. The swept values have
 * the room the panel has left, and break wherever they must — so the table is never wider than its
 * panel, and the row's way to the run stays in view. */
const VARIANT_COLUMNS: readonly DataTableColumnLike[] = [
  "扫描参数取值",
  { label: "种子", className: "w-px text-right" },
  "状态",
  { label: "送达包数", className: "w-px text-right" },
  { label: "送达率", className: "w-px text-right" },
  { label: "平均 SINR", className: "w-px text-right" },
  { label: "平均时延", className: "w-px text-right" },
  { label: "操作", className: "w-px" },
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
      <section className="experiments-page flex flex-col gap-6">
        <PageHeader title="试验" />
        <ErrorNotice error={error} notFoundMessage="没有这个试验，或者它不属于当前用户。" onRetry={() => void load()} />
      </section>
    )
  }
  if (detail === null) {
    return (
      <section className="experiments-page flex flex-col gap-6">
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
  // The runs the gateway knows to have failed; where it knows no variants at
  // all, the card has no number to give and shows a dash.
  const failedRuns = detail.variants.filter((variant) => variant.status === "failed").length

  return (
    <section className="experiments-page flex flex-col gap-6">
      <PageHeader
        title={`试验 ${detail.experiment_id}`}
        description="这次试验各次运行的对比：扫描参数取值、种子、状态和主要指标。"
        extra={<TextLink to="/experiments">返回试验列表</TextLink>}
      />
      <section aria-label="试验概要" className="flex min-w-0 flex-col gap-4">
        <StatGrid className="md:grid-cols-3">
          <StatCard label="运行数" value={String(detail.run_count)} icon={<Layers />} />
          <StatCard label="成功数" value={String(detail.succeeded_run_count)} icon={<CircleCheck />} tone="success" />
          <StatCard
            label="失败数"
            value={detail.variants.length === 0 ? DASH : String(failedRuns)}
            icon={<CircleX />}
            tone="error"
          />
        </StatGrid>
        <DescriptionList
          stacked
          items={[
            {
              label: "状态",
              content: (
                <StatusTag tone={TONE_OF_EXPERIMENT_STATUS[detail.status] ?? "neutral"}>
                  {experimentStatusLabel(detail.status)}
                </StatusTag>
              ),
            },
            { label: "场景", content: <code>{detail.scenario_id}</code> },
            { label: "创建时间", content: formatUtcTime(detail.created_at) },
            { label: "结束时间", content: detail.finished_at === null ? DASH : formatUtcTime(detail.finished_at) },
          ]}
        />
      </section>

      {detail.variants.length === 0 ? (
        <Panel label="运行对比">
          <EmptyNotice
            title="没有可对比的运行"
            hint="网关不知道这次试验各次运行的扫描参数，因此没有可对比的运行记录。"
          />
        </Panel>
      ) : (
        <>
          <Panel label="运行对比" flush>
            <ChartTable caption="运行对比" columns={VARIANT_COLUMNS} className="comparison-table">
              {detail.variants.map((variant) => (
                <VariantRow key={variant.variant_id} variant={variant} />
              ))}
            </ChartTable>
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
      <td className="cell-code">{formatSweepValues(variant.sweep_values)}</td>
      <td className="cell-number">{variant.seed}</td>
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
      <td className="cell-number">{metricText(metrics?.total_e2e_packets_delivered, formatCount)}</td>
      <td className="cell-number">{metricText(metrics?.e2e_delivery_ratio, formatRatio)}</td>
      <td className="cell-number">{metricText(metrics?.mean_sinr_db, formatDb)}</td>
      <td className="cell-number">{metricText(metrics?.mean_e2e_delay_ms, formatDelayMs)}</td>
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
  // The drawing's colours come from the console's design system, so the chart
  // reads as well on the dark scheme as on the light one.
  const chart = useChartTheme()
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
    const axisTextColour = chart.mutedText
    // The chart is measured on hairlines one step off its ground, solid, never
    // dashed; the axes' names and their scales wear the quiet ink.
    const hairline = { lineStyle: { color: chart.grid, type: "solid", width: 1 } }
    // The line has to read on the chart's ground, dark scheme included,
    // where the plain primary colour falls under a mark's 3:1.
    const lineColour = readableMarkColour(chart.surface, [
      chart.primary,
      chart.palette[5],
    ])
    const numeric = points.every((point) => typeof point.paramValue === "number")
    // A share of the whole is drawn between none of it and all of it; another metric's axis starts
    // where its numbers are, not at a zero the data never touches.
    const axis = comparisonAxisOf(metricKey)
    // The scale starts where the numbers are, not at a zero the data never
    // touches; the axes themselves stay out of the way.
    const xAxis =
      numeric || points.length === 0
        ? {
            type: "value",
            name: paramPath,
            nameLocation: "middle",
            nameGap: 28,
            nameTextStyle: { color: axisTextColour },
            axisLabel: { color: axisTextColour },
            axisLine: { show: false },
            axisTick: { show: false },
            splitLine: { show: false },
            scale: true,
          }
        : {
            type: "category",
            data: points.map((point) => String(point.paramValue)),
            name: paramPath,
            nameLocation: "middle",
            nameGap: 28,
            nameTextStyle: { color: axisTextColour },
            axisLabel: { color: axisTextColour },
            axisLine: { lineStyle: { color: chart.grid } },
            axisTick: { show: false },
            splitLine: { show: false },
          }
    return {
      backgroundColor: "transparent",
      grid: { left: 16, right: 32, top: 40, bottom: 40, containLabel: true },
      // The tooltip reads the theme's own colours, as the run page's charts draw theirs,
      // so it reads as well on the dark scheme as on the light one.
      tooltip: {
        trigger: "axis",
        backgroundColor: chart.tooltipBackground,
        borderColor: chart.tooltipBorder,
        textStyle: { color: chart.text },
        axisPointer: { type: "line", lineStyle: { color: chart.grid } },
      },
      xAxis,
      yAxis: {
        type: "value",
        name: metric.label,
        nameTextStyle: { color: axisTextColour },
        axisLabel: { color: axisTextColour },
        axisLine: { show: false },
        axisTick: { show: false },
        splitLine: hairline,
        scale: true,
        ...(axis ?? {}),
      },
      series: [
        {
          name: metric.label,
          type: "line",
          data: points.map((point) => [point.paramValue, point.metricValue]),
          showSymbol: true,
          symbol: "circle",
          // A dot one can point at, ringed in the ground's colour where it
          // crosses the line, so the mark stays one piece.
          symbolSize: 10,
          lineStyle: { color: lineColour, width: 2, cap: "round", join: "round" },
          itemStyle: { color: lineColour, borderColor: chart.surface, borderWidth: 2 },
        },
      ],
    }
  }, [points, paramPath, metric, chart])

  const caption = `${metric.label}随 ${paramPath} 变化`

  return (
    <Panel
      label="对比图"
      extra={
        <>
          {/* The two choices carry no visible label in the heading's slot — one would set the
              panel's header two lines tall — and name themselves to a screen reader instead. */}
          <SelectBox
            aria-label="指标"
            className="w-44"
            value={metricKey}
            onChange={(event) => onMetricKey(event.target.value)}
          >
            {COMPARISON_METRICS.map((candidate) => (
              <option key={candidate.key} value={candidate.key}>
                {candidate.label}
              </option>
            ))}
          </SelectBox>
          <SelectBox
            aria-label="扫描参数"
            className="w-64 max-w-full"
            value={paramPath}
            onChange={(event) => onParamPath(event.target.value)}
          >
            {paramPaths.map((path) => (
              <option key={path} value={path}>
                {path}
              </option>
            ))}
          </SelectBox>
        </>
      }
    >
      {points.length === 0 ? (
        <EmptyNotice title="没有可画的值" hint="所选指标在这些运行里没有可画的值。" />
      ) : (
        <figure className="chart-plot">
          <EChartFigure option={option} ariaLabel="对比折线图" />
          <ChartTable
            caption={caption}
            columns={[
              { label: "运行" },
              { label: paramPath, className: "text-right" },
              { label: metric.label, className: "text-right" },
            ]}
          >
            {points.map((point) => (
              <tr key={point.variantId}>
                <td className="cell-code">{point.variantId}</td>
                <td className="cell-number">{formatKnobValue(point.paramValue)}</td>
                <td className="cell-number">{metric.format(point.metricValue)}</td>
              </tr>
            ))}
          </ChartTable>
        </figure>
      )}
    </Panel>
  )
}
