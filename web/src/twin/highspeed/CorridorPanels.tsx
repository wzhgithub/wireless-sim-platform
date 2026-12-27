/**
 * The parts of the High-Speed Heterogeneous Network corridor that the Twin Workspace draws beside
 * its scene (feature 71): a run inspected — its job, the run it made, the engine and the confidence
 * — two runs of the two engines set side by side, and live data bound to the corridor's nodes.
 *
 * The corridor itself is `workspace/CorridorMode`: it draws the scene in the workspace's own stage
 * and places these in the panel docked at the right and in a drawer. A run is made the way every
 * run of a twin session is: a session is opened on the scene for the engine chosen, its run is
 * queued as a job, and the job is read until it ends and names the run it made. The two engines are
 * never confused: an engine this host cannot run is named with the reason, a run refused for it is
 * shown as not having run, and the Python engine's result is never put in the place of the
 * containerized one's.
 */

import { useEffect, useState } from "react"
import type { ReactElement } from "react"
import { useGatewayClient } from "../../session/SessionContext"
import type { JobResource } from "../../pages/jobs/jobsApi"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { AlertNotice, Badge, Button, DataTable, DescriptionList, EmptyState, LabeledField, Panel, SelectBox } from "../../ui/kit"
import type { DescriptionItem } from "../../ui/kit"
import type { TerminalWindowSampleJson, TwinRunManifestJson } from "../api/types"
import { formatMeasure, formatWithUnit } from "../datacenter/format"
import { fetchRunBackend, fetchRuns } from "../datacenter/datacenterApi"
import type { RunSummaryJson } from "../datacenter/datacenterApi"
import { LiveSparklineCard } from "../realtime/LiveSparklineCard"
import { readingUnit } from "../realtime/liveBinding"
import type { LiveEntity, LiveReading } from "../realtime/liveBinding"
import type { RealtimeStreamResponseJson } from "../api/types"
import { SOCKET_WORD } from "../realtime/useRealtimeStream"
import type { useRealtimeStream } from "../realtime/useRealtimeStream"
import { StatusPill } from "../shared/StatusPill"
import { compareRuns } from "./highspeedApi"
import type { CompareRunsResponseJson, RunComparisonJson } from "./highspeedApi"

/** How many of the user's runs are offered for the comparison. */
const RUNS_OFFERED = 25

/** A request the gateway refused, as the typed errors leave it. */
type Failure = unknown

/** The engines a run of the corridor may be made on, as the pages name them. */
export const ENGINE_LABEL: Readonly<Record<string, string>> = {
  python_ref: "Python 引擎",
  ns3_5g_lena: "ns-3 + 5G-LENA 引擎",
}

/** The engine that made a run, as an option's name says it; nothing until the run's manifest has been read. */
const engineWord = (backend: string | undefined): string => (backend === undefined || backend === "" ? "" : ` · ${ENGINE_LABEL[backend] ?? backend}`)

/** What a host says of one engine backend, in a sentence. */
export function engineNote(status: { readonly backend: string; readonly available: boolean; readonly reason: string | null } | undefined): string {
  if (status === undefined) {
    return "此主机对这个引擎的状态尚未读到。"
  }
  const name = ENGINE_LABEL[status.backend] ?? status.backend
  return status.available
    ? `此主机可以运行${name}。`
    : `此主机现在不能运行${name}（${status.reason ?? "原因未知"}）；不会用另一个引擎代替它。`
}

/** A terminal as a window of the playback shows it, for a node whose place a stream reported: nothing else of it is known. */
export function sampleOfLive(entity: LiveEntity): TerminalWindowSampleJson {
  return {
    node_id: entity.nodeId,
    position_m: entity.positionM ?? [0, 0, 0],
    serving_node_id: null,
    rsrp_dbm: null,
    sinr_db: null,
    effective_throughput_mbps: 0,
    queue_depth: 0,
    lost_packets: 0,
    retransmissions: 0,
    mean_latency_ms: null,
    occluded: false,
    occluding_obstacle_ids: [],
    prb_used: 0,
    handover_count: 0,
  }
}

