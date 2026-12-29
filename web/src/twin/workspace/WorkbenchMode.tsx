/**
 * The workbench as a mode of the Twin Workspace (features 19–20, 22–27, 36–39, 46–52, 57–59,
 * 62 and 72): a scene of the Digital Twin that a person changes while it runs, in the one screen
 * of the workspace (ADR-0014).
 *
 * The mode opens a scene of the library in a session of the gateway and computes it exactly. From
 * there every change is made twice over at once: written into the scene the mode holds, so that
 * what is shown changes the moment a control is used, and sent to the gateway as a live edit,
 * which answers an estimate at once and the engine's exact result after. When the exact result
 * arrives it takes the place of the estimate, and the run before it stays as the one it is read
 * against.
 *
 * Where everything stands is the workspace's: the place fills the window, with the view and the
 * layers floating over it and the playback docked under it; the numbers are always in reach above
 * the tabs of the panel docked at the right; the stations, the terminals, the experiment's
 * parameters and the data each have a page of that panel; the scene's script is docked under the
 * playback; and the
 * laboratory page's workflow — the scene library, the action director, the recommendation of
 * stations, the scheduling strategies and the origin of the data — opens from the scene as
 * drawers. How the edits are kept, sent, undone and made again is in `useWorkbenchEdits`; how the
 * gateway answers them is in `useLiveEditSession`.
 *
 * Every name a panel writes for a thing of the domain comes from the terminology in use, so that
 * a Terminal Node is never called anything but what the chosen vocabulary calls it.
 */

import { useEffect, useMemo, useRef, useState } from "react"
import type { ReactElement } from "react"
import { useSearchParams } from "react-router-dom"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice } from "../../results/RequestStates"
import { Button, LabeledField, Panel, SelectBox } from "../../ui/kit"
import type { LiveEditPatchJson, TwinSceneBundleJson, TwinVenueJson as VenueJson, VenueObstacleJson } from "../api/types"
import { fetchScene, fetchScenes, fetchVenueDocument, newestSceneOf, workbenchErrorMessage } from "../workbench/workbenchApi"
import type { TwinSceneBundleSummaryJson } from "../workbench/workbenchApi"
import type { LiveEditController } from "../workbench/useLiveEditSession"
import { useLiveEditSession } from "../workbench/useLiveEditSession"
import type { WorkbenchEdit } from "../workbench/liveEditModel"
import type { PlanDrop, PlanTool } from "../workbench/WorkbenchOverlay"
import { WorkbenchOverlay } from "../workbench/WorkbenchOverlay"
import { confidenceBoundary, confidenceLevelOf } from "../shared/ConfidenceBadge"
import type { ConfidenceSource } from "../shared/ConfidenceBadge"
import { useToasts } from "../shared/ToastStack"
import { buildTwinScene, linkTrafficOf, linksOf, trafficFlowsOf } from "../shared/twinScene"
import type { LinkTraffic } from "../shared/twinScene"
import { coverageOfDelta, coverageOfField } from "../viewport3d/coverageOverlay"
import type { CoverageOverlaySpec } from "../viewport3d/coverageOverlay"
import { coverageOriginWords } from "../shared/coverageSource"
import { useTerminology } from "../terminology/TerminologyProvider"
import type { PlaybackController } from "../playback/usePlaybackController"
import { PlaybackOverlay } from "../playback/PlaybackOverlay"
import type { PlanView } from "../viewport2d/projection"
import { useCameraControls } from "../viewport3d/cameraControls"
import { EditStatus } from "../workbench/EditStatus"
import { KpiCards } from "../workbench/KpiCards"
import { ExperimentParameters, StationSwitches } from "../workbench/LiveEditControls"
import type { A3Params, ObstacleField, RadioField } from "../workbench/LiveEditControls"
import { LiveSiteGuard } from "../workbench/LiveSiteGuard"
import { ObstacleEditor } from "../workbench/ObstacleEditor"
import { RouteEditor } from "../workbench/RouteEditor"
import { LiveEventTriggers } from "../workbench/LiveEventTriggers"
import { canDraw3D } from "../workbench/WorkbenchStage"
import type { StageMode } from "../workbench/WorkbenchStage"
import { tellOfEvent, useWorkbenchEdits } from "../workbench/useWorkbenchEdits"
import type { OpenedScene } from "../workbench/useWorkbenchEdits"
import { useBaselineKpis } from "../workbench/useBaselineKpis"
import { ExperimentTimeline } from "../workbench/ExperimentTimeline"
import { ActionDirector } from "../workbench/ActionDirector"
import type { ActionRequest } from "../workbench/ActionDirector"
import { StrategyComparePanel } from "../workbench/StrategyComparePanel"
import { StationRecommenderPanel } from "../workbench/StationRecommenderPanel"
import { SceneLibraryPanel } from "../workbench/SceneLibraryPanel"
import { calibratedFieldBoundary, calibrationBasisWord, CoveragePanel, CoverageLayerChoice } from "../workbench/CoveragePanel"
import { jammerIsEmittingAt, nearestJammerOf, PRB_SCHEDULERS, prbInterfacesOf, stationInService } from "../workbench/liveEditModel"
import type { PrbScheduler } from "../workbench/liveEditModel"
import { MonitorDock } from "../panels/MonitorDock"
import { TerminalLiveStrip } from "../panels/TerminalLiveStrip"
import { pickDefaultFollowNodeId } from "../shared/scriptPreviewMotion"
import type { ScenePolicy } from "./scenePolicy"
import type { WorkspacePanel, WorkspaceView } from "./workspaceAddress"
import { useCoverageField } from "../workbench/useCoverageField"
import { walkIdsOf } from "../workbench/useCoverageField"
import { CoverageOverlay } from "../workbench/CoverageOverlay"
import { MeasuredWalkCompare } from "../workbench/MeasuredWalkCompare"
import { LegendColorbar } from "../shared/LegendColorbar"
import type { GroundPointer } from "../viewport2d/Viewport2D"
import { kpisOfEstimate, kpisOfFrame } from "../workbench/workbenchMetrics"
import { TwinWorkspaceFrame } from "./TwinWorkspaceFrame"
import type { WorkspaceTab } from "./TwinWorkspaceFrame"
import { WorkspaceDrawer } from "./WorkspaceDrawer"
import { PlaybackSource } from "./PlaybackSource"
import { WorkspaceStage, ViewControls } from "./WorkspaceStage"
import { useHostLoad } from "./useHostLoad"
import { useFollowRequest } from "./useFollowRequest"
import { useVenueChoices } from "./useVenueChoices"
import { WORKSPACE_PART_PATH } from "./workspaceRoutes"
import { withQuery } from "../architecture/twinRoutes"
import { useNavigate } from "react-router-dom"
import { ConfidenceBadge } from "../shared/ConfidenceBadge"
import { StatusTag } from "../../ui/kit"
import type { ConfidenceLevel, EngineBackendKind } from "../api/types"
import type { CoverageController } from "../workbench/useCoverageField"
import { PlaybackBar } from "../playback/PlaybackBar"
import { rayFieldIdsOf, walkKindWord } from "../workbench/useCoverageField"
import { confidenceLevelLabel } from "../../results/runData"
import "../../pages/twin/workbench.css"
import "../../pages/twin/twin.css"

