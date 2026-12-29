/**
 * The opening view of the Twin Workspace (ADR-0014, "one place, one screen"), laid out as the
 * reference page 课题四 lays its own: the place fills the scene at the left, with the small view
 * following its walker; what the walker measures is read at the foot of the scene, with the playback
 * under it; and the monitor of the scene is docked at the right.
 *
 * The workspace opens on the walking campus, the place of the reference page; the Binjiang park is
 * offered beside it, and the venues of the signed-in user's after them (the record's Q1 and Q3). A
 * place is chosen in the bar above the scene. What the dock offers is read from what is on screen
 * and never from which place it is (the record's Q5): the stations and the two rates they carried,
 * the curves of the run, how the blocks were divided where the scene's stations schedule them, a
 * row for each terminal, and the scheduling policy where the scene's stations advertise one. The
 * other pages of the dock hold what else the place offers, as the gateway stands: its scenes, with
 * the way to open one in a session and compute it exactly; the runs the user has made; the engines
 * this host can run; the architecture of the twin; and what the place's data is and where it came
 * from. Each page the workspace gathered — the algorithm engines, the job pipeline, the run data
 * centre, the live data and the demonstrations — opens from here as a sheet over the scene, at the
 * address it always had; the high-speed corridor is a mode of the workspace of its own
 * (`CorridorMode`).
 *
 * A place is opened with no run of it on screen. Until the engine has made one, the scene is the
 * preview of its script — geometry alone, moving along the routes of the place, and labelled as
 * such in the words every preview is shown under — and the workspace asks the engine for one run of
 * the scene by itself (the record's Q2, `./useDefaultRun`). Once the run is made the workspace goes
 * over to playing it, and every number on the page is the run's own; where the gateway would not
 * make the run, the scene stays the preview of its script and the page says what became of the ask.
 */

import { useEffect, useMemo, useState } from "react"
import type { ReactElement, ReactNode } from "react"
import { useNavigate } from "react-router-dom"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice } from "../../results/RequestStates"
import { Button, DataTable, EmptyState, LabeledField, Panel, RadioChoice, SelectBox, Spinner, StatCard, StatGrid, StatusTag, TextLink } from "../../ui/kit"
import { fetchTwinVenue, fetchTwinVenues } from "../api/twinClient"
import type { PlaybackMetaJson, PlaybackNodeInfoJson, TwinSceneBundleJson, TwinVenueJson, TwinVenueSummaryJson } from "../api/types"
import { HIGH_SPEED_PRESET_ID } from "../architecture/shippedVenues"
import { EngineBackendCards } from "../architecture/EngineBackendCards"
import { FiveLayerImplementation } from "../architecture/FiveLayerImplementation"
import { FivePartArchitecture } from "../architecture/FivePartArchitecture"
import { VenueCard, venueChoices } from "../architecture/VenueChoice"
import { MonitorDock } from "../panels/MonitorDock"
import { TerminalList } from "../panels/TerminalList"
import { TerminalLiveStrip } from "../panels/TerminalLiveStrip"
import { ConfidenceBadge, confidenceBoundary, confidenceLevelOf } from "../shared/ConfidenceBadge"
import { pickDefaultFollowNodeId, SCRIPT_PREVIEW_LABEL } from "../shared/scriptPreviewMotion"
import { buildTwinScene, linksOf } from "../shared/twinScene"
import { walkIsSynthetic, walkKindWord } from "../workbench/useCoverageField"
import { useCameraControls } from "../viewport3d/cameraControls"
import { useTerminology } from "../terminology/TerminologyProvider"
import { fetchRunHistory, fetchScene, fetchScenes, newestSceneOf } from "../workbench/workbenchApi"
import type { TwinSceneBundleSummaryJson } from "../workbench/workbenchApi"
import { initialDraft } from "../workbench/liveEditModel"
import type { RunSummaryJson } from "../datacenter/datacenterApi"
import { AlgorithmsPage } from "../algorithms/AlgorithmsPage"
import { PipelinePage } from "../pipeline/PipelinePage"
import { DatacenterPage } from "../datacenter/DatacenterPage"
import { RealtimePage } from "../realtime/RealtimeIngestPanel"
import { DemoLibrary } from "../highspeed/DemoLibrary"
import { canDraw3D } from "../workbench/WorkbenchStage"
import type { StageMode } from "../workbench/WorkbenchStage"
import type { PlanView } from "../viewport2d/projection"
import { PlaybackBar } from "../playback/PlaybackBar"
import { usePlaybackShortcuts } from "../playback/usePlaybackShortcuts"
import type { PlaybackController } from "../playback/usePlaybackController"
import { withQuery } from "../architecture/twinRoutes"
import { TWIN_PLAYBACK_PATH, TWIN_WORKBENCH_PATH } from "../architecture/twinRoutes"
import { WORKSPACE_PART_PATH, WORKSPACE_PART_TITLE } from "./workspaceRoutes"
import type { WorkspacePart } from "./workspaceRoutes"
import type { WorkspacePanel, WorkspaceView } from "./workspaceAddress"
import { PlaybackSource } from "./PlaybackSource"
import { ScriptStage } from "./ScriptStage"
import { previewPlanOf } from "./scriptPreview"
import { scenePolicyOf, sceneUnderScheduler } from "./scenePolicy"
import { scriptedSceneOf } from "./scriptedScene"
import { TwinWorkspaceFrame } from "./TwinWorkspaceFrame"
import type { WorkspaceTab } from "./TwinWorkspaceFrame"
import { DEFAULT_HOME_VENUE_ID, offeredPlaces } from "./useVenueChoices"
import { useDefaultRun } from "./useDefaultRun"
import type { DefaultRun } from "./useDefaultRun"
import { WorkspaceDrawer } from "./WorkspaceDrawer"
import { ViewControls } from "./WorkspaceStage"
import { useFollowRequest } from "./useFollowRequest"
import { useHostLoad } from "./useHostLoad"
import "../../pages/twin/subpages.css"

