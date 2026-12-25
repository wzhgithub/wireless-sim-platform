/**
 * The High-Speed Heterogeneous Network workbench (feature 71): the corridor's standard preset —
 * twenty base stations and a thousand heterogeneous terminals, pedestrians, vehicles, UAVs and
 * cameras, with relays, monitors and jammers among them, for sixty seconds — seen in three
 * dimensions or as a plan, run on either engine, and two runs of the two engines set side by side.
 *
 * A run is made the way every run of a twin session is: a session is opened on the scene for the
 * engine chosen, its run is queued as a job, and the job is read until it ends and names the run it
 * made, which is then played back here. The two engines are never confused: an engine this host
 * cannot run is named with the reason, a run refused for it is shown as not having run, and the
 * Python engine's result is never put in the place of the containerized one's.
 *
 * A stream of live events may be bound to the nodes: a node a stream reported on stands where its
 * newest report put it, and each of its readings says it was measured live.
 */

import { memo, useEffect, useMemo, useState } from "react"
import type { ReactElement } from "react"
import { GatewayError } from "../../api/gatewayClient"
import { useGatewayClient } from "../../session/SessionContext"
import { jobRunId } from "../../pages/jobs/jobsApi"
import type { JobResource } from "../../pages/jobs/jobsApi"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { AlertNotice, Badge, Button, DataTable, DescriptionList, EmptyState, LabeledField, Panel, RadioChoice, SelectBox, StatCard, StatGrid } from "../../ui/kit"
import type { DescriptionItem } from "../../ui/kit"
import { fetchEngineBackends, fetchTwinRunManifest, fetchTwinVenue } from "../api/twinClient"
import type { EngineBackendListResponseJson, TerminalWindowSampleJson, TwinRunManifestJson, TwinSceneBundleResponseJson, TwinVenueJson } from "../api/types"
import { formatMeasure, formatWithUnit } from "../datacenter/format"
import { fetchRunBackend, fetchRuns } from "../datacenter/datacenterApi"
import type { RunSummaryJson } from "../datacenter/datacenterApi"
import { PlaybackBar } from "../playback/PlaybackBar"
import { PlaybackOverlay } from "../playback/PlaybackOverlay"
import { usePlaybackController } from "../playback/usePlaybackController"
import { TerminalList } from "../panels/TerminalList"
import { LiveSparklineCard } from "../realtime/LiveSparklineCard"
import { readingUnit } from "../realtime/liveBinding"
import type { LiveEntity, LiveReading } from "../realtime/liveBinding"
import { fetchStreams } from "../realtime/realtimeApi"
import type { RealtimeStreamResponseJson } from "../api/types"
import { SOCKET_WORD, useRealtimeStream } from "../realtime/useRealtimeStream"
import { useCameraControls } from "../viewport3d/cameraControls"
import { Viewport3D } from "../viewport3d/Viewport3D"
import { StatusPill } from "../shared/StatusPill"
import { buildTwinScene } from "../shared/twinScene"
import type { TwinScene } from "../shared/twinScene"
import { compareRuns, fetchHighSpeedPreset, openSession, readJob, runSession } from "./highspeedApi"
import type { CompareRunsResponseJson, RunComparisonJson } from "./highspeedApi"
import { castMetaOf, nodeMixOf, withLivePositions } from "./nodeMix"
import type { PlaybackNodeInfoJson } from "../api/types"

/** How often a job that is still going is read again. */
const JOB_POLL_MS = 2000

/** How many of the user's runs are offered for the comparison. */
const RUNS_OFFERED = 25

/** The refusal that means an engine cannot be run on this host. */
const ENGINE_UNAVAILABLE = "ENGINE_UNAVAILABLE"

/** A request the gateway refused, as the typed errors leave it. */
type Failure = unknown

const ENGINE_LABEL: Readonly<Record<string, string>> = {
  python_ref: "Python 引擎",
  ns3_5g_lena: "ns-3 + 5G-LENA 引擎",
}