const RADIO_FIELD_WORD: Readonly<Record<RadioField, string>> = {
  tx_power_dbm: "发射功率",
  band_center_hz: "中心频率",
  bandwidth_hz: "带宽",
  pointing_az_deg: "波束指向",
}

/**
 * The field the workbench shows over the place, as the scene lays it over its ground: the field
 * itself — as computed, or with its Calibration applied while the calibration is on — or how it
 * differs from the one kept as the baseline; the layer the person chose on the plan, drawn by the
 * scene in the same colours. Both fields are the gateway's answers: the console applies no line.
 */
function sceneCoverageOf(coverage: Pick<CoverageController, "field" | "delta" | "layer">): CoverageOverlaySpec | null {
  if (coverage.layer === "delta") {
    return coverage.delta === null ? null : coverageOfDelta(coverage.delta)
  }
  return coverage.field === null ? null : coverageOfField(coverage.field)
}

/** An id no body of the venue has yet, under a name of its own. */
function freeObstacleId(draft: NonNullable<ReturnType<typeof useWorkbenchEdits>["draft"]>, stem: string): string {
  const taken = new Set(draft.venue.obstacles.map((obstacle) => obstacle.obstacle_id))
  let number = 1
  while (taken.has(`${stem}-${number}`)) {
    number += 1
  }
  return `${stem}-${number}`
}

/** Where the page's address names the scene to open. */
const SCENE_PARAMETER = "bundle_id"

/** A body to set down at a place: a block as wide as a tenth of the place's shorter side, from one to ten metres. */
function blockAt(draft: NonNullable<ReturnType<typeof useWorkbenchEdits>["draft"]>, id: string, name: string, position: [number, number, number], share: number, attenuationDb: number): VenueObstacleJson {
  const [minX, maxX, minY, maxY] = draft.venue.bounds_m
  const side = Math.min(10, Math.max(1, Math.min(maxX - minX, maxY - minY) * share))
  return {
    obstacle_id: id,
    name,
    shape: "box",
    position_m: position,
    size_m: [side, side, position[2] * 2],
    rotation_deg: [0, 0, 0],
    footprint_m: null,
    material: "concrete",
    attenuation_db: attenuationDb,
    editable: true,
    site_locked: false,
  }
}


export interface WorkbenchModeProps {
  /** The least time between two readings of how a recomputation stands; short where a test has no time to wait. */
  readonly pollMs?: number
  /** The scene the address names; the first scene of the library, or of the place the address names, when it names none. */
  readonly bundleId: string | null
  readonly venueId: string | null
  /** Whether the scene library opens over the scene as the mode opens, as the workbench's address opens it. */
  readonly libraryOpen?: boolean
  /** How the address asks the scene to be shown and the dock beside it to stand. */
  readonly view: WorkspaceView
  /** Asks for the dock another way: opened again where it was collapsed, or open where it named a page. */
  readonly onPanelChange: (panel: WorkspacePanel) => void
}

