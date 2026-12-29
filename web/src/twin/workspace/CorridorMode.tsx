/**
 * The high-speed corridor as a mode of the Twin Workspace (features 71 and 74): the corridor's
 * standard preset — twenty base stations and a thousand heterogeneous terminals, pedestrians,
 * vehicles, UAVs and cameras, with relays, monitors and jammers among them, for sixty seconds —
 * drawn in the scene that fills the window of the one screen (ADR-0014), in three dimensions or as
 * a plan, with the way to run it on either engine in the panel docked at the right.
 *
 * The corridor's address opens the workspace on the corridor, as the workbench's address opens it on
 * a session and a playback's on a run. Before any run, the scene is the preset's script: every node
 * where the scene puts it, and the bar says plainly that nothing on it was computed. A run is made
 * the way every run of a twin session is: a session is opened on the scene for the engine chosen,
 * its run is queued as a job, and the job is read until it ends and names the run it made, which is
 * then played in the same scene, under the same bar. The two engines are never confused: an engine
 * this host cannot run is named with the reason, a run refused for it is shown as not having run,
 * and the Python engine's result is never put in the place of the containerized one's.
 *
 * What stands in the dock: the way to run the scene and the inspection of the run on the overview;
 * the stations and the nodes in support of the terminals on their page; the thousand terminals in a
 * list on theirs; the breakdown of the nodes and the way to the comparison of two runs — a drawer —
 * and to the demonstrations on the experiments'; and live data bound to the nodes on the data page.
 * A stream of live events may be bound to the nodes: a node a stream reported on stands where its
 * newest report put it, and each of its readings says it was measured live.
 */

import { useEffect, useMemo, useRef, useState } from "react"
import type { ReactElement } from "react"
import { useNavigate } from "react-router-dom"
import { GatewayError } from "../../api/gatewayClient"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice } from "../../results/RequestStates"
import { AlertNotice, Button, DataTable, Panel, RadioChoice, StatCard, StatGrid, StatusTag } from "../../ui/kit"
import { jobRunId } from "../../pages/jobs/jobsApi"
import type { JobResource } from "../../pages/jobs/jobsApi"
import { formatCount, formatDb, formatRatio } from "../../results/metrics"
import { fetchEngineBackends, fetchTwinRunManifest, fetchTwinVenue } from "../api/twinClient"
import type { EngineBackendListResponseJson, TerminalWindowSampleJson, TwinRunManifestJson, TwinSceneBundleResponseJson, TwinVenueJson } from "../api/types"
import { confidenceLevelOf } from "../shared/ConfidenceBadge"
import { ConfidenceBadge } from "../shared/ConfidenceBadge"
import { buildTwinScene, linkTrafficOf, linksOf, trafficFlowsOf } from "../shared/twinScene"
import { useTerminology } from "../terminology/TerminologyProvider"
import { TerminalList } from "../panels/TerminalList"
import { TerminalLiveStrip } from "../panels/TerminalLiveStrip"
import { PlaybackBar } from "../playback/PlaybackBar"
import { PlaybackOverlay } from "../playback/PlaybackOverlay"
import { usePlaybackController } from "../playback/usePlaybackController"
import type { PlaybackController } from "../playback/usePlaybackController"
import { usePlaybackShortcuts } from "../playback/usePlaybackShortcuts"
import type { RealtimeStreamResponseJson } from "../api/types"
import { fetchStreams } from "../realtime/realtimeApi"
import { useRealtimeStream } from "../realtime/useRealtimeStream"
import { canDraw3D } from "../workbench/WorkbenchStage"
import type { StageMode } from "../workbench/WorkbenchStage"
import type { PlanView } from "../viewport2d/projection"
import { useCameraControls } from "../viewport3d/cameraControls"
import { HIGH_SPEED_PRESET_ID } from "../architecture/shippedVenues"
import { fetchHighSpeedPreset, openSession, readJob, runSession } from "../highspeed/highspeedApi"
import { castMetaOf, nodeMixOf, withLivePositions } from "../highspeed/nodeMix"
import { ENGINE_LABEL, LiveBinding, RunComparison, RunInspection, engineNote, sampleOfLive } from "../highspeed/CorridorPanels"
import { TwinWorkspaceFrame } from "./TwinWorkspaceFrame"
import type { WorkspaceTab } from "./TwinWorkspaceFrame"
import type { WorkspacePanel, WorkspaceView } from "./workspaceAddress"
import { WorkspaceDrawer } from "./WorkspaceDrawer"
import { RunTimeline } from "./RunTimeline"
import { WorkspaceStage, ViewControls } from "./WorkspaceStage"
import { useHostLoad } from "./useHostLoad"
import { useVenueChoices } from "./useVenueChoices"
import { WORKSPACE_PART_PATH, WORKSPACE_PART_TITLE } from "./workspaceRoutes"
import { withQuery } from "../architecture/twinRoutes"