/** A run of the corridor as it stands: its job, and once it has one, its run, with the manifest the workspace has read of it. */
export function RunInspection({
  job,
  runId,
  failure,
  manifest = null,
}: {
  readonly job: JobResource | null
  readonly runId: string | null
  readonly failure: Failure
  readonly manifest?: TwinRunManifestJson | null
}): ReactElement {
  if (job === null && runId === null) {
    return <EmptyState title="尚未运行这个场景。" hint="在「运行」里选一个引擎并点击「运行这个场景」；作业走完平台的六个阶段后，它的运行在场景里回放。" />
  }
  const items: DescriptionItem[] = [
    { label: "作业", content: <span className="font-mono text-sm">{job?.job_id ?? "—"}</span> },
    ...(job === null ? [] : [{ label: "作业状态", content: <StatusPill status={job.status} /> }]),
    ...(manifest === null ? [] : [{ label: "运行", content: <span className="font-mono text-sm">{manifest.run_id}</span> }]),
    ...(manifest === null
      ? []
      : [
          { label: "引擎", content: <Badge>{ENGINE_LABEL[manifest.engine_backend] ?? manifest.engine_backend}</Badge> },
          { label: "置信级别", content: manifest.confidence_level },
        ]),
  ]
  const endedBadly = job !== null && (job.status === "failed" || job.status === "cancelled")
  return (
    <>
      {failure !== null && <ErrorNotice error={failure} headline="无法读取这次作业的状态：" />}
      <DescriptionList items={items} />
      {job?.status === "pending" && <LoadingNotice label="作业在队列中等待…" />}
      {job?.status === "running" && <LoadingNotice label="作业正在运行…" />}
      {endedBadly && job !== null && (
        <AlertNotice>
          这次作业以「{job.status === "failed" ? "失败" : "已取消"}」结束{job.error_code === null ? "" : `，错误码 ${job.error_code}`}，没有产生运行；页面不会显示任何代替它的结果。
        </AlertNotice>
      )}
    </>
  )
}