/** The two views of the architecture, as the overview offered them. */
type ArchitectureView = "parts" | "layers"

const ARCHITECTURE_VIEWS: readonly { readonly value: ArchitectureView; readonly label: string; readonly description: string }[] = [
  { value: "parts", label: "数字孪生五部分架构", description: "孪生由哪五个部分组成，各自负责什么，以及在哪里打开它。" },
  { value: "layers", label: "平台五层实现", description: "平台按哪五层建成，每层的代码在哪里，以及贯穿各层的两条线。" },
]

/** A page the workspace gathers as a sheet over the scene; the workbench, the playback and the corridor are modes of their own. */
export type SheetPart = Exclude<WorkspacePart, "overview" | "workbench" | "playback" | "high-speed">

/** What each sheet the opening view can open holds: its sentence on what it is for. */
export const SHEET_DESCRIPTIONS: Readonly<Record<SheetPart, string>> = {
  algorithms: "把平台登记的每一个算法放到一起比较：VI-RT、MC-FM、RA-CTC，以及之后注册的任何算法，各按自己的参数运行，并与归档曲线和 ns-3 + 5G-LENA 运行对照。",
  pipeline: "一次作业经过的六个真实阶段，各阶段的调用记录、耗时与脱敏载荷；管理员可调整并发、暂停或恢复队列，并提交单步诊断作业。",
  datacenter: "一次运行留下的全部数据：字段字典、逐窗逐时隙的协议回溯、重构验证、快照与数据来源、关联分析和实时读数。",
  realtime: "配置数据流、预览并推送离线事件、订阅实时数据，并把它们绑定到场景里的终端；管理员可管理让网关定时拉取的拉取器。",
  demos: "厂房的五组六十秒演示实验，可加入扰动、在任一引擎上运行，并自动轮播。",
}

/** A scene as the gateway stores it: the scene and the digest it is stored under. */
export interface StoredScene {
  readonly bundle: TwinSceneBundleJson
  readonly sha256: string
}

export interface VenueModeProps {
  /** The place to open, named in the address; the walking campus where it names none. */
  readonly venueId: string | null
  /** The page the workspace gathered whose sheet is open; none for the opening view itself. */
  readonly sheet: SheetPart | null
  /** The address asked for a playback and named no run: the opening view says how to name one. */
  readonly playbackAsked: boolean
  /** How the address asks the scene to be shown and the dock beside it to stand. */
  readonly view: WorkspaceView
  /** Whether the address lets the workspace play by itself; undefined where it says nothing. Where it says no, no run is asked for either. */
  readonly autoplay: boolean | undefined
  /** Asks for the dock another way: opened again where it was collapsed. */
  readonly onPanelChange: (panel: WorkspacePanel) => void
  /** The least time between two readings of how the job of a default run stands; short where a test has no time to wait. */
  readonly pollMs?: number
}

/** The engine that computed a run, in its own words; null where it is not known. */
function engineWord(backend: string | undefined): string | null {
  if (backend === undefined) {
    return null
  }
  return backend === "python_ref" ? "Python 引擎" : "ns-3 + 5G-LENA 引擎"
}

/** Whether a node of the cast is a station: on the ground of role GATEWAY or RELAY. */
const isStation = (node: PlaybackNodeInfoJson): boolean => node.role === "gateway" || node.role === "relay"