/** How often a job that is still going is read again. */
const JOB_POLL_MS = 2000

/** The refusal that means an engine cannot be run on this host. */
const ENGINE_UNAVAILABLE = "ENGINE_UNAVAILABLE"

/** The engines a run of the corridor may be made on. */
type CorridorEngine = "python_ref" | "ns3_5g_lena"

/** A request the gateway refused, as the typed errors leave it. */
type Failure = unknown

/** Whether a job has ended, whichever way. */
const jobEnded = (job: JobResource): boolean => job.status === "succeeded" || job.status === "failed" || job.status === "cancelled"

/** A duration as the page writes it: whole seconds whole, a fraction kept to what the measure holds. */
const formatDuration = (seconds: number): string => (Number.isInteger(seconds) ? String(seconds) : seconds.toFixed(1))

/** The choices the page offers between the two engines, as the run panel names them. */
const ENGINE_OPTIONS: readonly { readonly value: CorridorEngine; readonly label: string; readonly description: string }[] = [
  { value: "python_ref", label: "Python 引擎（默认，无需编译）", description: "平台自带的仿真引擎：零编译，覆盖本场景用到的原语。" },
  { value: "ns3_5g_lena", label: "ns-3 + 5G-LENA 引擎（容器化）", description: "完整的 3GPP 5G NR 协议栈；需要主机上装有容器镜像，且不会回退到 Python 引擎。" },
]

/**
 * Reads the run the job made, as the playback does, and hands what it shows to the mode. A run
 * named anew is read anew; the mode keeps the controller it was last handed.
 */
function RunSource({ runId, onState }: { readonly runId: string; readonly onState: (controls: PlaybackController) => void }): null {
  const controls = usePlaybackController(runId)
  const latest = useRef(onState)
  latest.current = onState
  useEffect(() => {
    latest.current(controls)
  })
  return null
}

/** The high-speed corridor, in the one screen of the workspace. */
export interface CorridorModeProps {
  /** How the address asks the scene to be shown and the dock beside it to stand. */
  readonly view: WorkspaceView
  /** Asks for the dock another way: opened again where it was collapsed, or open where it named a page. */
  readonly onPanelChange: (panel: WorkspacePanel) => void
}

