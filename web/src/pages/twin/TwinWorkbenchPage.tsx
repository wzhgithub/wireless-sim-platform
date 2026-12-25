/**
 * The twin workbench: a scene of the Digital Twin that a person changes while it runs (features
 * 19–20, 22–27, 36–39, 46–52, 57–59, 62 and 72).
 *
 * The page opens a scene of the library in a session of the gateway and computes it exactly. From
 * there every change is made twice over at once: written into the scene the page holds, so that
 * what is shown changes the moment a control is used, and sent to the gateway as a live edit,
 * which answers an estimate at once and the engine's exact result after. When the exact result
 * arrives it takes the place of the estimate, and the run before it stays as the one it is read
 * against.
 *
 * The page itself lays the workbench out: the place with its playhead and the numbers on one side,
 * and on the other the panels that change the scene. How the edits are kept, sent, undone and made
 * again is in `useWorkbenchEdits`; how the gateway answers them is in `useLiveEditSession`.
 *
 * Every name a panel writes for a thing of the domain comes from the terminology in use, so that
 * a Terminal Node is never called anything but what the chosen vocabulary calls it.
 */

import { useEffect, useMemo, useRef, useState } from "react"
import type { ReactElement } from "react"
import { useSearchParams } from "react-router-dom"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice } from "../../results/RequestStates"
import { Button, LabeledField, PageHeader, Panel, SelectBox } from "../../ui/kit"
import type { LiveEditPatchJson, TwinSceneBundleJson, TwinVenueJson as VenueJson, VenueObstacleJson } from "../../twin/api/types"
import { fetchScene, fetchScenes, fetchVenueDocument, workbenchErrorMessage } from "../../twin/workbench/workbenchApi"
import type { TwinSceneBundleSummaryJson } from "../../twin/workbench/workbenchApi"
import type { LiveEditController } from "../../twin/workbench/useLiveEditSession"
import { useLiveEditSession } from "../../twin/workbench/useLiveEditSession"
import type { WorkbenchEdit } from "../../twin/workbench/liveEditModel"
import type { PlanDrop, PlanTool } from "../../twin/workbench/WorkbenchOverlay"
import { WorkbenchOverlay } from "../../twin/workbench/WorkbenchOverlay"
import { CollapsibleSection } from "../../twin/shared/CollapsibleSection"
import { confidenceLevelOf } from "../../twin/shared/ConfidenceBadge"
import type { ConfidenceSource } from "../../twin/shared/ConfidenceBadge"
import { SubNavAnchors } from "../../twin/shared/SubNavAnchors"
import { ToastStack, useToasts } from "../../twin/shared/ToastStack"
import { TwinPageProviders } from "../../twin/shared/TwinPageProviders"
import { buildTwinScene } from "../../twin/shared/twinScene"
import { useTerminology } from "../../twin/terminology/TerminologyProvider"
import { TerminologySwitcher } from "../../twin/terminology/TerminologySwitcher"
import type { PlaybackController } from "../../twin/playback/usePlaybackController"
import { usePlaybackController } from "../../twin/playback/usePlaybackController"
import type { PlanView } from "../../twin/viewport2d/projection"
import { EditStatus } from "../../twin/workbench/EditStatus"
import { KpiCards } from "../../twin/workbench/KpiCards"
import { ExperimentParameters, StationSwitches } from "../../twin/workbench/LiveEditControls"
import type { A3Params, ObstacleField, RadioField } from "../../twin/workbench/LiveEditControls"
import { LiveSiteGuard } from "../../twin/workbench/LiveSiteGuard"
import { ObstacleEditor } from "../../twin/workbench/ObstacleEditor"
import { RouteEditor } from "../../twin/workbench/RouteEditor"
import { LiveEventTriggers } from "../../twin/workbench/LiveEventTriggers"
import { canDraw3D, WorkbenchStage } from "../../twin/workbench/WorkbenchStage"
import type { StageMode } from "../../twin/workbench/WorkbenchStage"
import { tellOfEvent, useWorkbenchEdits } from "../../twin/workbench/useWorkbenchEdits"
import type { OpenedScene } from "../../twin/workbench/useWorkbenchEdits"
import { useBaselineKpis } from "../../twin/workbench/useBaselineKpis"
import { ExperimentTimeline } from "../../twin/workbench/ExperimentTimeline"
import { ActionDirector } from "../../twin/workbench/ActionDirector"
import type { ActionRequest } from "../../twin/workbench/ActionDirector"
import { StrategyComparePanel } from "../../twin/workbench/StrategyComparePanel"
import { StationRecommenderPanel } from "../../twin/workbench/StationRecommenderPanel"
import { SceneLibraryPanel } from "../../twin/workbench/SceneLibraryPanel"
import { jammerIsEmittingAt, nearestJammerOf, prbInterfacesOf, stationInService } from "../../twin/workbench/liveEditModel"
import type { PrbScheduler } from "../../twin/workbench/liveEditModel"
import { useCoverageField } from "../../twin/workbench/useCoverageField"
import { CoverageOverlay } from "../../twin/workbench/CoverageOverlay"
import { CoveragePanel } from "../../twin/workbench/CoveragePanel"
import { MeasuredWalkCompare } from "../../twin/workbench/MeasuredWalkCompare"
import { LegendColorbar } from "../../twin/shared/LegendColorbar"
import type { GroundPointer } from "../../twin/viewport2d/Viewport2D"
import { walkIdsOf } from "../../twin/workbench/useCoverageField"
import { calibratedValues } from "../../twin/workbench/coverageMath"
import { kpisOfEstimate, kpisOfFrame } from "../../twin/workbench/workbenchMetrics"
import "./twin.css"
import "./workbench.css"

