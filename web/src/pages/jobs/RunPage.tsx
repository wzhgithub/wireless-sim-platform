/**
 * The page of one run: it leads with what a person came for — the results. The
 * four numbers the run measured (the packets sent, the packets delivered, the
 * end-to-end delivery ratio and the mean SINR) stand on the page directly
 * under the heading, as the reference pages set their numbers on a tint, with
 * the run's identity as one strip of labelled values under them — no panel of
 * their own between the heading and the numbers. Then the two charts the host
 * computed from its packet trace stand side by side on a wide window, each
 * with the table of its numbers under it; then the control
 * policies' decisions as a paged list whose heading stays in view while it
 * scrolls, and the run's raw files offered for download — each with its
 * checksum — as same-origin links the browser follows with the session cookie.
 * The console never shows the packet records themselves: the raw files are what
 * a user analyses offline.
 */

import { useCallback, useEffect, useState } from "react"
import type { ReactElement } from "react"
import { Activity, CircleCheck, Download, Send, TrendingUp } from "lucide-react"
import { Link, useParams } from "react-router-dom"
import { CirclePlay } from "lucide-react"
import { EmptyNotice, ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { FailureReasonBarChart } from "../../results/charts/FailureReasonBarChart"
import { ChartTable } from "../../results/charts/EChartFigure"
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
import {
  Button,
  DescriptionList,
  PageHeader,
  Panel,
  StatCard,
  StatGrid,
  StatusTag,
  TextAnchor,
  TextLink,
  buttonVariants,
} from "../../ui/kit"
import type { DescriptionItem } from "../../ui/kit"
import { runPagePath } from "./jobsApi"
import { TWIN_PLAYBACK_PATH, withQuery } from "../../twin/architecture/twinRoutes"
import "./jobs.css"

/** How many control decisions one page of the table holds. */
export const CONTROL_DECISIONS_PAGE_SIZE = 20

/** The checksums the manifest does not carry, read from the download responses' ETags. */
type ProbedChecksums = { readonly "run-manifest": string | null; readonly archive: string | null }

/** The faint dash a field shows while the gateway answers nothing for it yet. */
function FaintDash(): ReactElement {
  return <span className="text-muted-foreground/60">—</span>
}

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
    <section className="run-page flex flex-col gap-6">
      <PageHeader
        title={`运行 ${runId}`}
        description="一次运行读到了什么：它的结果数字、两张图、控制策略的决定，和可以下载的原始文件。"
        extra={
          <>
            <TextLink to="/jobs">返回作业列表</TextLink>
            {/* Every run's page leads to its playback in the Twin Workspace (ADR-0014). */}
            <Link to={withQuery(TWIN_PLAYBACK_PATH, { run_id: runId })} className={buttonVariants({ variant: "outline", size: "sm" })}>
              <CirclePlay aria-hidden="true" />
              在孪生工作区回放
            </Link>
          </>
        }
      />
      {error !== null && (
        <ErrorNotice
          error={error}
          onRetry={() => void load()}
          notFoundMessage="未找到该运行：它可能不存在，或不属于当前用户。"
        />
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
        </>
      )}
    </section>
  )
}

/** The run's numbers and identity, as the summary and the metrics route carry them: one region
 * under the heading, drawn on the page — the numbers first, the identity in a strip under them. */
