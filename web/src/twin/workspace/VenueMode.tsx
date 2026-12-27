/**
 * The opening view of the Twin Workspace: a place, drawn as its venue and its scene's script set
 * it out, with no run on screen — the Digital Twin's first screen, the place itself (ADR-0014).
 *
 * The workspace opens on the Binjiang park; the laboratory comes second, and the platform's other
 * places after it (the record's Q25). A place is chosen in the bar above the scene, and what the
 * dock offers is read from the gateway as it stands: the place's scenes, with the way to open one
 * in a session and compute it exactly; the runs the user has made, with the way to play one; the
 * engines this host can run; the architecture of the twin; and what the place's data is and where
 * it came from. Each page the workspace gathered — the algorithm engines, the job pipeline, the
 * run data centre, the live data and the demonstrations — opens from here as a sheet over the
 * scene, at the address it always had; the high-speed corridor is a mode of the workspace of its
 * own (`CorridorMode`).
 */

import { useEffect, useMemo, useState } from "react"
import type { ReactElement, ReactNode } from "react"
import { useNavigate } from "react-router-dom"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice } from "../../results/RequestStates"
import { Button, DataTable, EmptyState, LabeledField, Panel, RadioChoice, SelectBox, StatCard, StatGrid, StatusTag, TextLink } from "../../ui/kit"
import { fetchTwinVenue, fetchTwinVenues } from "../api/twinClient"
import type { PlaybackMetaJson, PlaybackNodeInfoJson, TwinSceneBundleJson, TwinVenueJson, TwinVenueSummaryJson } from "../api/types"
import { EngineBackendCards } from "../architecture/EngineBackendCards"
import { FiveLayerImplementation } from "../architecture/FiveLayerImplementation"
import { FivePartArchitecture } from "../architecture/FivePartArchitecture"
import { VenueCard, venueChoices } from "../architecture/VenueChoice"
import { HIGH_SPEED_PRESET_ID, SHIPPED_VENUES } from "../architecture/shippedVenues"
import { TerminalList } from "../panels/TerminalList"
import { confidenceBoundary } from "../shared/ConfidenceBadge"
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
import "../../pages/twin/subpages.css"
import type { StageMode } from "../workbench/WorkbenchStage"
import type { PlanView } from "../viewport2d/projection"
import { WORKSPACE_PART_TITLE } from "./workspaceRoutes"
import type { WorkspacePart } from "./workspaceRoutes"
import { WORKSPACE_PART_PATH } from "./workspaceRoutes"
import { TwinWorkspaceFrame } from "./TwinWorkspaceFrame"
import type { WorkspaceTab } from "./TwinWorkspaceFrame"
import { WorkspaceDrawer } from "./WorkspaceDrawer"
import { WorkspaceStage, ViewControls } from "./WorkspaceStage"
import { useHostLoad } from "./useHostLoad"
import { scriptedSceneOf } from "./scriptedScene"
import { withQuery } from "../architecture/twinRoutes"
import { TWIN_WORKBENCH_PATH, TWIN_PLAYBACK_PATH } from "../architecture/twinRoutes"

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

export interface VenueModeProps {
  /** The place to open, named in the address; the first of the platform's own when none is. */
  readonly venueId: string | null
  /** The page the workspace gathered whose sheet is open; none for the opening view itself. */
  readonly sheet: SheetPart | null
  /** The address asked for a playback and named no run: the opening view says how to name one. */
  readonly playbackAsked: boolean
}