/** The opening view of the workspace: a place, what it offers, and the run the engine makes of it. */
export function VenueMode({ venueId, sheet, playbackAsked, view, autoplay, onPanelChange, pollMs }: VenueModeProps): ReactElement {
  const client = useGatewayClient()
  const navigate = useNavigate()
  const { t } = useTerminology()
  const host = useHostLoad(client)
  const [tab, setTab] = useState<WorkspaceTab>("monitor")
  const [architecture, setArchitecture] = useState<ArchitectureView>("parts")

  // The places: the two of the platform the bar offers, in the owner's order, and the user's own after them.
  // A gateway that cannot say what it stores leaves the platform's own places, and the dock says so.
  const [stored, setStored] = useState<readonly TwinVenueSummaryJson[]>([])
  const [storedFailure, setStoredFailure] = useState<unknown>(null)
  useEffect(() => {
    let current = true
    fetchTwinVenues(client).then(
      (answer) => {
        if (current) {
          setStored(answer.venues)
          setStoredFailure(null)
        }
      },
      (error: unknown) => {
        if (current) {
          setStored([])
          setStoredFailure(error)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client])
  // The place the address names, else the walking campus; a place the address names stays among the choices by name.
  const chosenId = venueId ?? DEFAULT_HOME_VENUE_ID
  const offered = offeredPlaces(venueChoices(stored), chosenId)
  const chosen = offered.find((choice) => choice.venueId === chosenId) ?? null

  // The place's document, its scenes and the scene of its first one.
  const [venue, setVenue] = useState<TwinVenueJson | null>(null)
  const [venueFailure, setVenueFailure] = useState<unknown>(null)
  const [scenes, setScenes] = useState<readonly TwinSceneBundleSummaryJson[] | null>(null)
  const [scenesFailure, setScenesFailure] = useState<unknown>(null)
  const [sceneRead, setSceneRead] = useState<StoredScene | null>(null)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let current = true
    setVenue(null)
    setSceneRead(null)
    setScenes(null)
    setVenueFailure(null)
    setScenesFailure(null)
    if (chosen?.storedVersion === null || chosen === null) {
      return
    }
    void (async () => {
      const document = await fetchTwinVenue(client, chosen.venueId, chosen.storedVersion ?? "")
      if (!current) {
        return
      }
      setVenue(document.venue)
      try {
        const listed = await fetchScenes(client, chosen.venueId)
        if (current) {
          setScenes(listed)
        }
        // The place is drawn from the scene that names its newest version, never from one a store
        // seeded before kept under an earlier name.
        const first = newestSceneOf(listed)
        if (first !== null) {
          const read = await fetchScene(client, first.bundle_id)
          if (current) {
            setSceneRead({ bundle: read.bundle, sha256: read.sha256 })
          }
        }
      } catch (error: unknown) {
        if (current) {
          setScenesFailure(error)
        }
      }
    })().catch((error: unknown) => {
      if (current) {
        setVenueFailure(error)
      }
    })
    return () => {
      current = false
    }
  }, [client, chosen?.venueId, chosen?.storedVersion, attempt])

  // The runs the user has made, with the way to play each.
  const [runs, setRuns] = useState<readonly RunSummaryJson[] | null>(null)
  const [runsFailure, setRunsFailure] = useState<unknown>(null)
  const [runsAttempt, setRunsAttempt] = useState(0)
  useEffect(() => {
    let current = true
    fetchRunHistory(client).then(
      (listed) => {
        if (current) {
          setRuns(listed)
          setRunsFailure(null)
        }
      },
      (error: unknown) => {
        if (current) {
          setRunsFailure(error)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, runsAttempt])

  // The scene: the place and, where a scene of it is read, the cast its script sets out.
  const bundle = sceneRead?.bundle ?? null
  const draft = useMemo(() => (bundle !== null && venue !== null ? initialDraft(bundle, venue) : null), [bundle, venue])
  const scripted = useMemo(() => (bundle !== null && venue !== null ? scriptedSceneOf(bundle, venue) : null), [bundle, venue])
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [mode, setMode] = useState<StageMode>(() => (canDraw3D() ? "3d" : "plan"))
  const [planView, setPlanView] = useState<PlanView | null>(null)
  // The camera follows the terminal the person chose, then the one the address names, then the scene's own walker.
  const camera = useCameraControls(selectedNodeId, view.followNodeId)
  const scriptedCast: readonly PlaybackNodeInfoJson[] = scripted?.cast ?? []
  // A run's shape for a scene that has not been run: its cast and its length, and nothing measured.
  const castOfScript = useMemo((): PlaybackMetaJson | null => {
    if (scripted === null) {
      return null
    }
    return {
      run_id: "",
      scenario_id: scripted.scenarioId,
      duration_s: scripted.durationS,
      window_ms: 0,
      frame_count: 0,
      engine_backend: "python_ref",
      confidence_level: "model_assumption",
      nodes: scripted.cast,
      events: [],
    }
  }, [scripted])
  // No run is on screen, so no station serves a terminal yet and no access line is drawn: the
  // lines, and which way their traffic runs, are the run's to say when one is opened. The
  // scenario's links are known from its document, and tell a station no terminal is linked to.
  const links = useMemo(() => linksOf(draft?.scenario.logical_links), [draft?.scenario.logical_links])
  const scriptedScene = useMemo(
    () => buildTwinScene({ venue, meta: castOfScript, frame: null, selectedNodeId, links }),
    [venue, castOfScript, selectedNodeId, links],
  )
  const previewPlan = useMemo(() => (bundle !== null && venue !== null ? previewPlanOf(bundle, venue) : null), [bundle, venue])

  // The scheduling policy the scene's stations advertise, and the order the scene is run under: its
  // own, until a person chooses another of the orders its MAC runs.
  const policy = useMemo(
    () => (bundle !== null && venue !== null ? scenePolicyOf(bundle, venue.site_boundary.locked_node_ids) : null),
    [bundle, venue],
  )
  const [policyChosen, setPolicyChosen] = useState<{ readonly bundleId: string; readonly scheduler: string } | null>(null)
  const scheduler = policy === null ? null : policyChosen !== null && policyChosen.bundleId === bundle?.bundle_id ? policyChosen.scheduler : policy.current

  // The run the page asks the engine for: of the scene as it stands, or of the scene under another of its orders.
  const sceneToRun = useMemo(() => {
    if (bundle === null || sceneRead === null) {
      return null
    }
    if (policy === null || scheduler === null) {
      return { bundle, key: sceneRead.sha256 }
    }
    return { bundle: sceneUnderScheduler(bundle, policy, scheduler), key: `${sceneRead.sha256}:${scheduler}` }
  }, [bundle, sceneRead, policy, scheduler])
  const defaultRun = useDefaultRun(client, sceneToRun, { autoplay: autoplay !== false, pollMs })
  const runId = defaultRun.state === "ready" ? defaultRun.runId : null

  // The playback of the run on screen. It is read by a part of the page mounted for that run alone,
  // and everything it shows is handed here; the scene and the dock stay mounted as runs change.
  const [read, setRead] = useState<{ readonly runId: string; readonly controls: PlaybackController } | null>(null)
  const playback = read !== null && read.runId === runId ? read.controls : null
  const runMeta = playback !== null && playback.status === "ready" ? playback.meta : null
  const frame = runMeta === null ? null : playback?.frame ?? null
  const cast = runMeta?.nodes ?? scriptedCast
  // The scene of the run's window on screen; null while the scene is the preview of its script.
  const windowScene = useMemo(() => (runMeta !== null ? buildTwinScene({ venue, meta: runMeta, frame, selectedNodeId }) : null), [venue, runMeta, frame, selectedNodeId])
  const preview = bundle !== null && windowScene === null

  usePlaybackShortcuts({
    // The space bar and the arrows are the playback's; where no run is on screen they are nothing.
    onTogglePlay: () => playback?.toggle(),
    onStep: (delta) => playback?.stepWindow(delta),
    onEscape: () => {
      setSelectedNodeId(null)
      camera.takePreset("overview")
    },
    onCameraKey: (preset) => camera.takePreset(preset),
  })

  const locate = (nodeId: string): void => {
    setSelectedNodeId(nodeId)
    camera.locate(nodeId)
  }
  /** Chooses a terminal and takes the view along after it, once it is the page's choice. */
  const askFollow = useFollowRequest(camera, selectedNodeId)
  const follow = (nodeId: string): void => {
    setSelectedNodeId(nodeId)
    askFollow(nodeId)
  }
  const openScene = (bundleId: string): void => void navigate(withQuery(TWIN_WORKBENCH_PATH, { bundle_id: bundleId }))
  const closeSheet = (): void => void navigate(WORKSPACE_PART_PATH.overview)
  const openSheet = (part: WorkspacePart): void => void navigate(WORKSPACE_PART_PATH[part])

  // A Base Station carries a cell of its own, on the ground one of role GATEWAY or RELAY (the
  // glossary): the park's five stations are relays. A station no terminal is linked to is a core
  // gateway, drawn and named apart from the stations and counted with neither.
  const coreIds = new Set(scriptedScene.nodes.filter((node) => node.kind === "core").map((node) => node.id))
  const stations = scriptedCast.filter((node) => isStation(node) && !coreIds.has(node.node_id))
  const cores = scriptedCast.filter((node) => coreIds.has(node.node_id))
  const support = scriptedCast.filter((node) => node.role !== "gateway" && node.role !== "relay" && node.role !== "terminal")
  const terminals = scriptedCast.filter((node) => node.role === "terminal")
  const sceneName = bundle?.name ?? null
  const placeName = venue?.name ?? chosen?.name ?? chosenId

  // What the scene's foot reads: the terminal chosen, then the one the address names, then the scene's own walker.
  const terminalsOnScreen = cast.filter((node) => node.role === "terminal")
  const isTerminal = (nodeId: string | null): nodeId is string => terminalsOnScreen.some((node) => node.node_id === nodeId)
  const followedId = isTerminal(selectedNodeId) ? selectedNodeId : isTerminal(view.followNodeId) ? view.followNodeId : pickDefaultFollowNodeId(scriptedScene.nodes)
  const followed = terminalsOnScreen.find((node) => node.node_id === followedId) ?? null
  const followedSample = frame?.terminals.find((sample) => sample.node_id === followedId) ?? null

  /** The place chosen in the bar: another place opens the opening view on it; the corridor opens its own part. */
  const choosePlace = (next: string): void =>
    void navigate(next === HIGH_SPEED_PRESET_ID ? WORKSPACE_PART_PATH["high-speed"] : withQuery(WORKSPACE_PART_PATH.overview, { venue: next }))

  // What the scene on screen simplifies, read from what is on it: nothing computed, a run being
  // computed, or the engine's numbers and how far they may be trusted.
  const level = runMeta === null ? null : confidenceLevelOf(runMeta.confidence_level)
  const simplification =
    venueFailure !== null ? (
      <>
        <StatusTag tone="error">没有读到</StatusTag>
        <span>{placeName}没有读到：画面上没有场景，也没有任何数字。</span>
      </>
    ) : venue === null ? (
      <>
        <StatusTag tone="processing">正在读取</StatusTag>
        <span>正在读取{placeName}的几何与场景…</span>
      </>
    ) : runMeta !== null && level !== null ? (
      <ConfidenceBadge level={level} source="engine" engineBackend={runMeta.engine_backend} explain />
    ) : runMeta !== null ? (
      <span>这次运行的置信级别未知（网关给出：{runMeta.confidence_level}）。</span>
    ) : (
      <>
        <StatusTag tone={defaultRun.state === "asking" ? "processing" : "neutral"}>{SCRIPT_PREVIEW_LABEL}</StatusTag>
        <span>
          {placeName}按场所的几何绘制
          {sceneName === null
            ? scenes === null && scenesFailure === null
              ? "，它的场景还在读取"
              : ""
            : `，场景「${sceneName}」的脚本把 ${String(stations.length)} 座基站和 ${String(terminals.length)} 个终端放在脚本给的位置`}
          ；画面上没有引擎计算的结果。打开并计算后，数字由引擎给出。
        </span>
      </>
    )

  /** What the monitor says is becoming of the run the engine is being asked for, while no run is on screen. */
  const waiting =
    defaultRun.state === "asking" ? (
      <p className="twin-monitor-preview">
        <span data-mark aria-hidden="true" />
        正在由引擎计算这个场景的默认运行，算好后自动播放。
      </p>
    ) : defaultRun.state === "refused" ? (
      <p className="twin-monitor-preview" data-refused>
        <span data-mark aria-hidden="true" />
        {defaultRun.message}
      </p>
    ) : defaultRun.state === "idle" && defaultRun.reason === "not-asked" ? (
      <p className="twin-monitor-preview">地址要求不自动播放，这个场景保持脚本预览。</p>
    ) : playback !== null && playback.status === "failed" ? (
      <p className="twin-monitor-preview" data-refused>
        <span data-mark aria-hidden="true" />
        引擎为这个场景算出的运行没有可回放的内容；画面保持脚本预览。
      </p>
    ) : undefined

  const numbers = (
    <StatGrid className="grid-cols-4 md:grid-cols-4">
      <StatCard inline label={t("Base Station")} value={String(stations.length)} />
      <StatCard inline label={t("Terminal Node")} value={String(terminals.length)} />
      <StatCard inline label="遮挡物" value={String(venue?.obstacles.length ?? 0)} />
      <StatCard inline label="路线" value={String(venue?.routes.length ?? 0)} />
    </StatGrid>
  )

  const scenePicker = scenes === null ? (
    <p className="text-sm text-muted-foreground">{scenesFailure === null ? "正在读取这个场所的场景…" : "这个场所的场景没有读到。"}</p>
  ) : scenes.length === 0 ? (
    <p className="text-sm text-muted-foreground">这个场所还没有场景。</p>
  ) : (
    <LabeledField label="场景" hint="打开一个场景，工作区为它新建一个会话并由引擎精确计算；之后就能在场景上改动。">
      <SelectBox
        value={bundle?.bundle_id ?? ""}
        onChange={(event) => {
          const chosenScene = scenes.find((summary) => summary.bundle_id === event.target.value)
          if (chosenScene !== undefined) {
            openScene(chosenScene.bundle_id)
          }
        }}
      >
        {scenes.map((summary) => (
          <option key={summary.bundle_id} value={summary.bundle_id}>
            {summary.name}
          </option>
        ))}
      </SelectBox>
    </LabeledField>
  )

  const ways = (parts: readonly WorkspacePart[]): ReactElement => (
    <div className="twin-workspace-ways">
      {parts.map((part) => (
        <Button key={part} variant="outline" size="sm" onClick={() => openSheet(part)}>
          {WORKSPACE_PART_TITLE[part]}
        </Button>
      ))}
    </div>
  )

  /** The nodes of the scene's script of one kind, each with its place and the way to find it in the scene. */
  const scriptedCastList = (name: string, nodes: readonly PlaybackNodeInfoJson[]): ReactElement =>
    nodes.length === 0 ? (
      <p className="text-sm text-muted-foreground">这个场所的场景没有读到{name}。</p>
    ) : (
      <ul aria-label={name} className="flex min-w-0 flex-col divide-y divide-border">
        {nodes.map((node) => (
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

  const precomputed = venue?.precomputed_fields ?? []
  const walks = precomputed.filter((item) => item.kind === "measured_walk")
  const recorded = walks.filter((item) => !walkIsSynthetic(item)).length
  const made = walks.filter(walkIsSynthetic).length
  const originItems = [
    { label: "场所", content: venue?.name ?? "—" },
    { label: "版本", content: chosen?.storedVersion ?? "—" },
    { label: "预计算场", content: String(precomputed.filter((item) => item.kind === "ray_field").length) },
    // A walk made by a program is said to be one: it stands in for a measurement, and is none.
    { label: "步行", content: walks.length === 0 ? "0（这个场所没有实测数据，因此未校准）" : `${String(recorded)} 次实测步行 · ${String(made)} 次合成参考数据` },
    {
      label: "数字的来源",
      content: "脚本预览时画面上没有引擎计算的结果；引擎为这个场景算出一次运行后，数字由引擎给出，其置信级别写在场景说明里。",
    },
  ]

  // What the place offers beyond the scene changes as the gateway answers and as a person chooses,
  // and never as the windows of a playback go by: it is drawn when one of those changes, and not for each window.
  const placePages = useMemo(
    () => ({
      architecture: (
        <Panel label="架构">
          <RadioChoice legend="架构视图" name="workspace-architecture-view" value={architecture} options={ARCHITECTURE_VIEWS} onChange={setArchitecture} />
          {architecture === "parts" ? <FivePartArchitecture /> : <FiveLayerImplementation />}
        </Panel>
      ),
    }),
    [architecture],
  )

  const panels: Readonly<Partial<Record<WorkspaceTab, ReactNode>>> = {
    // The monitor of the scene: what the scene and the run on screen have to show, and nothing else.
    monitor: (
      <MonitorDock
        playback={playback}
        cast={cast}
        preview={preview}
        waiting={waiting}
        selectedNodeId={selectedNodeId}
        onSelect={setSelectedNodeId}
        onLocate={locate}
        onFollow={follow}
        // The order the scene is being run under is the one shown as chosen, whoever chose it.
        policy={policy !== null && scheduler !== null ? { ...policy, current: scheduler } : policy}
        onPolicy={bundle === null ? null : (next) => setPolicyChosen({ bundleId: bundle.bundle_id, scheduler: next })}
        computing={defaultRun.state === "asking"}
      />
    ),
    overview: (
      <>
        {playbackAsked && (
          <Panel label="打开一次运行">
            <EmptyState
              title="地址中没有给出要回放的运行。"
              hint="从运行详情页打开回放，或在地址中以 run_id 给出要回放的运行，例如 /twin/playback?run_id=run-1。"
            />
          </Panel>
        )}
        {venueFailure !== null && (
          <ErrorNotice error={venueFailure} headline="无法读取这个场所：" onRetry={() => setAttempt((tries) => tries + 1)} />
        )}
        <Panel label={t("Twin Venue")} description="场所在上面的栏里选择；这里说明所选的场所装有什么，并从这里进入。">
          {storedFailure !== null && (
            <p role="status" className="text-sm text-muted-foreground">
              平台保存的场所没有读到；这里只列出平台自带的场所。
            </p>
          )}
          {chosen === null ? <p className="text-sm text-muted-foreground">正在读取场所…</p> : <VenueCard place={chosen} />}
        </Panel>
        <Panel label="场所的场景" description="打开一个场景，工作区为它新建会话并由引擎精确计算；之后就能在场景上改动。">
          {scenePicker}
        </Panel>
        <EngineBackendCards />
        {placePages.architecture}
        <Panel label="运行记录" description="您提交的运行，最新的在前；回放把一次运行按窗口放到场景里。">
          {runsFailure !== null ? (
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span className="text-destructive">运行记录没有读到。</span>
              <Button variant="outline" size="sm" onClick={() => setRunsAttempt((tries) => tries + 1)}>
                重试
              </Button>
            </div>
          ) : runs === null ? (
            <p className="text-sm text-muted-foreground">正在读取运行记录…</p>
          ) : runs.length === 0 ? (
            <p className="text-sm text-muted-foreground">还没有运行记录。打开并计算一个场景，或从「场景」页提交一次仿真。</p>
          ) : (
            <DataTable caption="运行记录" bare columns={["运行", "状态", ""]}>
              {runs.slice(0, 12).map((run) => (
                <tr key={run.run_id} data-run-id={run.run_id}>
                  <td className="cell-code">{run.run_id}</td>
                  <td>
                    <StatusTag tone={run.runner_state === "succeeded" ? "success" : "neutral"}>{run.runner_state}</StatusTag>
                  </td>
                  <td>
                    <TextLink to={withQuery(TWIN_PLAYBACK_PATH, { run_id: run.run_id })}>回放</TextLink>
                  </td>
                </tr>
              ))}
            </DataTable>
          )}
        </Panel>
      </>
    ),
    stations: (
      <>
        <Panel label={t("Base Station")} description="场景脚本里的基站。引擎算出一次运行后，这里读出它们每一窗口的状态与负载。">
          {scriptedCastList("基站", stations)}
        </Panel>
        {cores.length > 0 && (
          <Panel label="核心网关" description="场景里没有终端接入的站：各基站把收到的业务交给它，它自己不承载小区。">
            {scriptedCastList("核心网关", cores)}
          </Panel>
        )}
        {support.length > 0 && (
          // A relay that carries a cell is listed with the stations above, as the glossary counts it a Base Station.
          <Panel label="支持节点" description="被动监测节点与干扰机：它们支持终端，自己不是基站。">
            {scriptedCastList("支持节点", support)}
          </Panel>
        )}
        {ways(["high-speed"])}
      </>
    ),
    terminals: (
      <Panel label={t("Terminal Node")} description="场景脚本里的终端。引擎算出一次运行后，这里读出仿真引擎给出的每一窗口的接收质量与业务统计。">
        <TerminalList
          nodes={terminals}
          samples={new Map((frame?.terminals ?? []).map((sample) => [sample.node_id, sample] as const))}
          selectedNodeId={selectedNodeId}
          onSelect={setSelectedNodeId}
          onLocate={locate}
          onFollow={follow}
          className="twin-terminal-list"
        />
      </Panel>
    ),
    experiments: (
      <>
        <Panel label="实验库" description="这个场所保存的场景，各带规范输入指纹；演示实验与算法引擎的对比从这里打开。">
          {scenes === null || scenes.length === 0 ? (
            scenePicker
          ) : (
            <DataTable caption="实验库" bare columns={["场景", ""]}>
              {scenes.map((summary) => (
                <tr key={summary.bundle_id} data-library-scene={summary.bundle_id}>
                  <td className="text-foreground">{summary.name}</td>
                  <td>
                    <Button variant="ghost" size="sm" onClick={() => openScene(summary.bundle_id)}>
                      打开并计算
                    </Button>
                  </td>
                </tr>
              ))}
            </DataTable>
          )}
        </Panel>
        <Panel label="实验时间轴">
          <p className="text-xs leading-5 text-muted-foreground">
            {draft === null
              ? "打开一个场景并计算后，它的脚本在这里按轨道展开，播放头随之移动。"
              : `这个场景的脚本有 ${draft.timeline.length} 个定时动作。在工作台里打开并计算后，时间轴按轨道展开，点击一个动作可把播放头移到它的时刻。`}
          </p>
        </Panel>
        {ways(["demos", "algorithms", "pipeline", "high-speed"])}
      </>
    ),
    data: (
      <>
        <Panel label="数据来源" description="这个场所随附的数据，和画面上数字的来源。">
          <dl className="description-list grid grid-cols-[max-content_minmax(0,1fr)] gap-x-4 gap-y-2 text-field">
            {originItems.map((item) => (
              <div key={item.label} className="contents">
                <dt>{item.label}</dt>
                <dd className="text-foreground">{item.content}</dd>
              </div>
            ))}
          </dl>
          <p className="text-xs leading-5 text-muted-foreground">{confidenceBoundary("model_assumption")}</p>
          {precomputed.length > 0 && (
            <DataTable caption="场所随附的数据" bare columns={["名称", "类别", "说明"]}>
              {precomputed.slice(0, 12).map((item) => (
                <tr key={item.field_id}>
                  <td className="text-foreground">{item.name === "" ? item.field_id : item.name}</td>
                  <td className="text-xs">{walkKindWord(item)}</td>
                  <td className="text-xs text-muted-foreground">{item.source_note}</td>
                </tr>
              ))}
            </DataTable>
          )}
        </Panel>
        {ways(["datacenter", "realtime"])}
        <TextLink to="/measured-data">实测数据</TextLink>
      </>
    ),
  }

  const sheetContent = sheet === null ? undefined : sheetOf(sheet)

  return (
    <>
      {runId !== null && (
        <PlaybackSource
          key={runId}
          runId={runId}
          onState={(controls) => setRead((shown) => (shown !== null && shown.runId === runId && shown.controls === controls ? shown : { runId, controls }))}
        />
      )}
      <TwinWorkspaceFrame
        status={{
          part: sheet === null ? undefined : WORKSPACE_PART_TITLE[sheet],
          venue: { choices: offered.map((choice) => ({ id: choice.venueId, label: choice.name })), chosen: chosenId, onChoose: choosePlace },
          scene: sceneName,
          run: runId,
          simTimeS: playback === null ? null : playback.simTimeS,
          durationS: playback === null ? null : playback.durationS,
          playing: playback === null ? null : playback.playing,
          // The engine computing the scene's default run is said before the preview's state.
          computing: defaultRun.state === "asking",
          preview,
          engine: engineWord(runMeta?.engine_backend),
          host,
          simplification,
        }}
        stage={venue === null ? undefined : (
          <ScriptStage
            scripted={scriptedScene}
            plan={previewPlan}
            durationS={scripted?.durationS ?? 0}
            window={windowScene}
            selectedNodeId={selectedNodeId}
            onSelect={setSelectedNodeId}
            camera={camera}
            mode={mode}
            basemapUri={venue.coordinate_system.basemap_uri}
            planView={planView}
            onViewChange={setPlanView}
            askedView={view.preset}
            pipDefaultOpen={view.pip}
            followNodeId={view.followNodeId}
            // The dots of traffic stand still while the playback does, and do not run on a preview.
            trafficFlowing={playback?.playing ?? true}
          />
        )}
        viewControls={<ViewControls mode={mode} onModeChange={setMode} camera={camera} />}
        live={<TerminalLiveStrip node={followed} sample={followedSample} />}
        playback={
          playback !== null ? (
            <PlaybackBar controls={playback} compact />
          ) : bundle !== null ? (
            <PreviewStrip run={defaultRun} bundleId={bundle.bundle_id} />
          ) : undefined
        }
        notice={
          preview ? (
            <div role="status" className="twin-glass-notice" data-tone={defaultRun.state === "refused" ? "refused" : undefined}>
              <span data-mark aria-hidden="true" />
              {SCRIPT_PREVIEW_LABEL}
            </div>
          ) : undefined
        }
        numbers={numbers}
        tab={tab}
        onTabChange={setTab}
        panel={view.panel}
        onPanelChange={onPanelChange}
        counts={{ overview: undefined, stations: stations.length, terminals: terminals.length, experiments: scenes?.length, data: undefined }}
        panels={panels}
        drawer={sheetContent}
      />
    </>
  )

  /** The sheet of a page the workspace gathered, open over the scene. */
  function sheetOf(part: SheetPart): ReactElement {
    const content: ReactNode = (() => {
      switch (part) {
        case "algorithms":
          return <AlgorithmsPage />
        case "pipeline":
          return <PipelinePage />
        case "datacenter":
          return <DatacenterPage />
        case "realtime":
          return <RealtimePage />
        case "demos":
          return <DemoLibrary unheaded />
      }
    })()
    return (
      <WorkspaceDrawer size="wide" title={WORKSPACE_PART_TITLE[part]} description={SHEET_DESCRIPTIONS[part]} onClose={closeSheet}>
        {content}
      </WorkspaceDrawer>
    )
  }
}

/** What stands where the playback will, while the scene is the preview of its script: what is on screen, and what is becoming of the run the engine is being asked for. */
function PreviewStrip({ run, bundleId }: { readonly run: DefaultRun; readonly bundleId: string | null }): ReactElement {
  return (
    <div role="status" aria-label="脚本预览" className="twin-preview-strip">
      <span className="twin-preview-script">{SCRIPT_PREVIEW_LABEL}：行人、车辆沿各自的路线行走。</span>
      {run.state === "asking" && (
        <span className="flex items-center gap-1.5">
          <Spinner className="size-3.5" />
          正在由引擎计算这个场景的默认运行…
        </span>
      )}
      {run.state === "refused" && <span>引擎没有为这个场景计算运行，原因写在右侧的监测面板里。</span>}
      {run.state === "idle" && run.reason === "not-asked" && <span>地址要求不自动播放。</span>}
      {bundleId !== null && (
        <TextLink className="twin-preview-way" to={withQuery(TWIN_WORKBENCH_PATH, { bundle_id: bundleId })}>
          打开并计算
        </TextLink>
      )}
    </div>
  )
}