/** Two runs of the corridor set side by side, through the platform's comparison. */
export function RunComparison({ scenarioId, unheaded = false }: { readonly scenarioId: string; readonly unheaded?: boolean }): ReactElement {
  const client = useGatewayClient()
  const [runs, setRuns] = useState<readonly RunSummaryJson[] | null>(null)
  const [failure, setFailure] = useState<Failure>(null)
  const [engineOf, setEngineOf] = useState<Readonly<Record<string, string>>>({})
  const [baselineRunId, setBaselineRunId] = useState("")
  const [otherRunId, setOtherRunId] = useState("")
  const [comparison, setComparison] = useState<CompareRunsResponseJson | null>(null)
  const [compareFailure, setCompareFailure] = useState<Failure>(null)
  const [comparing, setComparing] = useState(false)

  useEffect(() => {
    let current = true
    fetchRuns(client, RUNS_OFFERED).then(
      (answer) => {
        if (!current) {
          return
        }
        const ofScenario = answer.filter((run) => run.scenario_id === scenarioId)
        setRuns(ofScenario)
        setFailure(null)
        // Which engine made each run is said by its manifest alone; the listing does not say.
        void Promise.all(ofScenario.map((run) => fetchRunBackend(client, run.run_id).then((backend) => [run.run_id, backend ?? ""] as const))).then((entries) => {
          if (current) {
            setEngineOf(Object.fromEntries(entries))
          }
        })
      },
      (error: unknown) => {
        if (current) {
          setFailure(error)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, scenarioId])

  const ready = baselineRunId !== "" && otherRunId !== "" && baselineRunId !== otherRunId

  const compare = (): void => {
    if (!ready || comparing) {
      return
    }
    setComparing(true)
    setCompareFailure(null)
    compareRuns(client, { run_ids: [baselineRunId, otherRunId], baseline_run_id: baselineRunId }).then(
      (answer) => {
        setComparison(answer)
        setComparing(false)
      },
      (error: unknown) => {
        setCompareFailure(error)
        setComparing(false)
      },
    )
  }

  const baseline = comparison?.runs.find((run) => run.run_id === comparison.baseline_run_id)
  const compared = comparison?.runs.find((run) => run.run_id !== comparison.baseline_run_id)
  const labelOf = (run: RunComparisonJson): string =>
    `${run.run_id} · ${ENGINE_LABEL[run.engine_backend] ?? run.engine_backend} · ${run.confidence_level}`

  return (
    <Panel
      label="双引擎对比"
      unheaded={unheaded}
      description={unheaded ? undefined : "把高速异构场景的两次运行并排放置：一次由 Python 引擎作出，一次由容器化 ns-3 + 5G-LENA 引擎作出，逐项给出差值。"}
      extra={
        <Button variant="outline" loading={comparing} disabled={!ready} onClick={compare}>
          对比两次运行
        </Button>
      }
    >
      {failure !== null && <ErrorNotice error={failure} headline="无法读取运行列表：" />}
      {runs === null && failure === null && <LoadingNotice label="正在读取运行列表…" />}
      {runs !== null && runs.length < 2 && (
        <p className="text-sm leading-6 text-muted-foreground">这个场景至少要有两次运行才能对比；现在有 {runs.length} 次。</p>
      )}
      {runs !== null && runs.length >= 2 && (
        <div className="grid gap-x-6 gap-y-4">
          <LabeledField label="基准运行" hint="差值以这次运行为准。">
            <SelectBox value={baselineRunId} onChange={(event) => setBaselineRunId(event.target.value)}>
              <option value="">选择运行</option>
              {runs.map((run) => (
                <option key={run.run_id} value={run.run_id}>
                  {`${run.run_id}${engineWord(engineOf[run.run_id])}`}
                </option>
              ))}
            </SelectBox>
          </LabeledField>
          <LabeledField label="对照运行" hint="与基准比较的那次运行。">
            <SelectBox value={otherRunId} onChange={(event) => setOtherRunId(event.target.value)}>
              <option value="">选择运行</option>
              {runs.map((run) => (
                <option key={run.run_id} value={run.run_id}>
                  {`${run.run_id}${engineWord(engineOf[run.run_id])}`}
                </option>
              ))}
            </SelectBox>
          </LabeledField>
        </div>
      )}
      {compareFailure !== null && <ErrorNotice error={compareFailure} headline="无法对比这两次运行：" />}
      {comparison !== null && baseline !== undefined && compared !== undefined && (
        <>
          {!comparison.comparable && <AlertNotice>这两次运行的引擎或置信级别不同，差值仅供参考：它们不是在同等条件下作出的。</AlertNotice>}
          <DataTable
            caption="运行对比表"
            bare
            tableClassName="text-xs"
            columns={["指标", "单位", labelOf(baseline), labelOf(compared), "差值"]}
          >
            {(comparison.deltas[compared.run_id] ?? []).map((delta) => (
              <tr key={delta.metric}>
                <td className="font-mono">{delta.metric}</td>
                <td>{delta.unit === "" ? "—" : delta.unit}</td>
                <td className="cell-number">{formatWithUnit(delta.baseline, delta.unit)}</td>
                <td className="cell-number">{formatWithUnit(delta.value, delta.unit)}</td>
                <td className="cell-number">{delta.delta === null ? "—" : `${delta.delta > 0 ? "+" : ""}${formatWithUnit(delta.delta, delta.unit)}`}</td>
              </tr>
            ))}
          </DataTable>
        </>
      )}
    </Panel>
  )
}

/** Live data bound to the corridor's nodes. */
export function LiveBinding({ live, streams, streamId, onChooseStream }: {
  readonly live: ReturnType<typeof useRealtimeStream>
  readonly streams: readonly RealtimeStreamResponseJson[] | null
  readonly streamId: string
  readonly onChooseStream: (streamId: string) => void
}): ReactElement {
  const entities = live.entities
  const readings: readonly LiveReading[] = live.readings
  return (
    <Panel label="实时绑定" description="把一条实时数据流绑定到场景里的节点：节点移到最新上报的位置，读数标明来自现场实测。">
      <LabeledField label="实时数据流">
        <SelectBox value={streamId} onChange={(event) => onChooseStream(event.target.value)}>
          <option value="">不绑定数据流</option>
          {(streams ?? []).map((stream) => (
            <option key={stream.config.stream_id} value={stream.config.stream_id}>
              {stream.config.name === "" ? stream.config.stream_id : stream.config.name}
            </option>
          ))}
        </SelectBox>
      </LabeledField>
      <p className="text-xs leading-5 text-muted-foreground">连接状态：{SOCKET_WORD[live.socket]}</p>
      {streamId !== "" && live.snapshotFailure !== null && <ErrorNotice error={live.snapshotFailure} headline="无法读取数据流的状态：" />}
      {entities.length === 0 ? (
        <p className="text-sm leading-6 text-muted-foreground">这条数据流还没有上报任何节点。</p>
      ) : (
        <>
          <DataTable caption="实时绑定表" bare tableClassName="text-xs" columns={["节点", "坐标（m）", "状态", "来源"]}>
            {entities.map((entity) => (
              <tr key={entity.key}>
                <td className="font-mono">{entity.nodeId}</td>
                <td className="tabular-nums">{entity.positionM === null ? "尚未上报位置" : entity.positionM.map(formatMeasure).join(", ")}</td>
                <td>{entity.status}</td>
                <td>实测（实时）</td>
              </tr>
            ))}
          </DataTable>
          <ul aria-label="实时读数" className="grid grid-cols-2 gap-3">
            {readings.map((measure) => (
              <LiveSparklineCard
                key={`${measure.nodeId}·${measure.field}`}
                title={`${measure.nodeId} · ${measure.field}`}
                values={measure.values}
                unit={readingUnit(measure.field)}
                source={{ kind: "live" }}
              />
            ))}
          </ul>
        </>
      )}
    </Panel>
  )
}