/** The opening view of the workspace: a place and what it offers. */
export function VenueMode({ venueId, sheet, playbackAsked }: VenueModeProps): ReactElement {
  const client = useGatewayClient()
  const navigate = useNavigate()
  const { t } = useTerminology()
  const host = useHostLoad(client)
  const [tab, setTab] = useState<WorkspaceTab>("overview")
  const [architecture, setArchitecture] = useState<ArchitectureView>("parts")

  // The places: the platform's own first, in the order the owner chose, and the user's own after them.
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
  const choices = venueChoices(stored)
  // The place the address names, else the first of the platform's own: the Binjiang park.
  const chosenId = venueId ?? (choices[0]?.venueId ?? SHIPPED_VENUES[0]?.venueId ?? "campus-binjiang")
  const chosen = choices.find((choice) => choice.venueId === chosenId) ?? null

  // The place's document, its scenes and the cast of its first scene.
  const [venue, setVenue] = useState<TwinVenueJson | null>(null)
  const [venueFailure, setVenueFailure] = useState<unknown>(null)
  const [scenes, setScenes] = useState<readonly TwinSceneBundleSummaryJson[] | null>(null)
  const [scenesFailure, setScenesFailure] = useState<unknown>(null)
  const [bundle, setBundle] = useState<TwinSceneBundleJson | null>(null)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let current = true
    setVenue(null)
    setBundle(null)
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
            setBundle(read.bundle)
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
  const draft = useMemo(() => (bundle !== null && venue !== null ? initialDraft(bundle, venue) : null), [bundle, venue])
  const scripted = useMemo(() => (bundle !== null && venue !== null ? scriptedSceneOf(bundle, venue) : null), [bundle, venue])
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [mode, setMode] = useState<StageMode>(() => (canDraw3D() ? "3d" : "plan"))
  const [planView, setPlanView] = useState<PlanView | null>(null)
  const camera = useCameraControls(selectedNodeId)
  const castMeta: PlaybackMetaJson | null = scripted === null
    ? null
    : {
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
  // No run is on screen, so no station serves a terminal yet and no access line is drawn: the
  // lines, and which way their traffic runs, are the run's to say when one is opened. The
  // scenario's links are known from its document, and tell a station no terminal is linked to.
  const links = useMemo(() => linksOf(draft?.scenario.logical_links), [draft?.scenario.logical_links])
  const scene = useMemo(
    () => buildTwinScene({ venue, meta: castMeta, frame: null, selectedNodeId, links }),
    [venue, castMeta, selectedNodeId, links],
  )
  const locate = (nodeId: string): void => {
    setSelectedNodeId(nodeId)
    camera.locate(nodeId)
  }

  const openScene = (bundleId: string): void => void navigate(withQuery(TWIN_WORKBENCH_PATH, { bundle_id: bundleId }))
  const closeSheet = (): void => void navigate(WORKSPACE_PART_PATH.overview)
  const openSheet = (part: WorkspacePart): void => void navigate(WORKSPACE_PART_PATH[part])

  // A Base Station carries a cell of its own, on the ground one of role GATEWAY or RELAY (the
  // glossary): the park's five stations are relays. A station no terminal is linked to is a core
  // gateway, drawn and named apart from the stations and counted with neither.
  const coreIds = new Set(scene.nodes.filter((node) => node.kind === "core").map((node) => node.id))
  const isStation = (node: PlaybackNodeInfoJson): boolean => (node.role === "gateway" || node.role === "relay") && !coreIds.has(node.node_id)
  const stations = scripted?.cast.filter(isStation) ?? []
  const cores = scripted?.cast.filter((node) => coreIds.has(node.node_id)) ?? []
  const support = scripted?.cast.filter((node) => node.role !== "gateway" && node.role !== "relay" && node.role !== "terminal") ?? []
  const terminals = scripted?.cast.filter((node) => node.role === "terminal") ?? []
  const sceneName = bundle?.name ?? null
  const placeName = venue?.name ?? chosen?.name ?? chosenId
  // What the scene on screen simplifies, read from what is drawn: the place, the scene, what each
  // gives the picture, and what is left out — no run has been made, so nothing on it was computed.
  const simplification = venueFailure !== null ? (
    <>
      <StatusTag tone="error">没有读到</StatusTag>
      <span>{placeName}没有读到：画面上没有场景，也没有任何数字。</span>
    </>
  ) : venue === null ? (
    <>
      <StatusTag tone="processing">正在读取</StatusTag>
      <span>正在读取{placeName}的几何与场景…</span>
    </>
  ) : (
    <>
      <StatusTag tone="neutral">未运行</StatusTag>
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

  const counts = { overview: undefined, stations: stations.length, terminals: terminals.length, experiments: scenes?.length, data: undefined }
  const numbers = (
    <StatGrid className="md:grid-cols-2">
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
  /** The place chosen in the bar: another place opens the opening view on it; the corridor opens its own part. */
  const choosePlace = (next: string): void =>
    void navigate(next === HIGH_SPEED_PRESET_ID ? WORKSPACE_PART_PATH["high-speed"] : withQuery(WORKSPACE_PART_PATH.overview, { venue: next }))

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
      content: "画面上没有引擎计算的结果。打开并计算后，数字由引擎给出，其置信级别写在场景说明里。",
    },
  ]

  const panels = {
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
        <Panel label="架构">
          <RadioChoice legend="架构视图" name="workspace-architecture-view" value={architecture} options={ARCHITECTURE_VIEWS} onChange={setArchitecture} />
          {architecture === "parts" ? <FivePartArchitecture /> : <FiveLayerImplementation />}
        </Panel>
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
        <Panel label={t("Base Station")} description="场景脚本里的基站。打开并计算后，这里读出它们每一窗口的状态与负载。">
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
      <Panel label={t("Terminal Node")} description="场景脚本里的终端。打开并计算后，这里读出仿真引擎给出的每一窗口的接收质量与业务统计。">
        <TerminalList
          nodes={terminals}
          samples={new Map()}
          selectedNodeId={selectedNodeId}
          onSelect={setSelectedNodeId}
          onLocate={locate}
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

  const timeline = (
    <p className="text-xs leading-5 text-muted-foreground">
      {draft === null
        ? "打开一个场景并计算后，它的脚本在这里按轨道展开，播放头随之移动。"
        : `这个场景的脚本有 ${draft.timeline.length} 个定时动作。打开并计算后，时间轴在这里回放，点击一个动作可把播放头移到它的时刻。`}
    </p>
  )

  const sheetContent = sheet === null ? undefined : sheetOf(sheet)

  return (
    <TwinWorkspaceFrame
      status={{
        part: sheet === null ? undefined : WORKSPACE_PART_TITLE[sheet],
        venue: { choices: choices.map((choice) => ({ id: choice.venueId, label: choice.name })), chosen: chosenId, onChoose: choosePlace },
        scene: sceneName,
        run: null,
        simTimeS: null,
        durationS: null,
        playing: null,
        engine: null,
        host,
        simplification,
      }}
      stage={venue === null ? undefined : (
        <WorkspaceStage
          scene={scene}
          selectedNodeId={selectedNodeId}
          onSelect={setSelectedNodeId}
          camera={camera}
          mode={mode}
          basemapUri={venue?.coordinate_system.basemap_uri ?? null}
          planView={planView}
          onViewChange={setPlanView}
        />
      )}
      viewControls={<ViewControls mode={mode} onModeChange={setMode} camera={camera} />}
      numbers={numbers}
      tab={tab}
      onTabChange={setTab}
      counts={counts}
      panels={panels}
      timeline={{ title: "实验时间轴", children: timeline }}
      drawer={sheetContent}
    />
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