/** Where the page's address names the scene to open. */
const SCENE_PARAMETER = "bundle_id"

/** The words for a field of a Radio Interface and of a body, as an edit is named. */
const RADIO_FIELD_WORD: Readonly<Record<RadioField, string>> = {
  tx_power_dbm: "发射功率",
  band_center_hz: "中心频率",
  bandwidth_hz: "带宽",
  pointing_az_deg: "波束指向",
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

export interface TwinWorkbenchPageProps {
  /** The least time between two readings of how a recomputation stands; short where a test has no time to wait. */
  readonly pollMs?: number
}

/** The twin workbench. */
export function TwinWorkbenchPage({ pollMs }: TwinWorkbenchPageProps = {}): ReactElement {
  return (
    <TwinPageProviders>
      <Workbench pollMs={pollMs} />
      <ToastStack />
    </TwinPageProviders>
  )
}

/**
 * Reads the run on screen as the playback does, and hands what it shows to the page.
 *
 * A run that replaces another — the exact result of an edit — is taken up where the playhead was
 * left in the one before it, so that a change does not throw the person back to the start of the
 * run. `carryS` is that moment, read when this run replaces the one before it.
 */
function PlaybackSource({
  runId,
  carryS,
  onState,
}: {
  readonly runId: string
  readonly carryS: number
  readonly onState: (controls: PlaybackController) => void
}): null {
  const controls = usePlaybackController(runId)
  const latest = useRef(onState)
  latest.current = onState
  const carried = useRef(false)
  // The moment is the one the playhead had when this run replaced the one before it: the new run
  // reports its own first moment at once, which must not be mistaken for it.
  const momentToCarry = useRef(carryS)
  useEffect(() => {
    latest.current(controls)
    // The run's shape is needed first: until it is read, a moment of the run cannot be told from its end.
    if (!carried.current && controls.status === "ready" && controls.durationS > 0) {
      carried.current = true
      if (momentToCarry.current > 0) {
        controls.seek(Math.min(momentToCarry.current, controls.durationS))
      }
    }
  })
  return null
}

/** The workbench on the scene it has opened. */
function Workbench({ pollMs }: TwinWorkbenchPageProps): ReactElement {
  const client = useGatewayClient()
  const toasts = useToasts()
  const { t } = useTerminology()
  // The page's address names the scene that is open: the scene chosen in the picker is written
  // there, so that a link to another scene and the picker agree on which scene is open.
  const [searchParams, setSearchParams] = useSearchParams()
  const [scenes, setScenes] = useState<readonly TwinSceneBundleSummaryJson[] | null>(null)
  const [scenesFailure, setScenesFailure] = useState<unknown>(null)
  const [sceneFailure, setSceneFailure] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)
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
  }, [client, attempt])

  const wantedBundleId = searchParams.get(SCENE_PARAMETER) ?? scenes?.[0]?.bundle_id ?? null

  const chooseScene = (bundleId: string): void => {
    const next = new URLSearchParams(searchParams)
    next.set(SCENE_PARAMETER, bundleId)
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

  const place = useMemo(
    () => buildTwinScene({ venue: draft?.venue ?? null, meta: playback?.meta ?? null, frame: playback?.frame ?? null, selectedNodeId }),
    [draft?.venue, playback?.meta, playback?.frame, selectedNodeId],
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
  const chosenFit = chosenWalk === null ? undefined : coverage.fits.get(chosenWalk)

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

  return (
    <div className="twin-page workbench-page">
      <PageHeader
        title="孪生工作台"
        description="在一个场景里边看边改：改动立即按估算显示，随后由引擎的精确结果替换，并与改动前对照。"
        extra={<TerminologySwitcher className="w-56" />}
      />
      <SubNavAnchors
        anchors={[
          { id: "workbench-scene", label: "场景" },
          { id: "workbench-stage", label: "场景视图" },
          { id: "workbench-kpis", label: "关键指标" },
          { id: "workbench-coverage", label: "覆盖场" },
          { id: "workbench-walks", label: "实测步行对照" },
          { id: "workbench-timeline", label: "实验时间轴" },
          { id: "workbench-director", label: "动作导演" },
          { id: "workbench-strategy", label: "调度策略" },
          { id: "workbench-recommend", label: "基站组合推荐" },
          { id: "workbench-library", label: "场景库" },
          { id: "workbench-site", label: "现场边界" },
          { id: "workbench-stations", label: t("Base Station") },
          { id: "workbench-parameters", label: "实验参数" },
          { id: "workbench-obstacles", label: "遮挡物" },
          { id: "workbench-routes", label: "路线与航点" },
          { id: "workbench-terminals", label: t("Terminal Node") },
        ]}
      />

      <div id="workbench-scene" className="scroll-mt-24">
        <Panel label="场景" description="从场景库打开一个场景；工作台为它新建一个会话并精确计算。">
          <div className="flex flex-wrap items-end gap-3">
            <LabeledField label="场景" className="w-full max-w-xs">
              <SelectBox value={wantedBundleId ?? ""} disabled={scenes === null} onChange={(event) => chooseScene(event.target.value)}>
                {(scenes ?? []).map((summary) => (
                  <option key={summary.bundle_id} value={summary.bundle_id}>
                    {summary.name}
                  </option>
                ))}
              </SelectBox>
            </LabeledField>
            {scenesFailure !== null && (
              <Button variant="outline" size="sm" onClick={() => setAttempt((tries) => tries + 1)}>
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
      </div>

      {scene !== null && (
        <>
          <div className="workbench-status rounded-lg border border-border bg-card px-3 py-2">
            <EditStatus
              busy={live.busy}
              computing={live.computing}
              failure={live.failure}
              pending={live.pending}
              sceneEstimate={live.sceneEstimate}
              onRunNow={() => void live.runNow()}
            />
          </div>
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
          <div className="workbench-grid">
            <div className="workbench-main flex min-w-0 flex-col gap-4">
              <CollapsibleSection id="workbench-stage" label="场景视图" description="这次运行所在的场所，三维或二维；改动在右边的面板里进行。">
                <WorkbenchStage
                  scene={place}
                  basemapUri={draft?.venue.coordinate_system.basemap_uri ?? null}
                  playback={playback}
                  selectedNodeId={selectedNodeId}
                  onSelect={setSelectedNodeId}
                  mode={mode}
                  onModeChange={setMode}
                  view={planView}
                  onViewChange={setPlanView}
                  onGroundPointer={(at: GroundPointer) => setPointer(at.nodeId === null ? [at.x, at.y] : null)}
                >
                  <CoverageOverlay field={coverage.field} delta={coverage.delta} layer={coverage.layer} fit={chosenFit ?? null} />
                  {draft !== null && (
                    <WorkbenchOverlay
                      scene={place}
                      view={planView}
                      draft={draft}
                      tool={tool}
                      disabled={!live.ready}
                      selectedObstacleId={obstacleId}
                      selectedRouteId={routeId}
                      onGroundClick={onGroundClick}
                      onDrop={onDrop}
                    />
                  )}
                </WorkbenchStage>
              </CollapsibleSection>
              <div id="workbench-kpis" className="scroll-mt-24 rounded-xl border border-border bg-card p-4 shadow-card">
                <BaselineBar live={live} />
                <KpiCards kpis={kpis} baseline={baselineKpis} source={source} level={level} engineBackend={playback?.meta?.engine_backend} />
              </div>
              <CollapsibleSection id="workbench-coverage" label="覆盖场" description="场所地面上的参考信号功率：热图、来源、对照差值与实测偏置回归。">
                <div className="workbench-coverage flex min-w-0 flex-col gap-4">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <LegendColorbar scale={coverage.layer === "delta" ? "delta" : "rsrp"} className="w-64" />
                    <p className="text-xs leading-5 text-muted-foreground">
                      {coverage.layer === "delta"
                        ? "差值图层：与对照场逐点相减，暖色变差、冷色变好。"
                        : coverage.layer === "calibrated"
                          ? "实测校准图层：按所选步行的偏置回归校正后的场。"
                          : "场强图层：按参考信号功率着色。"}
                      {pointer === null ? " 把指针放在平面图上可读出该处的值。" : ""}
                    </p>
                  </div>
                  <CoveragePanel
                    coverage={coverage}
                    venue={draft?.venue ?? null}
                    kpis={kpis}
                    hoveredDbm={coverage.layer === "delta" ? null : readAt(coverage.layer === "calibrated" && coverage.field !== null && chosenFit !== undefined ? calibratedValues(coverage.field, chosenFit) : coverage.field?.values, pointer)}
                    hoveredDeltaDb={coverage.layer === "delta" ? readAt(coverage.delta?.delta_db, pointer) : null}
                  />
                </div>
              </CollapsibleSection>
              <CollapsibleSection id="workbench-walks" label="实测步行对照" description="场所随附的实测步行与模型场的对照：各步行的拟合误差，以及沿步行路线的模型曲线。">
                <MeasuredWalkCompare
                  venue={draft?.venue ?? null}
                  field={coverage.field}
                  fits={coverage.fits}
                  walkId={chosenWalk}
                  simTimeS={simTimeS}
                  onSelectWalk={setWalkId}
                />
              </CollapsibleSection>
              <CollapsibleSection id="workbench-timeline" label="实验时间轴" description="场景的脚本：每种定时动作一条轨道，播放头在各轨道上同步。">
                {draft !== null && (
                  <ExperimentTimeline
                    draft={draft}
                    durationS={playback?.durationS ?? scene?.bundle.scenario.duration_s ?? 0}
                    simTimeS={simTimeS}
                    onSeek={(timeS) => playback?.seek(timeS)}
                  />
                )}
              </CollapsibleSection>
              <div id="workbench-director" className="scroll-mt-24">
                {draft !== null && (
                  <ActionDirector
                    draft={draft}
                    disabled={!live.ready}
                    durationS={playback?.durationS ?? scene?.bundle.scenario.duration_s ?? 0}
                    simTimeS={simTimeS}
                    onSchedule={onSchedule}
                  />
                )}
              </div>
              <CollapsibleSection id="workbench-strategy" label="调度策略与运行对比" description="切换基站的 PRB 调度策略，并把各次运行并排比较；可把其中一次的配置采纳为当前配置。">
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
              </CollapsibleSection>
              <CollapsibleSection id="workbench-recommend" label="基站组合推荐" description="让网关评估保留哪些基站可以既覆盖又省电，并把一个组合应用到场景。">
                {draft !== null && (
                  <StationRecommenderPanel
                    client={client}
                    draft={draft}
                    disabled={!live.ready}
                    sessionId={live.session?.session_id ?? null}
                    onApply={onApplyStations}
                  />
                )}
              </CollapsibleSection>
            </div>
            <aside className="workbench-side flex min-w-0 flex-col gap-4">
              <div id="workbench-site" className="scroll-mt-24">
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
              </div>
              <div id="workbench-stations" className="scroll-mt-24">
                {draft !== null && (
                  <StationSwitches draft={draft} simTimeS={editTime()} disabled={!live.ready} onSwitch={onSwitch} onRadio={onRadio} />
                )}
              </div>
              <div id="workbench-parameters" className="scroll-mt-24">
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
              </div>
              <div id="workbench-obstacles" className="scroll-mt-24">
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
              </div>
              <div id="workbench-routes" className="scroll-mt-24">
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
              </div>
              <div id="workbench-terminals" className="scroll-mt-24">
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
              </div>
            </aside>
          </div>
          <div id="workbench-library" className="scroll-mt-24">
            <SceneLibraryPanel
              client={client}
              scenes={scenes ?? []}
              draft={draft}
              base={scene === null ? null : { bundleId: scene.bundle.bundle_id, description: scene.bundle.description }}
              venueRef={live.session?.venue ?? null}
              disabled={!live.ready}
              sessionRunIds={live.runs.map((run) => run.runId)}
              onSaved={() => setAttempt((tries) => tries + 1)}
              onOpen={openBroughtScene}
              toasts={toasts}
            />
          </div>
        </>
      )}
    </div>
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

/** The word that says the baseline is one a person chose to keep. */
function StatusTagPinned(): ReactElement {
  return <span className="rounded-md bg-link-soft px-1.5 py-0.5 text-xs text-link">已锁定：之后的改动都与它对照</span>
}