function SummarySection({
  manifest,
  metrics,
  summary,
}: {
  manifest: RunManifestJson
  metrics: RunMetricsJson | null
  summary: RunManifestJson["metrics_summary"] | null
}): ReactElement {
  const identity: DescriptionItem[] = [
    {
      label: "置信级别",
      content: confidenceLevelLabel(metrics?.confidence_level ?? manifest.confidence_level),
    },
    { label: "终止原因", content: <code>{manifest.termination_reason}</code> },
    { label: "场景", content: <code>{manifest.scenario_id}</code> },
    { label: "复现方式", content: runReplayModeLabel(manifest.replay_mode) },
    { label: "基础种子", content: formatCount(manifest.base_seed) },
  ]
  if (manifest.parent_run_id !== null) {
    identity.splice(4, 0, {
      label: "父运行",
      content: (
        <TextLink to={runPagePath(manifest.parent_run_id)}>
          查看父运行 {manifest.parent_run_id}
        </TextLink>
      ),
    })
  }
  return (
    <section aria-label="运行概要" className="flex min-w-0 flex-col gap-4">
      <StatGrid>
        <StatCard
          label="发送的数据包"
          value={summary === null ? "—" : formatCount(summary.total_e2e_packets_sent)}
          icon={<Send />}
          tone="neutral"
        />
        <StatCard
          label="送达的数据包"
          value={summary === null ? "—" : formatCount(summary.total_e2e_packets_delivered)}
          icon={<CircleCheck />}
          tone="success"
        />
        <StatCard
          label="端到端送达率"
          value={summary === null ? "—" : formatRatio(summary.e2e_delivery_ratio)}
          icon={<TrendingUp />}
          tone="success"
        />
        <StatCard
          label="平均 SINR"
          value={formatDb(summary?.mean_sinr_db ?? null)}
          icon={<Activity />}
          tone="processing"
        />
      </StatGrid>
      <DescriptionList stacked items={identity} />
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
    <Panel label="结果图表">
      {charts !== null && (
        <div className="grid items-stretch gap-4 xl:grid-cols-2">
          <Panel level={3} label="失败原因分布" className="min-w-0">
            <FailureReasonBarChart data={charts.failure_reasons} />
          </Panel>
          <Panel level={3} label="SINR 随时间变化" className="min-w-0">
            <SinrOverTimeLineChart data={charts.sinr_over_time} />
          </Panel>
        </div>
      )}
      {charts === null && absent && (
        <EmptyNotice title="没有图表数据" hint="本次运行没有图表数据。" />
      )}
      {charts === null && !absent && error !== null && (
        <ErrorNotice error={error} onRetry={onRetry} />
      )}
    </Panel>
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
    <Panel
      label="控制策略决定"
      flush={page !== null}
      description={
        page === null ? undefined : `按仿真时间先后列出，每页 ${CONTROL_DECISIONS_PAGE_SIZE} 条，共 ${page.total} 条。`
      }
    >
      {page !== null && (
        <div className="decisions-scroll">
          <ChartTable
            caption="控制策略决定"
            columns={["时间", "阶段", "实例", "目标", "写入的旋钮", "回退"]}
            className="decisions-table"
          >
            {entries.map((entry, index) => (
              <DecisionsRow key={index} entry={entry} />
            ))}
          </ChartTable>
          {entries.length < page.total && (
            <div className="sticky bottom-0 flex justify-end border-t border-border bg-card px-5 py-3">
              <Button variant="outline" size="sm" loading={loading} onClick={onLoadMore}>
                加载更多决定
              </Button>
            </div>
          )}
        </div>
      )}
      {page === null && absent && (
        <EmptyNotice title="没有控制策略决定" hint="本次运行没有控制策略决定。" />
      )}
      {page === null && !absent && error !== null && <ErrorNotice error={error} onRetry={onRetry} />}
    </Panel>
  )
}

/** One decision: when, where, to whom, what was written, and whether it fell back. */
function DecisionsRow({ entry }: { entry: ControlDecisionsPageJson["entries"][number] }): ReactElement {
  const targets = entry.target_ids.length === 0 ? null : entry.target_ids.join(", ")
  return (
    <tr>
      <td>{formatSeconds(entry.sim_time_s)}</td>
      <td>{entry.stage_name}</td>
      <td className="cell-code">{entry.instance_id}</td>
      <td>{targets === null ? <FaintDash /> : targets}</td>
      <td>
        {entry.actions.length === 0
          ? <FaintDash />
          : entry.actions.map((action, index) => {
              const writes = Object.entries(action.knob_writes)
                // The spaces around an equals sign do not break: one write keeps
                // one line, and wrapping happens only between the writes, at the
                // "；" separators — a line never ends on a bare "=".
                .map(([knob, value]) => `${knob}\u00A0=\u00A0${formatKnobValue(value)}`)
                .join("；")
              return (
                <p key={index} className="knob-writes">
                  {writes}
                </p>
              )
            })}
      </td>
      <td>
        {entry.fallback_triggered ? (
          <>
            <StatusTag tone="warning">是</StatusTag>
            {entry.fallback_reason !== "" && (
              <span className="row-detail">回退原因：{entry.fallback_reason}</span>
            )}
          </>
        ) : (
          <span className="text-muted-foreground">否</span>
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
    <Panel label="下载原始文件" flush description="每次运行的原始记录，按校验和完整保存，浏览器直接下载。">
      <ChartTable caption="原始结果文件" columns={["文件", "文件名", "校验和 (sha256)"]} className="downloads-table">
        {rows.map((row) => (
          <tr key={row.artifact}>
            <td>
              {/* A link the browser follows on the gateway's own origin: the session
                  cookie travels with it, and the gateway answers an attachment. */}
              <TextAnchor href={runArtifactDownloadPath(runId, row.artifact)} download className="inline-flex items-center gap-1.5">
                <Download aria-hidden="true" className="size-3.5" />
                {row.label}
              </TextAnchor>
            </td>
            <td>
              <code>{row.filename}</code>
            </td>
            <td>
              <code>{row.checksum ?? <FaintDash />}</code>
            </td>
          </tr>
        ))}
      </ChartTable>
    </Panel>
  )
}