/** The engine that made a run, as an option's name says it; nothing until the run's manifest has been read. */
const engineWord = (backend: string | undefined): string => (backend === undefined || backend === "" ? "" : ` · ${ENGINE_LABEL[backend] ?? backend}`)

/** Whether a job has ended, whichever way. */
const jobEnded = (job: JobResource): boolean => job.status === "succeeded" || job.status === "failed" || job.status === "cancelled"

/** What a host says of one engine backend, in a sentence. */
function engineNote(status: { readonly backend: string; readonly available: boolean; readonly reason: string | null } | undefined): string {
  if (status === undefined) {
    return "此主机对这个引擎的状态尚未读到。"
  }
  const name = ENGINE_LABEL[status.backend] ?? status.backend
  return status.available
    ? `此主机可以运行${name}。`
    : `此主机现在不能运行${name}（${status.reason ?? "原因未知"}）；不会用另一个引擎代替它。`
}

/** A terminal as a window of the playback shows it, for a node whose place a stream reported: nothing else of it is known. */
function sampleOfLive(entity: LiveEntity): TerminalWindowSampleJson {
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

/** The view of the corridor and the list of its terminals, for a scene already built. */
function SceneView({ scene, samples, terminals, controls }: {
  readonly scene: TwinScene
  readonly samples: ReadonlyMap<string, TerminalWindowSampleJson>
  readonly terminals: readonly PlaybackNodeInfoJson[]
  /** The playback's controls where a run is shown; null for the preset before any run. */
  readonly controls: ReturnType<typeof usePlaybackController> | null
}): ReactElement {
  const camera = useCameraControls(null)
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const locate = (nodeId: string): void => {
    setSelectedNodeId(nodeId)
    camera.locate(nodeId)
  }
  return (
    <Panel label="场景视图" description="高速异构走廊：基站沿走廊排开，列车、汽车、无人机与行人终端穿行其间；上报了实时位置的节点画在最新位置。">
      <div className="subpage-viewport relative">
        <Viewport3D scene={scene} selectedNodeId={selectedNodeId} onSelect={setSelectedNodeId} camera={camera} className="h-[30rem]" />
        {controls !== null && <PlaybackOverlay controls={controls} />}
      </div>
      {controls !== null && (
        <>
          <PlaybackBar controls={controls} />
          {controls.status === "ready" && controls.error !== null && <ErrorNotice error={controls.error} headline="无法读取这一段运行：" onRetry={() => controls.retryPage()} />}
        </>
      )}
      <TerminalList nodes={terminals} samples={samples} selectedNodeId={selectedNodeId} onSelect={setSelectedNodeId} onLocate={locate} className="terminal-list" />
    </Panel>
  )
}

/**
 * The preset before any run: its cast where the scene puts it, and the nodes a stream reported on
 * where it put them. It is drawn again only when one of those changes, not each time the page
 * around it has something else to say: a thousand nodes are slow to draw.
 */
const PresetScene = memo(function PresetScene({ preset, venue, liveEntities }: {
  readonly preset: TwinSceneBundleResponseJson
  readonly venue: TwinVenueJson | null
  readonly liveEntities: readonly LiveEntity[]
}): ReactElement {
  const cast = useMemo(() => castMetaOf(preset.bundle), [preset])
  const scene = useMemo(() => withLivePositions(buildTwinScene({ venue, meta: cast, frame: null, selectedNodeId: null }), liveEntities), [venue, cast, liveEntities])
  const samples = useMemo(() => new Map(liveEntities.filter((entity) => entity.positionM !== null).map((entity) => [entity.nodeId, sampleOfLive(entity)] as const)), [liveEntities])
  return (
    <SceneView
      scene={scene}
      samples={samples}
      terminals={cast.nodes.filter((node) => node.role === "terminal")}
      controls={null}
    />
  )
})

/** A run of the preset played back: the run's cast and windows, with the nodes a stream reported on where it put them. Drawn again only when they change. */
const RunScene = memo(function RunScene({ runId, venue, liveEntities }: { readonly runId: string; readonly venue: TwinVenueJson | null; readonly liveEntities: readonly LiveEntity[] }): ReactElement {
  const playback = usePlaybackController(runId)
  const { meta, frame } = playback
  const scene = useMemo(
    () => withLivePositions(buildTwinScene({ venue, meta, frame, selectedNodeId: null }), liveEntities),
    [venue, meta, frame, liveEntities],
  )
  const samples = useMemo(
    () => new Map<string, TerminalWindowSampleJson>([...(frame?.terminals ?? []).map((sample) => [sample.node_id, sample] as const), ...liveEntities.filter((entity) => entity.positionM !== null).map((entity) => [entity.nodeId, sampleOfLive(entity)] as const)]),
    [frame, liveEntities],
  )
  if (playback.status === "failed") {
    return <Panel label="场景视图"><ErrorNotice error={playback.error} headline="无法回放这次运行：" /></Panel>
  }
  return (
    <SceneView
      scene={scene}
      samples={samples}
      terminals={(meta?.nodes ?? []).filter((node) => node.role === "terminal")}
      controls={playback}
    />
  )
})

/** A run of the corridor as it stands: its job, and once it has one, its run. */
function RunInspection({ job, runId, failure }: { readonly job: JobResource | null; readonly runId: string | null; readonly failure: Failure }): ReactElement {
  const client = useGatewayClient()
  const [manifest, setManifest] = useState<TwinRunManifestJson | null>(null)
  const [manifestFailure, setManifestFailure] = useState<Failure>(null)

  useEffect(() => {
    if (runId === null) {
      return
    }
    let current = true
    fetchTwinRunManifest(client, runId).then(
      (answer) => {
        if (current) {
          setManifest(answer)
        }
      },
      (error: unknown) => {
        if (current) {
          setManifestFailure(error)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, runId])

  if (job === null && runId === null) {
    return <EmptyState title="尚未运行这个场景。" hint="在旁边选一个引擎并点击「运行这个场景」；作业走完平台的六个阶段后，它的运行在上面的视图里回放。" />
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
      {manifestFailure !== null && <ErrorNotice error={manifestFailure} headline="无法读取这次运行的清单：" />}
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
function RunComparison({ scenarioId }: { readonly scenarioId: string }): ReactElement {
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
      description="把高速异构场景的两次运行并排放置：一次由 Python 引擎作出，一次由容器化 ns-3 + 5G-LENA 引擎作出，逐项给出差值。"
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
        <div className="grid gap-x-6 gap-y-4 md:grid-cols-2">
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
function LiveBinding({ live, streams, streamId, onChooseStream }: {
  readonly live: ReturnType<typeof useRealtimeStream>
  readonly streams: readonly RealtimeStreamResponseJson[] | null
  readonly streamId: string
  readonly onChooseStream: (streamId: string) => void
}): ReactElement {
  const entities = live.entities
  const readings: readonly LiveReading[] = live.readings
  return (
    <Panel label="实时绑定" description="把一条实时数据流绑定到场景里的节点：节点移到最新上报的位置，读数标明来自现场实测。">
      <LabeledField label="实时数据流" className="w-64">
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
          <ul aria-label="实时读数" className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-4">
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

/** The High-Speed Heterogeneous Network workbench. */
export function HighSpeedWorkbench(): ReactElement {
  const client = useGatewayClient()
  const [preset, setPreset] = useState<TwinSceneBundleResponseJson | null>(null)
  const [presetFailure, setPresetFailure] = useState<Failure>(null)
  const [venue, setVenue] = useState<TwinVenueJson | null>(null)
  const [engines, setEngines] = useState<EngineBackendListResponseJson | null>(null)
  const [engine, setEngine] = useState<"python_ref" | "ns3_5g_lena">("python_ref")
  const [launching, setLaunching] = useState(false)
  const [launchFailure, setLaunchFailure] = useState<Failure>(null)
  const [engineRefusal, setEngineRefusal] = useState<{ readonly message: string; readonly reason: string } | null>(null)
  const [job, setJob] = useState<JobResource | null>(null)
  const [jobFailure, setJobFailure] = useState<Failure>(null)
  const [runId, setRunId] = useState<string | null>(null)
  const [streams, setStreams] = useState<readonly RealtimeStreamResponseJson[] | null>(null)
  const [streamId, setStreamId] = useState("")
  const live = useRealtimeStream(streamId === "" ? null : streamId)

  useEffect(() => {
    let current = true
    fetchHighSpeedPreset(client).then(
      (answer) => {
        if (!current) {
          return
        }
        setPreset(answer)
        setPresetFailure(null)
        // The view draws what the corridor's venue holds; without its document it draws the nodes alone.
        fetchTwinVenue(client, answer.bundle.venue.venue_id, answer.bundle.venue.version).then(
          (read) => {
            if (current) {
              setVenue(read.venue)
            }
          },
          () => undefined,
        )
      },
      (error: unknown) => {
        if (current) {
          setPresetFailure(error)
        }
      },
    )
    fetchEngineBackends(client).then(
      (answer) => {
        if (current) {
          setEngines(answer)
        }
      },
      // Which engine can run stays unsaid until the engines are read; the gateway still refuses a run it cannot make.
      () => undefined,
    )
    fetchStreams(client).then(
      (answer) => {
        if (current) {
          setStreams(answer.streams)
        }
      },
      () => {
        if (current) {
          setStreams([])
        }
      },
    )
    return () => {
      current = false
    }
  }, [client])

  // The job is read until it ends, and the run it names is then the run inspected.
  const jobId = job?.job_id ?? null
  useEffect(() => {
    if (jobId === null) {
      return
    }
    let current = true
    const timer = window.setInterval(() => void read(), JOB_POLL_MS)
    const read = (): void => {
      readJob(client, jobId).then(
        (answer) => {
          if (!current) {
            return
          }
          setJob(answer)
          setJobFailure(null)
          const made = jobRunId(answer)
          if (made !== null) {
            setRunId(made)
          }
          if (jobEnded(answer)) {
            window.clearInterval(timer)
          }
        },
        (error: unknown) => {
          if (current) {
            setJobFailure(error)
          }
        },
      )
    }
    void read()
    return () => {
      current = false
      window.clearInterval(timer)
    }
  }, [client, jobId])

  const backendOf = engines?.backends.find((status) => status.backend === engine)
  const engineIsKnownUnavailable = backendOf !== undefined && !backendOf.available

  const launch = (): void => {
    if (preset === null || launching || engineIsKnownUnavailable) {
      return
    }
    setLaunching(true)
    setLaunchFailure(null)
    setEngineRefusal(null)
    setJob(null)
    setRunId(null)
    openSession(client, { bundle: preset.bundle, engineBackend: engine, windowMs: 100 })
      .then((session) => runSession(client, session.session_id))
      .then(
        (queued) => {
          setLaunching(false)
          setJob(queued)
        },
        (error: unknown) => {
          setLaunching(false)
          if (error instanceof GatewayError && error.code === ENGINE_UNAVAILABLE) {
            const reason = error.details["reason"]
            setEngineRefusal({ message: error.message, reason: typeof reason === "string" ? reason : "" })
            return
          }
          setLaunchFailure(error)
        },
      )
  }

  const mix = preset === null ? null : nodeMixOf(preset.bundle)
  const liveEntities = live.entities

  return (
    <div className="flex min-w-0 flex-col gap-6">
      {presetFailure !== null && <ErrorNotice error={presetFailure} headline="无法读取高速异构预设：" />}
      {preset === null && presetFailure === null && <LoadingNotice label="正在读取高速异构预设…" />}
      {mix !== null && (
        <section aria-label="标配规模" className="flex flex-col gap-2">
          <StatGrid className="md:grid-cols-5" note="高速异构走廊的标配规模，由预设场景本身数出。">
            <StatCard label="基站" value={String(mix.stations)} />
            <StatCard label="终端" value={mix.terminals.toLocaleString("en-US")} />
            <StatCard label="支持节点" value={String(mix.support)} />
            <StatCard label="节点合计" value={mix.total.toLocaleString("en-US")} />
            <StatCard label="时长" value={`${formatMeasure(mix.durationS)} s`} />
          </StatGrid>
        </section>
      )}
      <div className="subpage-columns">
        <div className="flex min-w-0 flex-col gap-6">
          {preset !== null &&
            (runId === null ? (
              <PresetScene preset={preset} venue={venue} liveEntities={liveEntities} />
            ) : (
              <RunScene key={runId} runId={runId} venue={venue} liveEntities={liveEntities} />
            ))}
          <Panel label="运行检查" description="这次运行由哪个引擎作出、它的作业走到了哪一步，以及它产生的运行。">
            <RunInspection job={job} runId={runId} failure={jobFailure} />
          </Panel>
        </div>
        <div className="flex min-w-0 flex-col gap-6">
          {mix !== null && (
            <Panel label="节点构成" description="异构节点的构成，每一类都从预设场景数出。" flush>
              <DataTable caption="节点构成表" bare tableClassName="text-xs" columns={["类别", "数量", "说明"]}>
                {mix.rows.map((row) => (
                  <tr key={row.label}>
                    <td>{row.label}</td>
                    <td className="cell-number">{row.count.toLocaleString("en-US")}</td>
                    <td className="text-muted-foreground">{row.note}</td>
                  </tr>
                ))}
              </DataTable>
            </Panel>
          )}
          <Panel label="运行" description="选一个引擎并运行这个场景；作业走完平台的六个阶段后，运行在上面的视图里回放。">
            <RadioChoice
              legend="仿真引擎"
              name="engine-backend"
              value={engine}
              onChange={(value) => {
                setEngine(value)
                setEngineRefusal(null)
              }}
              options={[
                { value: "python_ref", label: "Python 引擎（默认，无需编译）", description: "平台自带的仿真引擎：零编译，覆盖本场景用到的原语。" },
                {
                  value: "ns3_5g_lena",
                  label: "ns-3 + 5G-LENA 引擎（容器化）",
                  description: "完整的 3GPP 5G NR 协议栈；需要主机上装有容器镜像，且不会回退到 Python 引擎。",
                },
              ]}
            />
            <p role="status" className="text-sm leading-6 text-muted-foreground">
              {engineNote(backendOf)}
            </p>
            {engineRefusal !== null && (
              <AlertNotice>
                引擎不可用（{ENGINE_UNAVAILABLE}）：{ENGINE_LABEL[engine] ?? engine} 这次没有运行，也没有回退到 Python 引擎。
                {engineRefusal.reason === "" ? "" : ` 原因：${engineRefusal.reason}。`} 网关返回：{engineRefusal.message}
              </AlertNotice>
            )}
            {launchFailure !== null && <ErrorNotice error={launchFailure} headline="无法运行这个场景：" />}
            <div>
              <Button loading={launching} disabled={preset === null || engineIsKnownUnavailable} onClick={launch}>
                运行这个场景
              </Button>
            </div>
          </Panel>
          {preset !== null && <RunComparison key={preset.bundle.scenario.scenario_id} scenarioId={preset.bundle.scenario.scenario_id} />}
        </div>
      </div>
      <LiveBinding live={live} streams={streams} streamId={streamId} onChooseStream={setStreamId} />
    </div>
  )
}
