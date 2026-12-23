/**
 * The page of one run: its summary (what was sent and delivered, the delivery
 * ratio, the mean SINR, the confidence level, the termination reason), the two
 * charts the host computed from its packet trace, the control policies'
 * decisions as a paged table, and the run's raw files offered for download —
 * each with its checksum — as same-origin links the browser follows with the
 * session cookie. The console never shows the packet records themselves: the
 * raw files are what a user analyses offline.
 */

import { useCallback, useEffect, useState } from "react"
import type { ReactElement } from "react"
import { Link, useParams } from "react-router-dom"
import { EmptyNotice, ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { FailureReasonBarChart } from "../../results/charts/FailureReasonBarChart"
import { SinrOverTimeLineChart } from "../../results/charts/SinrOverTimeLineChart"
import { formatCount, formatDb, formatKnobValue, formatRatio, formatSeconds } from "../../results/metrics"
import { confidenceLevelLabel, isNotFound, runReplayModeLabel } from "../../results/runData"
import type { ControlDecisionsPageJson, RunArtifact, RunChartsJson, RunManifestJson, RunMetricsJson } from "../../results/runData"
import {
  TRACE_MANIFEST_KEYS,
  fetchControlDecisionsPage,
  fetchRunCharts,
  fetchRunManifest,
  fetchRunMetrics,
  probeArtifactChecksum,
  runArtifactDownloadPath,
} from "../../results/runData"
import { useGatewayClient } from "../../session/SessionContext"
import { runPagePath } from "./jobsApi"
import "./jobs.css"

/** How many control decisions one page of the table holds. */
export const CONTROL_DECISIONS_PAGE_SIZE = 20

/** The checksums the manifest does not carry, read from the download responses' ETags. */
type ProbedChecksums = { readonly "run-manifest": string | null; readonly archive: string | null }

/** The page of one run, at /runs/{run_id}. */
export function RunPage(): ReactElement {
  const client = useGatewayClient()
  const { runId = "" } = useParams()
  const [manifest, setManifest] = useState<RunManifestJson | null>(null)
  const [metrics, setMetrics] = useState<RunMetricsJson | null>(null)
  const [charts, setCharts] = useState<RunChartsJson | null>(null)
  const [chartsAbsent, setChartsAbsent] = useState(false)
  const [chartsError, setChartsError] = useState<unknown>(null)
  const [decisions, setDecisions] = useState<ControlDecisionsPageJson | null>(null)
  const [decisionsEntries, setDecisionsEntries] = useState<ControlDecisionsPageJson["entries"]>([])
  const [decisionsAbsent, setDecisionsAbsent] = useState(false)
  const [decisionsError, setDecisionsError] = useState<unknown>(null)
  const [loadingDecisions, setLoadingDecisions] = useState(false)
  const [checksums, setChecksums] = useState<ProbedChecksums>({
    "run-manifest": null,
    archive: null,
  })
  const [error, setError] = useState<unknown>(null)

  const load = useCallback(async (): Promise<void> => {
    setError(null)
    setCharts(null)
    setChartsAbsent(false)
    setChartsError(null)
    setDecisions(null)
    setDecisionsEntries([])
    setDecisionsAbsent(false)
    setDecisionsError(null)
    setChecksums({ "run-manifest": null, archive: null })
    try {
      const [manifestAnswer, metricsAnswer] = await Promise.all([
        fetchRunManifest(client, runId),
        fetchRunMetrics(client, runId),
      ])
      setManifest(manifestAnswer)
      setMetrics(metricsAnswer)
    } catch (caught) {
      setError(caught)
      return
    }
    try {
      setCharts(await fetchRunCharts(client, runId))
    } catch (caught) {
      // A run without a packet trace has no chart data; anything else is a refusal.
      if (isNotFound(caught)) {
        setChartsAbsent(true)
      } else {
        setChartsError(caught)
      }
    }
    try {
      const page = await fetchControlDecisionsPage(client, runId, CONTROL_DECISIONS_PAGE_SIZE, 0)
      setDecisions(page)
      setDecisionsEntries([...page.entries])
    } catch (caught) {
      // A run without a control loop has no decisions; anything else is a refusal.
      if (isNotFound(caught)) {
        setDecisionsAbsent(true)
      } else {
        setDecisionsError(caught)
      }
    }
    // The manifest carries the traces' checksums; the manifest download's and the
    // archive's live in their responses' ETags, so the page asks for them with HEAD.
    setChecksums({
      "run-manifest": await probeArtifactChecksum(
        fetch,
        runArtifactDownloadPath(runId, "run-manifest"),
      ),
      archive: await probeArtifactChecksum(fetch, runArtifactDownloadPath(runId, "archive")),
    })
  }, [client, runId])

  useEffect(() => {
    void load()
  }, [load])

  async function loadMoreDecisions(): Promise<void> {
    const page = decisions
    if (page === null || loadingDecisions) {
      return
    }
    setLoadingDecisions(true)
    try {
      const next = await fetchControlDecisionsPage(
        client,
        runId,
        CONTROL_DECISIONS_PAGE_SIZE,
        decisionsEntries.length,
      )
      setDecisions(next)
      setDecisionsEntries((previous) => [...previous, ...next.entries])
    } catch (caught) {
      setDecisionsError(caught)
    } finally {
      setLoadingDecisions(false)
    }
  }

  const summary = metrics?.metrics ?? manifest?.metrics_summary ?? null

  return (
    <section className="run-page">
      <h1>运行 {runId}</h1>
      {error !== null && (
        <>
          <ErrorNotice
            error={error}
            onRetry={() => void load()}
            notFoundMessage="未找到该运行：它可能不存在，或不属于当前用户。"
          />
          <p>
            <Link to="/jobs">返回作业列表</Link>
          </p>
        </>
      )}
      {manifest === null && error === null && <LoadingNotice label="正在加载运行结果…" />}
      {manifest !== null && (
        <>
          <SummarySection manifest={manifest} metrics={metrics} summary={summary} />
          <ChartsSection
            charts={charts}
            absent={chartsAbsent}
            error={chartsError}
            onRetry={() => void load()}
          />
          <DecisionsSection
            page={decisions}
            entries={decisionsEntries}
            absent={decisionsAbsent}
            error={decisionsError}
            loading={loadingDecisions}
            onRetry={() => void load()}
            onLoadMore={() => void loadMoreDecisions()}
          />
          <DownloadsSection runId={runId} manifest={manifest} checksums={checksums} />
          <p>
            <Link to="/jobs">返回作业列表</Link>
          </p>
        </>
      )}
    </section>
  )
}

/** The run's numbers and identity, as the summary and the metrics route carry them. */
function SummarySection({
  manifest,
  metrics,
  summary,
}: {
  manifest: RunManifestJson
  metrics: RunMetricsJson | null
  summary: RunManifestJson["metrics_summary"] | null
}): ReactElement {
  return (
    <section aria-label="运行概要" className="result-section">
      <h2>运行概要</h2>
      <dl className="stat-grid">
        <dt>发送的数据包</dt>
        <dd>{summary === null ? "—" : formatCount(summary.total_e2e_packets_sent)}</dd>
        <dt>送达的数据包</dt>
        <dd>{summary === null ? "—" : formatCount(summary.total_e2e_packets_delivered)}</dd>
        <dt>端到端送达率</dt>
        <dd>{summary === null ? "—" : formatRatio(summary.e2e_delivery_ratio)}</dd>
        <dt>平均 SINR</dt>
        <dd>{formatDb(summary?.mean_sinr_db ?? null)}</dd>
        <dt>置信级别</dt>
        <dd>{confidenceLevelLabel(metrics?.confidence_level ?? manifest.confidence_level)}</dd>
        <dt>终止原因</dt>
        <dd>{manifest.termination_reason}</dd>
        <dt>场景</dt>
        <dd>{manifest.scenario_id}</dd>
        <dt>复现方式</dt>
        <dd>{runReplayModeLabel(manifest.replay_mode)}</dd>
        {manifest.parent_run_id !== null && (
          <>
            <dt>父运行</dt>
            <dd>
              <Link to={runPagePath(manifest.parent_run_id)}>
                查看父运行 {manifest.parent_run_id}
              </Link>
            </dd>
          </>
        )}
        <dt>基础种子</dt>
        <dd>{formatCount(manifest.base_seed)}</dd>
      </dl>
    </section>
  )
}

/** The two charts and their text alternatives, or the reason there are none. */
function ChartsSection({
  charts,
  absent,
  error,
  onRetry,
}: {
  charts: RunChartsJson | null
  absent: boolean
  error: unknown
  onRetry: () => void
}): ReactElement {
  return (
    <section aria-label="结果图表" className="result-section">
      <h2>结果图表</h2>
      {charts !== null && (
        <>
          <FailureReasonBarChart data={charts.failure_reasons} />
          <SinrOverTimeLineChart data={charts.sinr_over_time} />
        </>
      )}
      {charts === null && absent && (
        <EmptyNotice title="没有图表数据" hint="本次运行没有图表数据。" />
      )}
      {charts === null && !absent && error !== null && (
        <ErrorNotice error={error} onRetry={onRetry} />
      )}
    </section>
  )
}

/** The control policies' decisions, one page at a time, with the knobs they wrote. */
function DecisionsSection({
  page,
  entries,
  absent,
  error,
  loading,
  onRetry,
  onLoadMore,
}: {
  page: ControlDecisionsPageJson | null
  entries: ControlDecisionsPageJson["entries"]
  absent: boolean
  error: unknown
  loading: boolean
  onRetry: () => void
  onLoadMore: () => void
}): ReactElement {
  return (
    <section aria-label="控制策略决定" className="result-section">
      <h2>控制策略决定</h2>
      {page !== null && (
        <>
          <table className="data-table decisions-table">
            <caption>控制策略决定</caption>
            <thead>
              <tr>
                <th scope="col">时间</th>
                <th scope="col">阶段</th>
                <th scope="col">实例</th>
                <th scope="col">目标</th>
                <th scope="col">写入的旋钮</th>
                <th scope="col">回退</th>
              </tr>
            </thead>
            <tbody>
              {entries.map((entry, index) => (
                <DecisionsRow key={index} entry={entry} />
              ))}
            </tbody>
          </table>
          {entries.length < page.total && (
            <button type="button" onClick={onLoadMore} disabled={loading}>
              {loading ? "正在加载…" : "加载更多决定"}
            </button>
          )}
        </>
      )}
      {page === null && absent && (
        <EmptyNotice title="没有控制策略决定" hint="本次运行没有控制策略决定。" />
      )}
      {page === null && !absent && error !== null && <ErrorNotice error={error} onRetry={onRetry} />}
    </section>
  )
}

/** One decision: when, where, to whom, what was written, and whether it fell back. */
function DecisionsRow({ entry }: { entry: ControlDecisionsPageJson["entries"][number] }): ReactElement {
  const targets = entry.target_ids.length === 0 ? "—" : entry.target_ids.join(", ")
  return (
    <tr>
      <td>{formatSeconds(entry.sim_time_s)}</td>
      <td>{entry.stage_name}</td>
      <td>{entry.instance_id}</td>
      <td>{targets}</td>
      <td>
        {entry.actions.length === 0
          ? "—"
          : entry.actions.map((action, index) => (
              <p key={index} className="knob-writes">
                {Object.entries(action.knob_writes)
                  .map(([knob, value]) => `${knob} = ${formatKnobValue(value)}`)
                  .join("；")}
              </p>
            ))}
      </td>
      <td>
        {entry.fallback_triggered ? (
          <>
            是
            {entry.fallback_reason !== "" && (
              <span className="error-detail">回退原因：{entry.fallback_reason}</span>
            )}
          </>
        ) : (
          "否"
        )}
      </td>
    </tr>
  )
}

/** One raw file the run offers for download, with the name a browser saves it under. */
interface DownloadRow {
  readonly artifact: RunArtifact
  readonly label: string
  readonly filename: string
  readonly checksum: string | null
}

/** The run's raw files, offered as same-origin downloads the browser follows with the cookie. */
function DownloadsSection({
  runId,
  manifest,
  checksums,
}: {
  runId: string
  manifest: RunManifestJson
  checksums: ProbedChecksums
}): ReactElement {
  const rows: DownloadRow[] = []
  for (const [artifact, manifestKey, label, suffix] of [
    ["packet-trace", TRACE_MANIFEST_KEYS["packet-trace"], "下载数据包记录", "packet_trace.parquet"],
    ["event-trace", TRACE_MANIFEST_KEYS["event-trace"], "下载事件记录", "event_trace.parquet"],
    ["control-log", TRACE_MANIFEST_KEYS["control-log"], "下载控制日志", "control_log.parquet"],
  ] as const) {
    const checksum = manifest.artifact_checksums[manifestKey]
    if (checksum !== undefined) {
      rows.push({
        artifact,
        label,
        filename: `${runId}_${suffix}`,
        checksum,
      })
    }
  }
  rows.push({
    artifact: "run-manifest",
    label: "下载运行清单",
    filename: `${runId}_run_manifest.json`,
    checksum: checksums["run-manifest"],
  })
  rows.push({
    artifact: "archive",
    label: "下载全部文件",
    filename: `${runId}_results.zip`,
    checksum: checksums.archive,
  })

  return (
    <section aria-label="下载原始文件" className="result-section">
      <h2>下载原始文件</h2>
      <table className="data-table downloads-table">
        <caption>原始结果文件</caption>
        <thead>
          <tr>
            <th scope="col">文件</th>
            <th scope="col">文件名</th>
            <th scope="col">校验和 (sha256)</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.artifact}>
              <td>
                {/* A link the browser follows on the gateway's own origin: the session
                    cookie travels with it, and the gateway answers an attachment. */}
                <a href={runArtifactDownloadPath(runId, row.artifact)} download>
                  {row.label}
                </a>
              </td>
              <td>
                <code>{row.filename}</code>
              </td>
              <td>
                <code>{row.checksum ?? "—"}</code>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  )
}
