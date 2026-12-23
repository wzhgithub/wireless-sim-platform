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
 */

import { useCallback, useEffect, useMemo, useState } from "react"
import type { ReactElement } from "react"
import { Link, useParams } from "react-router-dom"
import { EChartFigure } from "../../results/charts/EChartFigure"
import type { EChartsCoreOption } from "echarts/core"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { formatCount, formatDb, formatKnobValue, formatRatio, formatUtcTime } from "../../results/metrics"
import { useGatewayClient } from "../../session/SessionContext"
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
  variantStatusLabel,
} from "./experimentsApi"
import "./experiments.css"

/** How often the page asks again while the experiment is still running. */
export const EXPERIMENT_REFRESH_INTERVAL_MS = 2000

/** How a number the chart cannot use shows up in the table: as a dash. */
const DASH = "—"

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
        <h1>试验</h1>
        <ErrorNotice error={error} notFoundMessage="没有这个试验，或者它不属于当前用户。" onRetry={() => void load()} />
      </section>
    )
  }
  if (detail === null) {
    return (
      <section className="experiments-page">
        <h1>试验</h1>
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
      <h1>试验 {detail.experiment_id}</h1>
      <section aria-label="试验概要" className="result-section">
        <h2>概要</h2>
        <dl className="stat-grid">
          <dt>状态</dt>
          <dd>{experimentStatusLabel(detail.status)}</dd>
          <dt>场景</dt>
          <dd>{detail.scenario_id}</dd>
          <dt>运行数</dt>
          <dd>{detail.run_count}</dd>
          <dt>成功数</dt>
          <dd>{detail.succeeded_run_count}</dd>
          <dt>创建时间</dt>
          <dd>{formatUtcTime(detail.created_at)}</dd>
          <dt>结束时间</dt>
          <dd>{detail.finished_at === null ? DASH : formatUtcTime(detail.finished_at)}</dd>
        </dl>
      </section>

      {detail.variants.length === 0 ? (
        <section aria-label="对比" className="result-section">
          <h2>对比</h2>
          <p>网关不知道这次试验各次运行的扫描参数，因此没有可对比的运行记录。</p>
        </section>
      ) : (
        <>
          <section aria-label="运行对比" className="result-section">
            <h2>运行对比</h2>
            <table className="data-table experiment-variants-table">
              <caption>运行对比</caption>
              <thead>
                <tr>
                  <th scope="col">扫描参数取值</th>
                  <th scope="col">种子</th>
                  <th scope="col">状态</th>
                  <th scope="col">送达包数</th>
                  <th scope="col">送达率</th>
                  <th scope="col">平均 SINR</th>
                  <th scope="col">平均时延</th>
                  <th scope="col">操作</th>
                </tr>
              </thead>
              <tbody>
                {detail.variants.map((variant) => (
                  <VariantRow key={variant.variant_id} variant={variant} />
                ))}
              </tbody>
            </table>
          </section>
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
        {variantStatusLabel(variant.status)}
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
          <Link to={runPagePath(variant.run_id)} aria-label={`查看运行 ${variant.run_id} 详情`}>
            运行详情
          </Link>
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
    const numeric = points.every((point) => typeof point.paramValue === "number")
    const xAxis =
      numeric || points.length === 0
        ? { type: "value", name: paramPath, nameTextStyle: { color: "#8a8f98" }, axisLabel: { color: "#8a8f98" } }
        : { type: "category", data: points.map((point) => String(point.paramValue)), name: paramPath, nameTextStyle: { color: "#8a8f98" }, axisLabel: { color: "#8a8f98" } }
    return {
      backgroundColor: "transparent",
      grid: { left: 64, right: 24, top: 32, bottom: 64 },
      tooltip: { trigger: "axis" },
      xAxis,
      yAxis: {
        type: "value",
        name: metric.label,
        nameTextStyle: { color: "#8a8f98" },
        axisLabel: { color: "#8a8f98" },
        splitLine: { lineStyle: { color: "#5b64724d" } },
      },
      series: [
        {
          name: metric.label,
          type: "line",
          data: points.map((point) => [point.paramValue, point.metricValue]),
          showSymbol: true,
          itemStyle: { color: "#1d4ed8" },
        },
      ],
    }
  }, [points, paramPath, metric])

  const caption = `${metric.label}随 ${paramPath} 变化`

  return (
    <section aria-label="对比图" className="result-section">
      <h2>对比图</h2>
      <label className="form-field">
        <span>指标</span>
        <select value={metricKey} onChange={(event) => onMetricKey(event.target.value)}>
          {COMPARISON_METRICS.map((candidate) => (
            <option key={candidate.key} value={candidate.key}>
              {candidate.label}
            </option>
          ))}
        </select>
      </label>
      <label className="form-field">
        <span>扫描参数</span>
        <select value={paramPath} onChange={(event) => onParamPath(event.target.value)}>
          {paramPaths.map((path) => (
            <option key={path} value={path}>
              {path}
            </option>
          ))}
        </select>
      </label>
      {points.length === 0 ? (
        <p>所选指标在这些运行里没有可画的值。</p>
      ) : (
        <figure className="chart-figure">
          <EChartFigure option={option} ariaLabel="对比折线图" />
          <table className="chart-data-table">
            <caption>{caption}</caption>
            <thead>
              <tr>
                <th scope="col">运行</th>
                <th scope="col">{paramPath}</th>
                <th scope="col">{metric.label}</th>
              </tr>
            </thead>
            <tbody>
              {points.map((point) => (
                <tr key={point.variantId}>
                  <td>{point.variantId}</td>
                  <td>{formatKnobValue(point.paramValue)}</td>
                  <td>{metric.format(point.metricValue)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <figcaption className="visually-hidden">{caption}</figcaption>
        </figure>
      )}
    </section>
  )
}