/** The workbench, in the one screen of the workspace. */
export function WorkbenchMode({ pollMs, bundleId, venueId, libraryOpen = false, view, onPanelChange }: WorkbenchModeProps): ReactElement {
  const client = useGatewayClient()
  const toasts = useToasts()
  const host = useHostLoad(client)
  const [tab, setTab] = useState<WorkspaceTab>("overview")
  /** The drawers open over the scene: at most one at a time, as the dock is one panel. */
  const [drawer, setDrawer] = useState<"library" | "director" | "recommend" | "strategy" | "origin" | null>(libraryOpen ? "library" : null)
  /** Whether the coverage field and the handles of the editors are drawn over the plan. */
  const [fieldShown, setFieldShown] = useState(true)
  const [handlesShown, setHandlesShown] = useState(true)
  const [legendShown, setLegendShown] = useState(true)
  // The page's address names the scene that is open: the scene chosen in the picker is written
  // there, so that a link to another scene and the picker agree on which scene is open.
  const [searchParams, setSearchParams] = useSearchParams()
  const [scenes, setScenes] = useState<readonly TwinSceneBundleSummaryJson[] | null>(null)
  const [scenesFailure, setScenesFailure] = useState<unknown>(null)
  const [sceneFailure, setSceneFailure] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)
  /** Raised to read the library again alone: a scene saved to it, or a person asking to try once more. The scene on screen stays. */
  const [libraryAttempt, setLibraryAttempt] = useState(0)
  const [scene, setScene] = useState<OpenedScene | null>(null)
  const [simTimeS, setSimTimeS] = useState(0)
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  /** The terminal locked as the monitored target; the chosen one while none is locked. */
  const [lockedNodeId, setLockedNodeId] = useState<string | null>(null)
  const [obstacleId, setObstacleId] = useState<string | null>(null)
  const [routeId, setRouteId] = useState<string | null>(null)
  /** The tool armed on the plan: the next click on the ground places something. */
  const [tool, setTool] = useState<PlanTool | null>(null)
  const [mode, setMode] = useState<StageMode>(() => (canDraw3D() ? "3d" : "plan"))
  const [planView, setPlanView] = useState<PlanView | null>(null)
  const [playback, setPlayback] = useState<PlaybackController | null>(null)
  /** Where the pointer rests on the plan's ground, in metres; null when it has left. */
  const [pointer, setPointer] = useState<readonly [number, number] | null>(null)
  const [walkId, setWalkId] = useState<string | null>(null)
  /** The scheduler each exact run was made with, by the run's id. */
  const [strategies, setStrategies] = useState<ReadonlyMap<string, PrbScheduler>>(() => new Map())
  /** The scheduler the next exact run will have been made with, once it is shown. */
  const strategyAwaited = useRef<PrbScheduler | null>(null)
  const strategySeen = useRef<string | null>(null)
  const reportedFailure = useRef<string | null>(null)
  /** Each edit of a session gets a number of its own, for the names the gateway gives its actions. */
  const nextEditNumber = useRef(1)
  const newEditNumber = (): number => {
    const number = nextEditNumber.current
    nextEditNumber.current += 1
    return number
  }
  /** A scene brought in as a file, whose session was opened by the page itself. */
  const adoptedScene = useRef<OpenedScene | null>(null)

  const live = useLiveEditSession(client, { onEvent: (event) => tellOfEvent(event, toasts), leastPollMs: pollMs })
  const liveRef = useRef(live)
  liveRef.current = live

  // The scene library, read once and again when a person asks to try once more.
  useEffect(() => {
    let current = true
    fetchScenes(client).then(
      (bundles) => {
        if (current) {
          setScenes(bundles)
          setScenesFailure(null)
        }
      },
      (error: unknown) => {
        if (current) {
          setScenesFailure(error)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, libraryAttempt])

  // The scene to open: the one the address names; else, of the place the address names, the one
  // that names the place's newest version — never the one a store seeded before kept under an
  // earlier name, which names the earlier version; else the first of the library.
  const wantedBundleId =
    bundleId ??
    newestSceneOf((scenes ?? []).filter((summary) => summary.venue_id === venueId))?.bundle_id ??
    scenes?.[0]?.bundle_id ??
    null
  // Two scenes of a place may share a name — the laboratory's, in a store seeded before its walks
  // were marked — and are told apart in the picker by the version of the place each names.
  const sceneLabel = (summary: TwinSceneBundleSummaryJson): string =>
    (scenes ?? []).some((other) => other !== summary && other.name === summary.name) ? `${summary.name}（场所版本 ${summary.venue_version}）` : summary.name

  const chooseScene = (nextBundleId: string): void => {
    const next = new URLSearchParams(searchParams)
    next.set(SCENE_PARAMETER, nextBundleId)
    setSearchParams(next, { replace: true })
  }

  // The scene to open, with the venue it was made in.
  useEffect(() => {
    if (wantedBundleId === null) {
      return
    }
    let current = true
    setSceneFailure(null)
    setScene(null)
    void (async () => {
      const read = await fetchScene(client, wantedBundleId)
      const venue = await fetchVenueDocument(client, read.bundle.venue.venue_id, read.bundle.venue.version)
      if (current) {
        setScene({ bundle: read.bundle, venue: venue.venue })
      }
    })().catch((error: unknown) => {
      if (current) {
        setSceneFailure(error)
      }
    })
    return () => {
      current = false
    }
  }, [client, wantedBundleId, attempt])

  // A scene opened is computed exactly before anything may be changed in it. A scene brought in
  // as a file has had its session opened already.
  useEffect(() => {
    if (scene === null) {
      return
    }
    if (adoptedScene.current === scene) {
      adoptedScene.current = null
      return
    }
    void liveRef.current.open(scene.bundle, "打开场景")
  }, [scene])

  // Another scene: nothing chosen or armed in the one before carries over to it.
  useEffect(() => {
    setSelectedNodeId(null)
    setLockedNodeId(null)
    setObstacleId(null)
    setRouteId(null)
    setWalkId(null)
    setTool(null)
    setStrategies(new Map())
    strategyAwaited.current = null
    strategySeen.current = null
  }, [scene])

  /** The virtual time a change made now takes effect at: where the playhead stands, within the run. */
  const editTime = (): number => Math.min(simTimeS, playback?.durationS ?? simTimeS)

  const edits = useWorkbenchEdits({ scene, live, editTime, toasts })
  const draft = edits.draft

  // An exact run that a scheduler brought is remembered by that scheduler, so that a run can be adopted later.
  const activeRunId = live.activeRunId
  useEffect(() => {
    const awaited = strategyAwaited.current
    if (activeRunId === null || activeRunId === strategySeen.current || awaited === null) {
      return
    }
    strategySeen.current = activeRunId
    strategyAwaited.current = null
    setStrategies((known) => new Map(known).set(activeRunId, awaited))
  }, [activeRunId])

  // A failure of the session itself is told of once for each time it happens.
  const failure = live.failure
  useEffect(() => {
    if (failure !== null && reportedFailure.current !== failure) {
      reportedFailure.current = failure
      toasts.push({ tone: "error", title: "精确计算没有完成", body: failure })
    }
    if (failure === null) {
      reportedFailure.current = null
    }
  }, [failure, toasts])

  /** One live edit made now, at the moment the playhead stands at. */
  const now = (label: string, ...patches: readonly LiveEditPatchJson[]): void => {
    void edits.commit(oneEdit(newEditNumber(), label, editTime(), patches))
  }

  // -- what the panels change -----------------------------------------------------------------

  const onSwitch = (nodeId: string, on: boolean): void => {
    now(`${on ? "开启" : "关闭"}基站 ${nodeId}`, { target_kind: "node", target_id: nodeId, field: "enabled", op: "set", value: on })
  }

  const onRadio = (nodeId: string, interfaceId: string, field: RadioField, value: number): void => {
    now(`${nodeId}/${interfaceId} 的${RADIO_FIELD_WORD[field]}改为 ${value}`, {
      target_kind: "radio_interface",
      target_id: `${nodeId}/${interfaceId}`,
      field,
      op: "set",
      value,
    })
  }

  const onFlowRate = (flowId: string, ratePps: number): void => {
    now(`业务流 ${flowId} 的速率改为 ${ratePps} 包/秒`, { target_kind: "traffic_flow", target_id: flowId, field: "rate_pps", op: "set", value: ratePps })
  }

  const onObstacle = (id: string, field: ObstacleField, value: number): void => {
    now(`遮挡物 ${id} 的${field === "height_m" ? "高度" : "损耗"}改为 ${value}`, { target_kind: "obstacle", target_id: id, field, op: "set", value })
  }

  const onA3 = (params: A3Params): void => {
    void edits.commit({ kind: "scenario", id: newEditNumber(), label: "A3 切换策略参数", change: { type: "a3_params", params } })
  }

  /** Arms a tool on the plan, or puts it away if it is the one already armed; the plan is where a tool is used. */
  const armTool = (next: PlanTool): void => {
    if (!live.ready) {
      return
    }
    setMode("plan")
    setTool((armed) => (armed === next ? null : next))
  }

  const onGroundClick = (point: readonly [number, number]): void => {
    if (draft === null) {
      return
    }
    if (tool === "add-obstacle") {
      const id = freeObstacleId(draft, "obstacle")
      const body = blockAt(draft, id, `遮挡物 ${id.slice("obstacle-".length)}`, [point[0], point[1], 1.25], 0.1, 12)
      setObstacleId(id)
      setTool(null)
      now(`添加遮挡物 ${id}`, { target_kind: "obstacle", target_id: id, field: "", op: "add", value: body })
      return
    }
    if (tool === "add-waypoint") {
      const route = draft.venue.routes.find((item) => item.route_id === (routeId ?? draft.venue.routes[0]?.route_id))
      setTool(null)
      if (route === undefined) {
        return
      }
      const height = route.waypoints_m[0]?.[2] ?? 0
      now(`路线 ${route.route_id} 添加航点`, {
        target_kind: "route",
        target_id: route.route_id,
        field: "waypoints_m",
        op: "set",
        value: [...route.waypoints_m, [point[0], point[1], height]],
      })
    }
  }

  const onDrop = (drop: PlanDrop): void => {
    if (drop.kind === "node") {
      now(`移动终端 ${drop.nodeId}`, { target_kind: "node", target_id: drop.nodeId, field: "position_m", op: "set", value: drop.position })
      return
    }
    if (drop.kind === "obstacle") {
      now(`移动遮挡物 ${drop.obstacleId}`, { target_kind: "obstacle", target_id: drop.obstacleId, field: "position_m", op: "set", value: drop.position })
      return
    }
    const route = draft?.venue.routes.find((item) => item.route_id === drop.routeId)
    if (route === undefined) {
      return
    }
    now(`移动路线 ${drop.routeId} 的航点`, {
      target_kind: "route",
      target_id: drop.routeId,
      field: "waypoints_m",
      op: "set",
      value: route.waypoints_m.map((corner, index) => (index === drop.index ? ([drop.position[0], drop.position[1], corner[2]] as const) : corner)),
    })
  }

  const onResizeObstacle = (id: string, size: readonly [number, number, number]): void => {
    now(`遮挡物 ${id} 的尺寸改为 ${size.join("×")} m`, { target_kind: "obstacle", target_id: id, field: "size_m", op: "set", value: size })
  }

  const onRouteSet = (id: string, field: "closed_loop" | "default_speed_mps", value: boolean | number): void => {
    now(`路线 ${id} 的${field === "closed_loop" ? "闭环" : "速度"}改为 ${String(value)}`, { target_kind: "route", target_id: id, field, op: "set", value })
  }

  const monitored = lockedNodeId ?? selectedNodeId
  const sample = playback?.frame?.terminals.find((terminal) => terminal.node_id === monitored) ?? null
  const cast = playback?.meta?.nodes ?? []

  /** A body set down halfway between the monitored terminal and the station serving it. */
  const onOccult = (): void => {
    if (draft === null || sample === null || sample.serving_node_id === null) {
      return
    }
    const station = cast.find((node) => node.node_id === sample.serving_node_id)
    if (station === undefined) {
      return
    }
    const separation = Math.hypot(station.position_m[0] - sample.position_m[0], station.position_m[1] - sample.position_m[1])
    const middle: [number, number, number] = [
      (station.position_m[0] + sample.position_m[0]) / 2,
      (station.position_m[1] + sample.position_m[1]) / 2,
      1.25,
    ]
    const id = freeObstacleId(draft, "occlusion")
    now(`注入遮挡 ${id}`, {
      target_kind: "obstacle",
      target_id: id,
      field: "",
      op: "add",
      value: { ...blockAt(draft, id, `遮挡（注入）${id.slice("occlusion-".length)}`, middle, 0.05, 20), size_m: [Math.min(10, Math.max(1, separation * 0.3)), 0.4, 2.5] },
    })
  }

  /** Every flow of the monitored terminal carries five times what it did. */
  const onBurst = (): void => {
    if (draft === null || monitored === null) {
      return
    }
    const patches = Object.values(draft.scenario.traffic_flows)
      .filter((flow) => flow.src_node_id === monitored || flow.dst_node_id === monitored)
      .flatMap((flow) => {
        const rate = flow.model.params["rate_pps"]
        return typeof rate === "number" && Number.isFinite(rate)
          ? [{ target_kind: "traffic_flow" as const, target_id: flow.flow_id, field: "rate_pps", op: "set" as const, value: Math.round(rate * 5) }]
          : []
      })
    if (patches.length > 0) {
      now(`终端 ${monitored} 的突发业务`, ...patches)
    }
  }

  /**
   * Switches a jammer at a moment. The gateway lets a live edit switch a jammer only while the
   * jammer emits, so inside its window the switch is a live edit, estimated at once and recomputed
   * from the checkpoint before the moment; outside it the switch is written into the scene's script,
   * which the gateway applies at any moment, and a session is opened on that scene.
   */
  const interfereWith = (jammerId: string, on: boolean, atS: number, label: string): void => {
    const jammer = draft?.scenario.jammers[jammerId]
    if (draft === null || jammer === undefined) {
      return
    }
    if (jammerIsEmittingAt(draft, jammerId, atS)) {
      void edits.commit(oneEdit(newEditNumber(), label, atS, [{ target_kind: "jammer", target_id: jammerId, field: "enabled", op: "set", value: on }]))
      return
    }
    void edits.commit({
      kind: "timeline",
      id: newEditNumber(),
      label,
      action: { action_id: `plan-${newEditNumber()}`, kind: "interference", at_s: atS, target_id: jammer.node_id, params: { jammer_id: jammerId, on } },
    })
  }

  /** The jammer nearest the monitored terminal is switched on at the moment the playhead stands at. */
  const onJam = (): void => {
    if (draft === null || monitored === null) {
      return
    }
    const jammerId = nearestJammerOf(draft, sample?.position_m ?? draft.scenario.nodes[monitored]?.position_m ?? [0, 0, 0])
    if (jammerId !== null) {
      interfereWith(jammerId, true, editTime(), `开启干扰机 ${jammerId}`)
    }
  }

  /** Adds a timed action to the scene's script: a switch as an edit at its moment, a move or a reading in the script itself. */
  const onSchedule = (request: ActionRequest): void => {
    const word = `${request.kind === "station_switch" ? "基站开关" : request.kind === "interference" ? "干扰" : request.kind === "move" ? "移动" : "采样"} ${request.targetId} @ ${request.atS.toFixed(1)} s`
    // A switch is made at the action's moment, which need not be the moment the playhead stands at.
    if (request.kind === "station_switch") {
      void edits.commit(oneEdit(newEditNumber(), word, request.atS, [{ target_kind: "node", target_id: request.targetId, field: "enabled", op: "set", value: request.on }]))
      return
    }
    if (request.kind === "interference") {
      interfereWith(request.targetId, request.on, request.atS, word)
      return
    }
    const params = request.kind === "move" ? (request.routeId === null ? {} : { route_id: request.routeId }) : { metric: request.metric }
    void edits.commit({
      kind: "timeline",
      id: newEditNumber(),
      label: `加入动作：${word}`,
      action: { action_id: `plan-${newEditNumber()}`, kind: request.kind, at_s: request.atS, target_id: request.targetId, params },
    })
  }

  /** Switches the scheduler every scheduled Radio Interface runs. */
  const onChooseScheduler = (scheduler: PrbScheduler): void => {
    if (draft === null) {
      return
    }
    const patches = prbInterfacesOf(draft)
      .filter((item) => !draft.lockedNodeIds.includes(item.nodeId))
      .map((item) => ({
      target_kind: "radio_interface" as const,
        target_id: `${item.nodeId}/${item.interfaceId}`,
        field: "prb_scheduler",
        op: "set" as const,
        value: scheduler,
      }))
    if (patches.length === 0) {
      return
    }
    strategyAwaited.current = scheduler
    now(`PRB 调度策略改为 ${scheduler}`, ...patches)
  }

  /** Gives the stations a scheduler where they had none: a change to the scenario, made by opening the scene anew. */
  const onEnablePrb = (scheduler: PrbScheduler): void => {
    strategyAwaited.current = scheduler
    void edits.commit({ kind: "scenario", id: newEditNumber(), label: "为基站启用 PRB 调度", change: { type: "enable_prb", scheduler } })
  }

  /** Switches the scene to a way of being staffed: the stations it keeps are on, the others off. */
  const onApplyStations = (stationIds: readonly string[]): void => {
    if (draft === null) {
      return
    }
    const patches = draft.stationIds.flatMap((nodeId) => {
      const wanted = stationIds.includes(nodeId) || draft.lockedNodeIds.includes(nodeId)
      return stationInService(draft, nodeId, editTime()) === wanted
        ? []
        : [{ target_kind: "node" as const, target_id: nodeId, field: "enabled", op: "set" as const, value: wanted }]
    })
    if (patches.length > 0) {
      now("应用基站组合", ...patches)
    }
  }

  /**
   * Opens a scene brought in as a file. The gateway is asked for the venue the scene names, and
   * stores the venue the file carries when it has none; the scene is shown only from what the
   * gateway took, and when any step is refused the scene on the page stays as it was.
   */
  const openBroughtScene = (bundle: TwinSceneBundleJson, venueDocument: VenueJson | null): void => {
    void live.openImported(bundle, venueDocument, "打开带入的场景").then((opened) => {
      if (opened.ok) {
        const next = { bundle, venue: opened.venue }
        adoptedScene.current = next
        setScene(next)
      } else {
        toasts.push({ tone: "error", title: "带入的场景没有打开", body: workbenchErrorMessage(opened.error) })
      }
    })
  }

  const restoreSite = (): void => {
    void live.restoreSite().then(
      (answer) =>
        toasts.push({
          tone: "success",
          title: answer.changed ? "现场已恢复" : "现场与出厂状态一致",
          body: answer.changed
            ? `属于现场的 ${answer.restored_node_ids.join("、")} 已按出厂默认恢复。`
            : "现场设备从未被改动，无需恢复。",
        }),
      (error: unknown) => toasts.push({ tone: "error", title: "恢复现场没有完成", body: workbenchErrorMessage(error) }),
    )
  }

  // -- what is shown ------------------------------------------------------------------------------

  // Which way each terminal's traffic runs is the scenario's to say; how much ran is the window's.
  const flows = draft?.scenario.traffic_flows
  const meta = playback?.meta ?? null
  // The terminals are read once for a run's shape, so that a render which changes nothing the scene
  // reads does not make the traffic's ways, and with them the scene, again.
  const terminalIds = useMemo(
    () => meta?.nodes.filter((node) => node.role === "terminal").map((node) => node.node_id),
    [meta],
  )
  const frame = playback?.frame ?? null
  const linkTraffic = useMemo<Record<string, LinkTraffic>>(
    () => linkTrafficOf(trafficFlowsOf(flows), terminalIds ?? [], frame),
    [flows, terminalIds, frame],
  )
  // The scenario's links tell the scene which station no terminal is linked to: the park's core gateway.
  const links = useMemo(() => linksOf(draft?.scenario.logical_links), [draft?.scenario.logical_links])
  const place = useMemo(
    () => buildTwinScene({ venue: draft?.venue ?? null, meta, frame, selectedNodeId, linkTraffic, links }),
    [draft?.venue, meta, frame, selectedNodeId, linkTraffic, links],
  )
  // A scene being switched to is the newest thing going on, so its estimate is read first; then
  // the estimate of an edit whose exact result is awaited; and once an edit's recomputation has
  // ended without a run, the engine's last exact window is what the cards hold again.
  const pending = live.pending
  const sceneEstimate = live.sceneEstimate
  const awaiting = pending !== null && pending.phase !== "failed" && pending.phase !== "cancelled"
  const estimate = sceneEstimate?.estimate ?? (awaiting ? (pending.estimate ?? null) : null)
  const kpis = estimate !== null ? kpisOfEstimate(estimate) : playback?.frame ? kpisOfFrame(playback.frame) : null
  const source: ConfidenceSource =
    sceneEstimate?.estimate != null ? "recomputing" : !awaiting ? "engine" : pending.phase === "running" ? "recomputing" : "estimate"
  const level = confidenceLevelOf(playback?.meta?.confidence_level ?? "") ?? "model_assumption"
  const baselineKpis = useBaselineKpis(client, live.baselineRunId, playback?.frameIndex ?? null)

  // The coverage field is an estimate asked of the gateway's own scene: it is computed again after
  // each edit the gateway takes and each exact run, and when an edit gives the venue a new version.
  const revision = live.editsTaken + Math.max(0, live.runs.length - 1)
  const coverage = useCoverageField(client, {
    draft,
    sessionId: live.session?.session_id ?? null,
    venueId: live.session?.venue.venue_id ?? null,
    venueVersion: live.session?.venue.version ?? null,
    revision,
    onNotice: (notice) => toasts.push(notice),
  })
  const chosenWalk = walkIdsOf(draft?.venue ?? null).find((id) => id === walkId) ?? walkIdsOf(draft?.venue ?? null)[0] ?? null
  const field = coverage.field
  const delta = coverage.delta
  const layer = coverage.layer
  const sceneCoverage = useMemo(() => sceneCoverageOf({ field, delta, layer }), [field, delta, layer])

  /** What a field reads where the pointer rests; null off its grid. */
  const readAt = (values: ReadonlyArray<readonly number[]> | undefined, pointerAt: readonly [number, number] | null): number | null => {
    const grid = coverage.field?.grid
    if (values === undefined || grid === undefined || pointerAt === null) {
      return null
    }
    const [minX, , minY] = grid.bounds_m
    const column = Math.round((pointerAt[0] - minX) / grid.step_m)
    const row = Math.round((pointerAt[1] - minY) / grid.step_m)
    const value = values[row]?.[column]
    return typeof value === "number" ? value : null
  }

  // -- where everything stands in the workspace ------------------------------------------------

  const navigate = useNavigate()
  const engineBackend = playback?.meta?.engine_backend ?? null
  const venueIdOfScene = draft?.venue.venue_id ?? live.session?.venue.venue_id ?? null
  const places = useVenueChoices(client, venueIdOfScene)
  // The camera follows the terminal the person chose, then the one the address names.
  const camera = useCameraControls(selectedNodeId, view.followNodeId)
  const askFollow = useFollowRequest(camera, selectedNodeId)
  const placeChoices = venueIdOfScene === null
    ? places.choices
    : places.choices.some((choice) => choice.venueId === venueIdOfScene)
      ? places.choices
      : [{ venueId: venueIdOfScene, name: draft?.venue.name ?? venueIdOfScene }, ...places.choices]
  const closeDrawer = (): void => setDrawer(null)
  const openDrawer = (next: NonNullable<typeof drawer>) => (): void => setDrawer(next)
  const way = (next: NonNullable<typeof drawer>, label: string): ReactElement => (
    <Button key={next} variant="outline" size="sm" aria-pressed={drawer === next} onClick={openDrawer(next)}>
      {label}
    </Button>
  )
  const ways = (...offered: readonly (readonly [NonNullable<typeof drawer>, string])[]): ReactElement => (
    <div className="twin-workspace-ways">{offered.map(([next, label]) => way(next, label))}</div>
  )

  const simplification =
    scene === null ? (
      <span>没有打开场景。</span>
    ) : (
      <>
        <EditStatus busy={live.busy} computing={live.computing} failure={live.failure} pending={live.pending} sceneEstimate={live.sceneEstimate} onRunNow={() => void live.runNow()} />
        {playback?.meta !== null && playback?.meta !== undefined && (
          <ConfidenceBadge level={level} source={source} engineBackend={engineBackend ?? undefined} explain />
        )}
      </>
    )

  // The monitor's policy is the one the workbench can change: the order the stations' interfaces scheduled
  // in resource blocks run, among the three orders that scheduling runs.
  const scheduled = draft === null ? [] : prbInterfacesOf(draft).filter((item) => !draft.lockedNodeIds.includes(item.nodeId))
  const monitorPolicy: ScenePolicy | null =
    scheduled.length === 0
      ? null
      : { mac: "mac.prb_ofdma.v1", current: PRB_SCHEDULERS.find((scheduler) => scheduler === scheduled[0]?.scheduler) ?? "pf", choices: PRB_SCHEDULERS, lockedNodeIds: draft?.lockedNodeIds ?? [] }
  const terminals = cast.filter((node) => node.role === "terminal")
  const followedId =
    [selectedNodeId, view.followNodeId].find((nodeId) => nodeId !== null && terminals.some((node) => node.node_id === nodeId)) ?? pickDefaultFollowNodeId(place.nodes)
  const followed = terminals.find((node) => node.node_id === followedId) ?? null
  const followedSample = playback?.status === "ready" ? (playback.frame?.terminals.find((sample) => sample.node_id === followedId) ?? null) : null

  const panels = {
    // The monitor of the scene: what the session's run has to show, and the order its stations schedule by.
    monitor: (
      <MonitorDock
        playback={playback !== null && playback.status === "ready" ? playback : null}
        cast={cast}
        waiting={live.computing !== null ? `正在精确计算：${live.computing}…` : live.busy ? "正在计算…" : undefined}
        selectedNodeId={selectedNodeId}
        onSelect={setSelectedNodeId}
        onLocate={(nodeId) => {
          setSelectedNodeId(nodeId)
          camera.locate(nodeId)
        }}
        onFollow={(nodeId) => {
          setSelectedNodeId(nodeId)
          askFollow(nodeId)
        }}
        policy={monitorPolicy}
        onPolicy={monitorPolicy === null ? null : (scheduler) => onChooseScheduler(scheduler as PrbScheduler)}
        computing={!live.ready}
      />
    ),
    overview: (
      <>
        {live.activeRunId !== null && (
          <PlaybackSource
            key={live.activeRunId}
            runId={live.activeRunId}
            carryS={simTimeS}
            onState={(controls) => {
              // The playhead's time is kept apart: an edit made now is made at that moment.
              setPlayback((shown) => (shown === controls ? shown : controls))
              setSimTimeS((time) => (time === controls.simTimeS ? time : controls.simTimeS))
            }}
          />
        )}
        <Panel label="场景" description="从场景库打开一个场景；工作区为它新建一个会话并精确计算。">
          <div className="flex flex-wrap items-end gap-3">
            <LabeledField label="场景" className="w-full max-w-xs">
              <SelectBox value={wantedBundleId ?? ""} disabled={scenes === null} onChange={(event) => chooseScene(event.target.value)}>
                {(scenes ?? []).map((summary) => (
                  <option key={summary.bundle_id} value={summary.bundle_id}>
                    {sceneLabel(summary)}
                  </option>
                ))}
              </SelectBox>
            </LabeledField>
            {scenesFailure !== null && (
              <Button variant="outline" size="sm" onClick={() => setLibraryAttempt((tries) => tries + 1)}>
                重试
              </Button>
            )}
          </div>
          {scenesFailure !== null && <ErrorNotice error={scenesFailure} headline="无法读取场景库：" />}
          {sceneFailure !== null && <ErrorNotice error={sceneFailure} headline="无法打开这个场景：" onRetry={() => setAttempt((tries) => tries + 1)} />}
          {/* A scene brought in as a file is not in the library's list, so the scene open on the page is named here. */}
          {scene !== null && (
            <p role="status" aria-label="当前打开的场景" className="text-xs leading-5 text-muted-foreground">
              当前打开：{scene.bundle.name}（{scene.bundle.bundle_id}）
            </p>
          )}
        </Panel>
        <Panel label="工作流程" description="实验室的工作流程从这里打开，盖在场景上；场景在它旁边仍然可以操作。">
          {ways(["library", "场景库"], ["director", "动作导演"], ["recommend", "基站组合推荐"], ["strategy", "调度策略"], ["origin", "数据来源"])}
        </Panel>
      </>
    ),
    stations: (
      <>
        <LiveSiteGuard
          draft={draft}
          canUndo={edits.canUndo}
          canRedo={edits.canRedo}
          disabled={!live.ready}
          onUndo={() => void edits.undo()}
          onRedo={() => void edits.redo()}
          onRestoreDefaults={() => void edits.restoreDefaults()}
          onRestoreSite={restoreSite}
        />
        {draft !== null && (
          <StationSwitches draft={draft} simTimeS={editTime()} disabled={!live.ready} onSwitch={onSwitch} onRadio={onRadio} />
        )}
        {ways(["strategy", "调度策略与运行对比"], ["recommend", "基站组合推荐"])}
      </>
    ),
    terminals: (
      <>
        {draft !== null && (
          <LiveEventTriggers
            draft={draft}
            disabled={!live.ready}
            selectedNodeId={selectedNodeId}
            onSelect={setSelectedNodeId}
            lockedNodeId={lockedNodeId}
            onLock={(locked) => setLockedNodeId(locked ? selectedNodeId : null)}
            cast={cast}
            sample={sample}
            simTimeS={editTime()}
            onOccult={onOccult}
            onBurst={onBurst}
            onJam={onJam}
          />
        )}
      </>
    ),
    experiments: (
      <>
        {draft !== null && (
          <ExperimentParameters
            draft={draft}
            disabled={!live.ready}
            obstacleId={obstacleId}
            onSelectObstacle={setObstacleId}
            onFlowRate={onFlowRate}
            onObstacle={onObstacle}
            onA3={onA3}
          />
        )}
        {draft !== null && (
          <ObstacleEditor
            draft={draft}
            disabled={!live.ready}
            selectedId={obstacleId}
            placing={tool === "add-obstacle"}
            onSelect={(id) => setObstacleId(id)}
            onPlace={() => armTool("add-obstacle")}
            onDelete={(id) => now(`删除遮挡物 ${id}`, { target_kind: "obstacle", target_id: id, field: "", op: "remove", value: null })}
            onResize={onResizeObstacle}
          />
        )}
        {draft !== null && (
          <RouteEditor
            draft={draft}
            disabled={!live.ready}
            selectedRouteId={routeId}
            addingCorner={tool === "add-waypoint"}
            onSelectRoute={setRouteId}
            onAddCorner={() => armTool("add-waypoint")}
            onRemoveLastCorner={() => {
              const route = draft.venue.routes.find((item) => item.route_id === (routeId ?? draft.venue.routes[0]?.route_id))
              if (route !== undefined && route.waypoints_m.length > 2) {
                now(`路线 ${route.route_id} 撤销末尾航点`, { target_kind: "route", target_id: route.route_id, field: "waypoints_m", op: "set", value: route.waypoints_m.slice(0, -1) })
              }
            }}
            onDelete={(id) => now(`删除路线 ${id}`, { target_kind: "route", target_id: id, field: "", op: "remove", value: null })}
            onSet={onRouteSet}
            onFollow={(nodeId, id) =>
              void edits.commit({ kind: "scenario", id: newEditNumber(), label: `终端 ${nodeId} 沿路线 ${id} 行走`, change: { type: "follow_route", nodeId, routeId: id } })
            }
          />
        )}
        {ways(["director", "动作导演"])}
      </>
    ),
    data: (
      <>
        <CoveragePanel
          coverage={coverage}
          venue={draft?.venue ?? null}
          kpis={kpis}
          hoveredDbm={coverage.layer === "delta" ? null : readAt(coverage.field?.values, pointer)}
          hoveredDeltaDb={coverage.layer === "delta" ? readAt(coverage.delta?.delta_db, pointer) : null}
        />
        {/* The walk's chart reads the field as computed, which each walk's fit is of. */}
        <MeasuredWalkCompare venue={draft?.venue ?? null} field={coverage.plainField} fits={coverage.fits} walkId={chosenWalk} simTimeS={simTimeS} onSelectWalk={setWalkId} />
        {ways(["origin", "数据来源"], ["library", "场景库"])}
      </>
    ),
  }

  // The drawers hold what works on the scene that is open; with none open, the scene library's drawer is not offered.
  const drawerContent = scene === null ? null : (() => {
    switch (drawer) {
      case "library":
        return (
          <WorkspaceDrawer title="场景库" description="平台与您保存的场景，各带规范输入指纹（sha256）；保存、导出与导入，以及运行记录。" onClose={closeDrawer} extra={null}>
            <SceneLibraryPanel
              unheaded
              client={client}
              scenes={scenes ?? []}
              draft={draft}
              base={scene === null ? null : { bundleId: scene.bundle.bundle_id, description: scene.bundle.description }}
              venueRef={live.session?.venue ?? null}
              disabled={!live.ready}
              sessionRunIds={live.runs.map((run) => run.runId)}
              onSaved={() => setLibraryAttempt((tries) => tries + 1)}
              onOpen={openBroughtScene}
              toasts={toasts}
            />
          </WorkspaceDrawer>
        )
      case "director":
        return (
          <WorkspaceDrawer title="动作导演" description="为场景的脚本加入一个定时动作：选类型、目标和时刻，加入后立即生效。" onClose={closeDrawer}>
            {draft !== null && (
              <ActionDirector unheaded draft={draft} disabled={!live.ready} durationS={playback?.durationS ?? scene?.bundle.scenario.duration_s ?? 0} simTimeS={simTimeS} onSchedule={onSchedule} />
            )}
          </WorkspaceDrawer>
        )
      case "recommend":
        return (
          <WorkspaceDrawer title="基站组合推荐" description="让网关评估保留哪些基站可以既覆盖又省电，并把一个组合应用到场景。" onClose={closeDrawer}>
            {draft !== null && (
              <StationRecommenderPanel client={client} draft={draft} disabled={!live.ready} sessionId={live.session?.session_id ?? null} onApply={onApplyStations} />
            )}
          </WorkspaceDrawer>
        )
      case "strategy":
        return (
          <WorkspaceDrawer title="调度策略与运行对比" description="切换基站的 PRB 调度策略，并把各次运行并排比较；可把其中一次的配置采纳为当前配置。" onClose={closeDrawer}>
            {draft !== null && (
              <StrategyComparePanel
                client={client}
                draft={draft}
                disabled={!live.ready}
                runs={live.runs}
                activeRunId={live.activeRunId}
                baselineRunId={live.baselineRunId}
                strategies={strategies}
                onChoose={onChooseScheduler}
                onEnable={onEnablePrb}
              />
            )}
          </WorkspaceDrawer>
        )
      case "origin":
        return <DataOriginDrawer onClose={closeDrawer} runId={live.activeRunId} scenarioId={playback?.meta?.scenario_id ?? null} level={level} source={source} engineBackend={engineBackend} venue={draft?.venue ?? null} coverage={coverage} />
      default:
        return null
    }
  })()

  return (
    <TwinWorkspaceFrame
      status={{
        part: "孪生工作台",
        venue: { choices: placeChoices.map((choice) => ({ id: choice.venueId, label: choice.name })), chosen: venueIdOfScene, onChoose: (next) => void navigate(withQuery(WORKSPACE_PART_PATH.overview, { venue: next })) },
        scene: scene?.bundle.name ?? null,
        run: live.activeRunId,
        simTimeS: playback?.durationS === undefined ? null : simTimeS,
        durationS: playback?.durationS ?? null,
        playing: playback?.playing ?? null,
        // The engine at work on the scene — a scene being opened and computed, or an edit being recomputed — is said before the run's state.
        computing: live.busy || live.computing !== null,
        engine: engineBackend === null ? null : engineBackend === "python_ref" ? "Python 引擎" : "ns-3 + 5G-LENA 引擎",
        host,
        simplification,
      }}
      stage={
        scene === null ? (
          // Until a scene is open there is no place to draw; the dock says what became of the one asked for.
          <div className="absolute inset-0 flex items-center justify-center p-6">
            <p className="rounded-panel border border-border bg-card px-4 py-3 text-sm text-muted-foreground shadow-card">
              {scenes === null && scenesFailure === null ? "正在读取场景库…" : "打开一个场景，它的场所就会在这里铺满窗口。"}
            </p>
          </div>
        ) : (
        <WorkspaceStage
          scene={place}
          selectedNodeId={selectedNodeId}
          onSelect={setSelectedNodeId}
          camera={camera}
          mode={mode}
          basemapUri={draft?.venue.coordinate_system.basemap_uri ?? null}
          planView={planView}
          onViewChange={setPlanView}
          onGroundPointer={(at: GroundPointer) => setPointer(at.nodeId === null ? [at.x, at.y] : null)}
          askedView={view.preset}
          pipDefaultOpen={view.pip}
          followNodeId={view.followNodeId}
          overlay={playback === null ? undefined : <PlaybackOverlay controls={playback} estimating={estimate !== null} />}
          coverage={fieldShown ? sceneCoverage : null}
          // The legend of the field stands in the dock, not over a corner of the scene.
          coverageLegend={false}
          // The dots of traffic stand still while the playback does.
          trafficFlowing={playback?.playing ?? true}
        >
          {fieldShown && <CoverageOverlay field={coverage.field} delta={coverage.delta} layer={coverage.layer} />}
          {draft !== null && handlesShown && (
            <WorkbenchOverlay scene={place} view={planView} draft={draft} tool={tool} disabled={!live.ready} selectedObstacleId={obstacleId} selectedRouteId={routeId} onGroundClick={onGroundClick} onDrop={onDrop} />
          )}
        </WorkspaceStage>
        )
      }
      viewControls={
        <ViewControls
          mode={mode}
          onModeChange={setMode}
          camera={camera}
          layers={[
            { id: "field", label: "覆盖场", shown: fieldShown, onToggle: setFieldShown },
            // The editors work on the plan alone.
            { id: "handles", label: "编辑手柄", shown: handlesShown, onToggle: setHandlesShown, modes: ["plan"] },
            { id: "legend", label: "图例", shown: legendShown, onToggle: setLegendShown },
          ]}
        >
          {mode === "plan" && <CoverageLayerChoice coverage={coverage} />}
        </ViewControls>
      }
      live={<TerminalLiveStrip node={followed} sample={followedSample} />}
      playback={playback === null ? undefined : <PlaybackBar controls={playback} compact />}
      numbers={
        <>
          <BaselineBar live={live} />
          <KpiCards kpis={kpis} baseline={baselineKpis} source={source} level={level} engineBackend={engineBackend ?? undefined} />
          {fieldShown && legendShown && sceneCoverage !== null && <DockCoverageLegend spec={sceneCoverage} />}
        </>
      }
      tab={tab}
      onTabChange={setTab}
      panel={view.panel}
      onPanelChange={onPanelChange}
      counts={{ stations: draft?.stationIds.length, terminals: draft?.terminalIds.length }}
      panels={panels}
      timeline={{
        title: "实验时间轴",
        children:
          draft !== null ? (
            <ExperimentTimeline draft={draft} durationS={playback?.durationS ?? scene?.bundle.scenario.duration_s ?? 0} simTimeS={simTimeS} onSeek={(timeS) => playback?.seek(timeS)} />
          ) : (
            <p className="text-sm text-muted-foreground">打开一个场景后，它的脚本在这里按轨道展开，播放头在各轨道上同步。</p>
          ),
      }}
      drawer={drawerContent}
    />
  )
}

/** One live edit made at one moment. */
function oneEdit(id: number, label: string, atS: number, patches: readonly LiveEditPatchJson[]): WorkbenchEdit {
  return { kind: "live", id, label, groups: [{ atS, patches }] }
}

/** Which run the numbers are read against, and the way to keep one as that run. */
function BaselineBar({ live }: { readonly live: LiveEditController }): ReactElement {
  return (
    <div className="mb-3 flex flex-wrap items-center gap-2 border-b border-border pb-3 text-sm">
      <span className="text-muted-foreground">对照运行：</span>
      {live.baselineRunId === null ? (
        <span className="text-muted-foreground">无（这是工作台显示的第一次运行）</span>
      ) : (
        <span className="font-mono text-foreground" data-baseline-run={live.baselineRunId}>
          {live.baselineRunId}
        </span>
      )}
      {live.pinnedBaselineRunId === null ? (
        <span className="text-xs text-muted-foreground">每次精确重算后，自动换成改动前的上一次运行。</span>
      ) : (
        <StatusTagPinned />
      )}
      <Button
        variant="outline"
        size="sm"
        disabled={live.activeRunId === null}
        aria-pressed={live.pinnedBaselineRunId !== null}
        onClick={() => live.pinBaseline(live.pinnedBaselineRunId === null ? live.activeRunId : null)}
      >
        {live.pinnedBaselineRunId === null ? "锁定当前运行为对照" : "取消锁定对照"}
      </Button>
    </div>
  )
}

/** The legend of the coverage field laid over the place, standing with the numbers in the dock: it covers nothing of the scene, and is in reach whatever page of the dock is open. */
function DockCoverageLegend({ spec }: { readonly spec: CoverageOverlaySpec }): ReactElement {
  return (
    <section aria-label="覆盖场图例" className="rounded-panel border border-border px-2.5 py-2">
      <LegendColorbar scale={spec.scale} maxMbps={spec.mostMbps} />
      {spec.source !== undefined && spec.source !== "" && (() => {
        const origin = coverageOriginWords(spec.source, spec.method ?? spec.source)
        return (
          <p className="mt-1 text-xs leading-5 text-muted-foreground" data-coverage-origin>
            来源：{origin.computedBy} · 估算{origin.sentence === "" ? "" : ` · ${origin.sentence}`}
          </p>
        )
      })()}
    </section>
  )
}

/** The word that says the baseline is one a person chose to keep. */
function StatusTagPinned(): ReactElement {
  return <span className="rounded-md bg-link-soft px-1.5 py-0.5 text-xs text-link">已锁定：之后的改动都与它对照</span>
}

/** What stands behind the numbers on screen: the run, how far it may be trusted, the field's tracer and the place's own data. */
function DataOriginDrawer({
  onClose,
  runId,
  scenarioId,
  level,
  source,
  engineBackend,
  venue,
  coverage,
}: {
  readonly onClose: () => void
  readonly runId: string | null
  readonly scenarioId: string | null
  readonly level: ConfidenceLevel
  readonly source: ConfidenceSource
  readonly engineBackend: EngineBackendKind | null
  readonly venue: VenueJson | null
  readonly coverage: CoverageController
}): ReactElement {
  const { t } = useTerminology()
  const field = coverage.field
  const fields = venue?.precomputed_fields ?? []
  // How far the field shown may be trusted, said of that field and of no other: the boundary of its
  // own confidence level, save that a calibrated field is trusted for what its Calibration was made
  // against — a measurement, or walks a program made — which its level's sentence alone cannot say.
  const calibration = coverage.calibration
  const fieldBoundary =
    field === null
      ? null
      : field.source !== "measured_calibrated"
        ? confidenceBoundary(field.confidence_level)
        : calibration !== null && calibration.calibrated
          ? `${calibrationBasisWord(calibration)} · ${calibratedFieldBoundary(calibration)}`
          : calibratedFieldBoundary(null)
  return (
    <WorkspaceDrawer title="数据来源" description="画面上的每个数字来自哪里，可以信到哪里；覆盖场由谁追踪，场所随附了哪些数据。" onClose={onClose}>
      <Panel label="数据来源与适用范围">
        <dl className="description-list grid grid-cols-[max-content_minmax(0,1fr)] gap-x-4 gap-y-2 text-field">
          <dt>{t("Run")}</dt>
          <dd className="font-mono text-xs">{runId ?? "—"}</dd>
          <dt>场景</dt>
          <dd className="font-mono text-xs">{scenarioId ?? "—"}</dd>
          <dt>来源</dt>
          <dd>
            <ConfidenceBadge level={level} source={source} engineBackend={engineBackend ?? undefined} explain />
          </dd>
        </dl>
      </Panel>
      <Panel label="覆盖场的来源" description="覆盖场是按场景的基站与场所几何估算的参考信号功率，不是引擎的运行结果。">
        {field === null ? (
          <p className="text-sm text-muted-foreground">{coverage.working ? "正在计算…" : "—"}</p>
        ) : (
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <StatusTag tone="neutral">{coverageOriginWords(field.source, field.grid.method).computedBy}</StatusTag>
            <StatusTag tone={field.confidence_level === "hybrid_calibrated" ? "success" : "neutral"}>{confidenceLevelLabel(field.confidence_level)}</StatusTag>
            <span className="text-muted-foreground">
              {field.grid.step_m} m 网格 · 高度 {field.grid.height_m} m
            </span>
          </div>
        )}
        {field !== null && coverageOriginWords(field.source, field.grid.method).sentence !== "" && (
          <p className="text-xs leading-5 text-muted-foreground">{coverageOriginWords(field.source, field.grid.method).sentence}</p>
        )}
        {fieldBoundary !== null && (
          <p role="status" aria-label="覆盖场的可信范围" className="text-xs leading-5 text-muted-foreground">
            {fieldBoundary}
          </p>
        )}
      </Panel>
      <Panel label="场所随附的数据" description={rayFieldIdsOf(venue).length > 0 ? `这个场所随附 ${rayFieldIdsOf(venue).length} 个预计算射线场。` : undefined}>
        {fields.length === 0 ? (
          <p className="text-sm text-muted-foreground">这个场所没有随附预计算场或步行，因此未校准：没有实测数据。</p>
        ) : (
          <ul className="flex flex-col gap-2 text-xs">
            {fields.map((item) => (
              <li key={item.field_id} className="flex min-w-0 flex-col gap-0.5">
                <span className="text-foreground">
                  {item.name === "" ? item.field_id : item.name}
                  <span className="ml-2 text-muted-foreground">{walkKindWord(item)}</span>
                </span>
                {item.source_note !== "" && <span className="text-muted-foreground">{item.source_note}</span>}
              </li>
            ))}
          </ul>
        )}
      </Panel>
    </WorkspaceDrawer>
  )
}