/** The high-speed heterogeneous corridor, in the one screen of the workspace. */
export function CorridorMode({ view, onPanelChange }: CorridorModeProps): ReactElement {
  const client = useGatewayClient()
  const navigate = useNavigate()
  const { t } = useTerminology()
  const host = useHostLoad(client)
  const [tab, setTab] = useState<WorkspaceTab>("overview")
  const [compareOpen, setCompareOpen] = useState(false)
  const [mode, setMode] = useState<StageMode>(() => (canDraw3D() ? "3d" : "plan"))
  const [planView, setPlanView] = useState<PlanView | null>(null)
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  // The camera follows the terminal the person chose, then the one the address names.
  const camera = useCameraControls(selectedNodeId, view.followNodeId)

  // The preset, its venue, the engines this host can run, and the streams of live data.
  const [preset, setPreset] = useState<TwinSceneBundleResponseJson | null>(null)
  const [presetFailure, setPresetFailure] = useState<Failure>(null)
  const [venue, setVenue] = useState<TwinVenueJson | null>(null)
  const [engines, setEngines] = useState<EngineBackendListResponseJson | null>(null)
  const [engine, setEngine] = useState<CorridorEngine>("python_ref")
  const [launching, setLaunching] = useState(false)
  const [launchFailure, setLaunchFailure] = useState<Failure>(null)
  const [engineRefusal, setEngineRefusal] = useState<{ readonly message: string; readonly reason: string } | null>(null)
  const [job, setJob] = useState<JobResource | null>(null)
  const [jobFailure, setJobFailure] = useState<Failure>(null)
  const [runId, setRunId] = useState<string | null>(null)
  const [manifest, setManifest] = useState<TwinRunManifestJson | null>(null)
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
        // The scene draws what the corridor's venue holds; without its document it draws the nodes alone.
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

  // The job is read until it ends, and the run it names is then the run inspected and played.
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

  // The run's manifest says its confidence and its engine: read once for the bar and the inspection.
  useEffect(() => {
    setManifest(null)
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
      // A manifest that cannot be read leaves the bar without a confidence to name; the playback's own shape still says it.
      () => undefined,
    )
    return () => {
      current = false
    }
  }, [client, runId])

  // The playback of the run on screen: handed up by the source, and let go when there is none.
  const [playback, setPlayback] = useState<PlaybackController | null>(null)
  useEffect(() => {
    if (runId === null) {
      setPlayback(null)
    }
  }, [runId])
  const latest = useRef(playback)
  latest.current = playback
  usePlaybackShortcuts({
    onTogglePlay: () => latest.current?.toggle(),
    onStep: (delta) => latest.current?.stepWindow(delta),
    onEscape: () => {
      setSelectedNodeId(null)
      camera.takePreset("overview")
    },
    onCameraKey: (preset) => camera.takePreset(preset),
  })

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

  // -- what is shown ------------------------------------------------------------------------------

  const mix = preset === null ? null : nodeMixOf(preset.bundle)
  const cast = useMemo(() => (preset === null ? null : castMetaOf(preset.bundle)), [preset])
  const meta = playback?.meta ?? null
  const frame = playback?.frame ?? null
  const liveEntities = live.entities
  // Which way each terminal's traffic runs is the preset's to say; how much ran is the window's.
  const flows = preset?.bundle.scenario["traffic_flows"]
  // The terminals are read once for a cast or a run's shape, so that a render which changes nothing
  // the scene reads does not make the traffic's ways, and with them the scene, again.
  const terminalIds = useMemo(
    () => (meta ?? cast)?.nodes.filter((node) => node.role === "terminal").map((node) => node.node_id),
    [meta, cast],
  )
  const linkTraffic = useMemo(() => linkTrafficOf(trafficFlowsOf(flows), terminalIds ?? [], frame), [flows, terminalIds, frame])
  // The scene is the preset's cast until a run's own shape is read, and the run's from then on: the
  // corridor never empties between the two.
  const links = useMemo(() => linksOf(preset?.bundle.scenario["logical_links"]), [preset])
  const scene = useMemo(
    () => withLivePositions(buildTwinScene({ venue, meta: meta ?? cast, frame, selectedNodeId, linkTraffic, links }), liveEntities),
    [venue, cast, meta, frame, selectedNodeId, linkTraffic, links, liveEntities],
  )
  const samples = useMemo(
    () =>
      new Map<string, TerminalWindowSampleJson>([
        ...(frame?.terminals ?? []).map((sample) => [sample.node_id, sample] as const),
        ...liveEntities.filter((entity) => entity.positionM !== null).map((entity) => [entity.nodeId, sampleOfLive(entity)] as const),
      ]),
    [frame, liveEntities],
  )
  // With a run on screen the cast is the run's own, once its shape is read; until then the preset's.
  const nodes = (meta?.nodes ?? cast?.nodes) ?? []
  const stations = nodes.filter((node) => node.role === "gateway")
  const support = nodes.filter((node) => node.role !== "gateway" && node.role !== "terminal")
  const terminals = nodes.filter((node) => node.role === "terminal")
  const events = meta?.events ?? []
  const level = confidenceLevelOf(manifest?.confidence_level ?? meta?.confidence_level ?? "")
  const engineBackend = meta?.engine_backend ?? manifest?.engine_backend ?? null

  const jobGoing = job !== null && !jobEnded(job)
  const jobEndedBadly = job !== null && (job.status === "failed" || job.status === "cancelled")
  const computing = launching || jobGoing
  const liveCount = liveEntities.filter((entity) => entity.positionM !== null).length

  const locate = (nodeId: string): void => {
    setSelectedNodeId(nodeId)
    camera.locate(nodeId)
  }

  // The line under the bar: what the scene on screen simplifies, read from what is drawn.
  const simplification =
    presetFailure !== null ? (
      <>
        <StatusTag tone="error">没有读到</StatusTag>
        <span>高速异构预设没有读到：画面上没有场景，也没有任何数字。</span>
      </>
    ) : preset === null || mix === null ? (
      <>
        <StatusTag tone="processing">正在读取</StatusTag>
        <span>正在读取高速异构预设…</span>
      </>
    ) : jobEndedBadly && job !== null ? (
      <>
        <StatusTag tone="error">作业{job.status === "failed" ? "失败" : "已取消"}</StatusTag>
        <span>
          这次作业以「{job.status === "failed" ? "失败" : "已取消"}」结束，没有产生运行；画面上仍是预设的脚本，没有任何数字代替它。
        </span>
      </>
    ) : computing ? (
      <>
        <StatusTag tone="processing">作业运行中</StatusTag>
        <span>
          {job === null ? `正在为${ENGINE_LABEL[engine] ?? engine}打开会话并排队作业` : `作业 ${job.job_id} 正由${ENGINE_LABEL[engine] ?? engine}计算`}
          ；作业走完平台的六个阶段后，它产生的运行在这里回放。画面上现在是预设的脚本，没有引擎计算的结果。
        </span>
      </>
    ) : runId !== null ? (
      level === null ? (
        <span>这次运行的置信级别未知（网关给出：{manifest?.confidence_level ?? "—"}）。</span>
      ) : (
        <ConfidenceBadge level={level} source="engine" engineBackend={engineBackend === "python_ref" || engineBackend === "ns3_5g_lena" ? engineBackend : undefined} explain />
      )
    ) : (
      <>
        <StatusTag tone="neutral">未运行</StatusTag>
        <span>
          走廊按预设场景「{preset.bundle.name}」的脚本绘制：{mix.stations} 座基站、{mix.terminals.toLocaleString("en-US")} 个终端
          {mix.support > 0 ? `与 ${mix.support} 个支持节点` : ""}站在脚本给的位置
          {liveCount > 0 ? `，其中 ${liveCount} 个站在实时数据流上报的最新位置` : ""}；画面上没有引擎计算的结果。运行这个场景后，数字由引擎给出。
        </span>
      </>
    )

  // The numbers always in reach above the tabs: the corridor's standard scale while nothing has run,
  // and the run's own once one is on screen — both counted or measured, never estimated.
  const network = frame?.network ?? null
  const numbers =
    mix === null ? undefined : runId === null || frame === null ? (
      <section aria-label="标配规模" className="flex flex-col gap-2">
        <StatGrid className="grid-cols-2 md:grid-cols-2">
          <StatCard inline label="基站" value={String(mix.stations)} />
          <StatCard inline label="终端" value={mix.terminals.toLocaleString("en-US")} />
          <StatCard inline label="支持节点" value={String(mix.support)} />
          <StatCard inline label="节点合计" value={mix.total.toLocaleString("en-US")} />
          <StatCard inline label="时长" value={`${formatDuration(mix.durationS)} s`} />
        </StatGrid>
        <p className="text-xs leading-5 text-muted-foreground">高速异构走廊的标配规模，由预设场景本身数出。</p>
      </section>
    ) : (
      <section aria-label="本窗口的网络" className="flex flex-col gap-2">
        <StatGrid className="grid-cols-2 md:grid-cols-2" note="播放头所在窗口里全网的数量，由引擎算出。">
          <StatCard inline label="发送的包" value={formatCount(network === null ? 0 : network.total_e2e_packets_sent)} />
          <StatCard inline label="送达的包" value={formatCount(network === null ? 0 : network.total_e2e_packets_delivered)} />
          <StatCard inline label="送达率" value={network === null ? "—" : formatRatio(network.e2e_delivery_ratio)} />
          <StatCard inline label="平均 SINR" value={network === null ? "—" : formatDb(network.mean_sinr_db)} />
        </StatGrid>
      </section>
    )

  /** The nodes of one kind in the scene, each with its place and the way to find it. */
  const castList = (name: string, listed: readonly { readonly node_id: string; readonly position_m: readonly [number, number, number] }[]): ReactElement =>
    listed.length === 0 ? (
      <p className="text-sm text-muted-foreground">这个场景没有{name}。</p>
    ) : (
      <ul aria-label={name} className="flex min-w-0 flex-col divide-y divide-border">
        {listed.map((node) => (
          <li key={node.node_id} className="flex min-w-0 items-center gap-2 py-2">
            <code className="min-w-0 flex-1 truncate text-xs text-foreground">{node.node_id}</code>
            <span className="text-xs text-muted-foreground">
              ({node.position_m[0].toFixed(1)}, {node.position_m[1].toFixed(1)}, {node.position_m[2].toFixed(1)}) m
            </span>
            <Button variant="ghost" size="sm" onClick={() => locate(node.node_id)}>
              定位
            </Button>
          </li>
        ))}
      </ul>
    )

  const scenarioId = preset?.bundle.scenario.scenario_id ?? ""

  const panels = {
    overview: (
      <>
        {runId !== null && <RunSource key={runId} runId={runId} onState={setPlayback} />}
        {presetFailure !== null && <ErrorNotice error={presetFailure} headline="无法读取高速异构预设：" />}
        <Panel label="运行" description="选一个引擎并运行这个场景；作业走完平台的六个阶段后，运行在场景里回放。">
          <RadioChoice
            legend="仿真引擎"
            name="engine-backend"
            value={engine}
            onChange={(value) => {
              setEngine(value)
              setEngineRefusal(null)
            }}
            options={ENGINE_OPTIONS}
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
        <Panel label="运行检查" description="这次运行由哪个引擎作出、它的作业走到了哪一步，以及它产生的运行。">
          <RunInspection job={job} runId={runId} failure={jobFailure} manifest={manifest} />
        </Panel>
        {playback !== null && playback.status === "ready" && playback.error !== null && (
          <ErrorNotice error={playback.error} headline="无法读取这一段运行：" onRetry={() => playback.retryPage()} />
        )}
      </>
    ),
    stations: (
      <>
        <Panel label={t("Base Station")} description="沿走廊每 600 m 一座，为终端承载小区。">
          {castList("基站", stations)}
        </Panel>
        {support.length > 0 && (
          <Panel label="支持节点" description="中继、被动监测节点与干扰机：它们支持终端，自己不是基站。">
            {castList("支持节点", support)}
          </Panel>
        )}
      </>
    ),
    terminals: (
      <Panel label={t("Terminal Node")} description="搜索编号、类型或服务基站；选择一行选中终端。">
        <TerminalList nodes={terminals} samples={samples} selectedNodeId={selectedNodeId} onSelect={setSelectedNodeId} onLocate={locate} className="twin-terminal-list" />
      </Panel>
    ),
    experiments: (
      <>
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
        <div className="twin-workspace-ways">
          <Button variant="outline" size="sm" aria-pressed={compareOpen} onClick={() => setCompareOpen(true)}>
            双引擎对比
          </Button>
          <Button variant="outline" size="sm" onClick={() => void navigate(WORKSPACE_PART_PATH.demos)}>
            演示实验库
          </Button>
        </div>
      </>
    ),
    data: (
      <>
        <LiveBinding live={live} streams={streams} streamId={streamId} onChooseStream={setStreamId} />
        <div className="twin-workspace-ways">
          <Button variant="outline" size="sm" onClick={() => void navigate(WORKSPACE_PART_PATH.datacenter)}>
            运行数据中心
          </Button>
          <Button variant="outline" size="sm" onClick={() => void navigate(WORKSPACE_PART_PATH.realtime)}>
            实时数据接入
          </Button>
        </div>
      </>
    ),
  }

  const places = useVenueChoices(client, HIGH_SPEED_PRESET_ID)
  const failed = playback !== null && playback.status === "failed"
  // What the scene's foot reads: the terminal chosen, or the one the address names.
  const followed = [selectedNodeId, view.followNodeId].flatMap((nodeId) => terminals.filter((terminal) => terminal.node_id === nodeId))[0] ?? null

  return (
    <TwinWorkspaceFrame
      status={{
        part: WORKSPACE_PART_TITLE["high-speed"],
        venue: {
          choices: places.choices.map((choice) => ({ id: choice.venueId, label: choice.name })),
          chosen: HIGH_SPEED_PRESET_ID,
          onChoose: (next) => void navigate(next === HIGH_SPEED_PRESET_ID ? WORKSPACE_PART_PATH["high-speed"] : withQuery(WORKSPACE_PART_PATH.overview, { venue: next })),
        },
        scene: preset?.bundle.name ?? null,
        run: runId,
        simTimeS: runId === null || meta === null ? null : (playback?.simTimeS ?? null),
        durationS: meta === null ? null : (playback?.durationS ?? null),
        playing: playback?.playing ?? null,
        computing,
        engine: engineBackend === null ? null : (ENGINE_LABEL[engineBackend] ?? engineBackend),
        host,
        simplification,
      }}
      stage={
        preset === null ? (
          // Until the preset is read there is no corridor to draw; the dock says what became of it.
          <div className="absolute inset-0 flex items-center justify-center p-6">
            <p className="rounded-panel border border-border bg-card px-4 py-3 text-sm text-muted-foreground shadow-card">
              {presetFailure === null ? "正在读取高速异构预设…" : "高速异构预设没有读到，画面上没有场景。"}
            </p>
          </div>
        ) : (
          <WorkspaceStage
            scene={scene}
            selectedNodeId={selectedNodeId}
            onSelect={setSelectedNodeId}
            camera={camera}
            mode={mode}
            basemapUri={venue?.coordinate_system.basemap_uri ?? null}
            planView={planView}
            onViewChange={setPlanView}
            askedView={view.preset}
            pipDefaultOpen={view.pip}
            followNodeId={view.followNodeId}
            // The dots of traffic stand still while the playback does.
            trafficFlowing={playback?.playing ?? true}
            overlay={
              failed && playback !== null ? (
                <div className="absolute inset-0 z-10 flex items-center justify-center bg-background/70 p-6">
                  <p className="rounded-panel border border-border bg-card px-4 py-3 text-sm text-foreground shadow-card">这次运行没有可回放的内容。</p>
                </div>
              ) : playback === null ? undefined : (
                <PlaybackOverlay controls={playback} />
              )
            }
          />
        )
      }
      viewControls={<ViewControls mode={mode} onModeChange={setMode} camera={camera} />}
      live={
        followed === null ? undefined : (
          <TerminalLiveStrip node={followed} sample={playback?.status === "ready" ? (samples.get(followed.node_id) ?? null) : null} />
        )
      }
      playback={playback === null ? undefined : <PlaybackBar controls={playback} compact />}
      numbers={numbers}
      tab={tab}
      onTabChange={setTab}
      panel={view.panel}
      onPanelChange={onPanelChange}
      counts={{ stations: stations.length, terminals: terminals.length }}
      panels={panels}
      timeline={{
        title: "运行的时间轴",
        children:
          playback === null ? (
            <p className="text-sm text-muted-foreground">运行这个场景后，这次运行的时间轴在这里展开，播放头随之移动。</p>
          ) : (
            <RunTimeline controls={playback} events={events} frameCount={meta === null ? null : meta.frame_count} />
          ),
      }}
      drawer={
        compareOpen ? (
          <WorkspaceDrawer title="双引擎对比" description="把高速异构场景的两次运行并排放置：一次由 Python 引擎作出，一次由容器化 ns-3 + 5G-LENA 引擎作出，逐项给出差值。" onClose={() => setCompareOpen(false)}>
            {scenarioId !== "" && <RunComparison key={scenarioId} scenarioId={scenarioId} unheaded />}
          </WorkspaceDrawer>
        ) : undefined
      }
    />
  )
}

