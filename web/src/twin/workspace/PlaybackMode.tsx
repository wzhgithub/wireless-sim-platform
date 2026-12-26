/**
 * The playback of a run as a mode of the Twin Workspace (features 1–18, 21, 28–29, 34–35,
 * 40–45, 56, 63–70, 73 and 75): the place the run was made in, filling the window of the one
 * screen and drawn in three dimensions or as a plan, with the playhead moved along the run a
 * window at a time; and in the panel docked at the right what the run measured in the window at
 * the playhead — every station with its load, every terminal of a run of a thousand, the handovers
 * as they happen — with the curves of the run and its events as a drawer over the scene.
 *
 * The mode opens on a run named in the workspace's address (`?run_id=…`). It reads the run a page
 * of fifty windows at a time, never whole, and a node's slots and packets only when a person
 * drills into that node. Its keys work it wherever the person is not typing. Every number says
 * where it comes from and how far it may be trusted, and so does every file the mode exports.
 */

import { useEffect, useMemo, useRef, useState } from "react"
import type { ReactElement } from "react"
import { useNavigate } from "react-router-dom"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice } from "../../results/RequestStates"
import { HintBar } from "../shared/HintBar"
import { DescriptionList, Panel, StatCard, StatGrid } from "../../ui/kit"
import type { DescriptionItem } from "../../ui/kit"
import { formatCount, formatDb, formatRatio } from "../../results/metrics"
import { fetchTwinRunManifest, fetchTwinVenue } from "../api/twinClient"
import type { TwinRunManifestJson, TwinVenueJson } from "../api/types"
import { ConfidenceBadge, confidenceLevelOf } from "../shared/ConfidenceBadge"
import { ExportButton } from "../shared/ExportButton"
import type { ExportRow } from "../shared/ExportButton"
import { LegendColorbar } from "../shared/LegendColorbar"
import { StatusPill } from "../shared/StatusPill"
import { siteLockedRefusal, useToasts } from "../shared/ToastStack"
import { buildTwinScene } from "../shared/twinScene"
import { useTerminology } from "../terminology/TerminologyProvider"
import { HandoverEventFeed } from "../panels/HandoverEventFeed"
import { NodeDetailPanel } from "../panels/NodeDetailPanel"
import { StationInspector } from "../panels/StationInspector"
import { StationTable } from "../panels/StationTable"
import { TerminalInspector } from "../panels/TerminalInspector"
import { TerminalList } from "../panels/TerminalList"
import { TimeSeriesCharts } from "../panels/TimeSeriesCharts"
import { PLAYBACK_KEYS_HINT, PlaybackBar, PlaybackDetails } from "../playback/PlaybackBar"
import { PlaybackOverlay } from "../playback/PlaybackOverlay"
import { usePlaybackController } from "../playback/usePlaybackController"
import { usePlaybackShortcuts } from "../playback/usePlaybackShortcuts"
import { eventMarkerLabel } from "../playback/TimelineScrubber"
import { eventKindWord } from "../playback/eventKinds"
import { useCameraControls } from "../viewport3d/cameraControls"
import { canDraw3D } from "../workbench/WorkbenchStage"
import type { StageMode } from "../workbench/WorkbenchStage"
import type { PlanView } from "../viewport2d/projection"
import { TwinWorkspaceFrame } from "./TwinWorkspaceFrame"
import type { WorkspaceTab } from "./TwinWorkspaceFrame"
import { WorkspaceDrawer } from "./WorkspaceDrawer"
import { WorkspaceStage, ViewControls } from "./WorkspaceStage"
import { useHostLoad } from "./useHostLoad"
import { useVenueChoices } from "./useVenueChoices"
import { WORKSPACE_PART_PATH } from "./workspaceRoutes"
import { withQuery } from "../architecture/twinRoutes"
import "../../pages/twin/twin.css"

/** The columns a window's terminals are exported in, by the names the gateway's contract gives their fields. */
const TERMINAL_EXPORT_COLUMNS = [
  "node_id",
  "terminal_type",
  "serving_node_id",
  "rsrp_dbm",
  "sinr_db",
  "effective_throughput_mbps",
  "queue_depth",
  "lost_packets",
  "retransmissions",
  "mean_latency_ms",
  "occluded",
  "occluding_obstacle_ids",
  "prb_used",
  "handover_count",
] as const

/** How a run names its venue: `venue_id@version`. */
function venueRefParts(venueRef: string): { readonly venueId: string; readonly version: string } | null {
  const at = venueRef.indexOf("@")
  return at < 1 || at === venueRef.length - 1 ? null : { venueId: venueRef.slice(0, at), version: venueRef.slice(at + 1) }
}

export interface PlaybackModeProps {
  /** The run the address names. */
  readonly runId: string
}

/** One run's playback in the workspace, begun again when a person asks to try once more. */
export function PlaybackMode({ runId }: PlaybackModeProps): ReactElement {
  const [attempt, setAttempt] = useState(0)
  return <RunView key={attempt} runId={runId} onRetry={() => setAttempt((tries) => tries + 1)} />
}

interface RunViewProps {
  readonly runId: string
  readonly onRetry: () => void
}


function RunView({ runId, onRetry }: RunViewProps): ReactElement {
  const client = useGatewayClient()
  const { t } = useTerminology()
  const toasts = useToasts()
  const navigate = useNavigate()
  const host = useHostLoad(client)
  const [tab, setTab] = useState<WorkspaceTab>("overview")
  const [curvesOpen, setCurvesOpen] = useState(false)
  const [mode, setMode] = useState<StageMode>(() => (canDraw3D() ? "3d" : "plan"))
  const [planView, setPlanView] = useState<PlanView | null>(null)
  const playback = usePlaybackController(runId)
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [detailOpen, setDetailOpen] = useState(false)
  const [manifest, setManifest] = useState<TwinRunManifestJson | null>(null)
  const [manifestFailure, setManifestFailure] = useState<unknown>(null)
  const [venue, setVenue] = useState<TwinVenueJson | null>(null)
  const [venueFailure, setVenueFailure] = useState<unknown>(null)
  const camera = useCameraControls(selectedNodeId)

  // The playback's controls change with what it shows; what outlives a render reads the latest.
  const latest = useRef(playback)
  latest.current = playback
  const detailIsOpen = useRef(detailOpen)
  detailIsOpen.current = detailOpen

  useEffect(() => {
    let current = true
    fetchTwinRunManifest(client, runId).then(
      (read) => {
        if (!current) {
          return
        }
        setManifest(read)
        setManifestFailure(null)
        // A run names the venue it was made in; the view draws what that venue holds.
        const venueRef = read.venue_ref === null ? null : venueRefParts(read.venue_ref)
        if (venueRef === null) {
          return
        }
        fetchTwinVenue(client, venueRef.venueId, venueRef.version).then(
          (answer) => {
            if (current) {
              setVenue(answer.venue)
              setVenueFailure(null)
            }
          },
          (error: unknown) => {
            if (current) {
              setVenueFailure(error)
            }
          },
        )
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

  // Nothing that belongs to a Live Site is ever changed: a refusal from its boundary is said aloud.
  const playbackError = playback.error
  useEffect(() => {
    const refusal = siteLockedRefusal(playbackError)
    if (refusal !== null) {
      toasts.push(refusal)
    }
  }, [playbackError, toasts])

  // The node chosen is the one whose detail a drill-down reads; with the detail open, it is read at once.
  useEffect(() => {
    latest.current.selectNode(selectedNodeId)
    if (selectedNodeId !== null && detailIsOpen.current) {
      latest.current.openDetail()
    }
  }, [selectedNodeId])

  // The detail shown is of the window at the playhead. Put elsewhere, it is read again; played
  // on from, it is let go, since it is one window's record.
  const frameIndex = playback.frameIndex
  useEffect(() => {
    const shown = latest.current.detail
    if (!detailOpen || shown === null || shown.window_idx === frameIndex) {
      return
    }
    if (latest.current.playing) {
      setDetailOpen(false)
    } else {
      latest.current.openDetail()
    }
  }, [frameIndex, detailOpen])

  usePlaybackShortcuts({
    onTogglePlay: () => latest.current.toggle(),
    onStep: (delta) => latest.current.stepWindow(delta),
    onEscape: () => {
      setSelectedNodeId(null)
      setDetailOpen(false)
      camera.takePreset("overview")
    },
    onCameraKey: (preset) => camera.takePreset(preset),
  })

  const { meta, frame } = playback
  const scene = useMemo(
    () => buildTwinScene({ venue, meta, frame, selectedNodeId }),
    [venue, meta, frame, selectedNodeId],
  )
  // The curves are drawn from the lines of the windows read so far, and drawn again when more are.
  const seriesRevision = playback.seriesRevision
  const series = useMemo(() => latest.current.series(), [seriesRevision])
  const terminalSamples = useMemo(
    () => new Map((frame?.terminals ?? []).map((sample) => [sample.node_id, sample] as const)),
    [frame],
  )
  const chosen = meta?.nodes.find((node) => node.node_id === selectedNodeId) ?? null
  const chosenStation = frame?.stations.find((sample) => sample.node_id === selectedNodeId) ?? null
  const chosenTerminal = selectedNodeId === null ? undefined : terminalSamples.get(selectedNodeId)
  const exportedTerminals: ExportRow[] = (frame?.terminals ?? []).flatMap((sample) => {
    const info = meta?.nodes.find((node) => node.node_id === sample.node_id)
    return info === undefined
      ? []
      : [
          {
            node_id: sample.node_id,
            terminal_type: info.terminal_type,
            serving_node_id: sample.serving_node_id,
            rsrp_dbm: sample.rsrp_dbm,
            sinr_db: sample.sinr_db,
            effective_throughput_mbps: sample.effective_throughput_mbps,
            queue_depth: sample.queue_depth,
            lost_packets: sample.lost_packets,
            retransmissions: sample.retransmissions,
            mean_latency_ms: sample.mean_latency_ms,
            occluded: sample.occluded,
            occluding_obstacle_ids: sample.occluding_obstacle_ids.join(" "),
            prb_used: sample.prb_used,
            handover_count: sample.handover_count,
          },
        ]
  })

  const locate = (nodeId: string): void => {
    setSelectedNodeId(nodeId)
    camera.locate(nodeId)
  }
  const openDetail = (): void => {
    setDetailOpen(true)
    latest.current.openDetail()
  }


  // -- where everything stands in the workspace ------------------------------------------------

  const level = confidenceLevelOf(manifest?.confidence_level ?? "") ?? confidenceLevelOf(meta?.confidence_level ?? "")
  const venueIdOfRun = venue?.venue_id ?? (manifest?.venue_ref === null || manifest?.venue_ref === undefined ? null : venueRefParts(manifest.venue_ref)?.venueId ?? null)
  const places = useVenueChoices(client, venueIdOfRun)
  const placeChoices = venueIdOfRun === null || places.choices.some((choice) => choice.venueId === venueIdOfRun)
    ? places.choices
    : [{ venueId: venueIdOfRun, name: venue?.name ?? venueIdOfRun }, ...places.choices]
  const closeCurves = (): void => setCurvesOpen(false)
  const network = frame?.network ?? null
  const failed = playback.status === "failed"
  const simplification =
    manifest === null && !failed ? (
      <span>正在读取这次运行的清单…</span>
    ) : level === null ? (
      <span>这次运行的置信级别未知（网关给出：{manifest?.confidence_level ?? "—"}）。</span>
    ) : (
      <ConfidenceBadge level={level} source="engine" engineBackend={meta?.engine_backend ?? manifest?.engine_backend} explain />
    )

  const numbers = (
    <StatGrid className="grid-cols-2 md:grid-cols-2">
      <StatCard inline label="发送的包" value={network === null ? "—" : formatCount(network.total_e2e_packets_sent)} className="[&>p:last-child]:text-[22px]" />
      <StatCard inline label="送达的包" value={network === null ? "—" : formatCount(network.total_e2e_packets_delivered)} className="[&>p:last-child]:text-[22px]" />
      <StatCard inline label="送达率" value={network === null ? "—" : formatRatio(network.e2e_delivery_ratio)} className="[&>p:last-child]:text-[22px]" />
      <StatCard inline label="平均 SINR" value={network === null ? "—" : `${formatDb(network.mean_sinr_db)} dB`} className="[&>p:last-child]:text-[22px]" />
    </StatGrid>
  )

  // The way into a node's detail and the stepping through it stand where the detail is read: on the
  // page of the stations and on that of the terminals.
  const details = playback.status === "ready" ? <PlaybackDetails controls={playback} onOpenDetail={selectedNodeId === null ? undefined : openDetail} /> : null
  const detailPanel = detailOpen ? (
    <Panel label="逐时隙明细">
      <NodeDetailPanel
        detail={playback.detail}
        loading={playback.detailLoading}
        windowStartS={playback.frame?.start_s ?? playback.frameIndex * playback.windowS}
        slotsPerWindow={playback.slotsPerWindow}
        slotIndex={playback.slotIndex}
        slotTimeS={playback.slotTimeS}
      />
    </Panel>
  ) : null

  const events = meta?.events ?? []
  const eventKinds = [...new Set(events.map((event) => event.kind))]

  const panels = {
    overview: (
      <>
        {failed && <ErrorNotice error={playback.error} headline="无法读取这次运行的回放：" notFoundMessage="网关中没有这次运行。" onRetry={onRetry} />}
        {manifestFailure !== null && <ErrorNotice error={manifestFailure} headline="无法读取这次运行的清单：" />}
        {venueFailure !== null && <ErrorNotice error={venueFailure} headline="无法读取这次运行所在的场所，视图只画出节点：" />}
        {/* A page of the run the gateway refused: the playhead rests at it until it is read again. */}
        {playback.status === "ready" && playback.error !== null && (
          <ErrorNotice error={playback.error} headline="无法读取这一段的窗口：" onRetry={() => playback.retryPage()} />
        )}
        <RunIdentity manifest={manifest} />
        {playback.status === "ready" && <HintBar label="操作提示">{PLAYBACK_KEYS_HINT}</HintBar>}
        {manifest !== null && playback.status === "ready" && (
          <Panel label="导出" description="导出的文件在每一行都带上这次运行的置信级别与清单摘要。">
            <div className="flex flex-wrap gap-2">
              {(["csv", "json"] as const).map((format) => (
                <ExportButton
                  key={format}
                  label={format === "csv" ? "导出本窗口 CSV" : "导出本窗口 JSON"}
                  filename={`${runId}-window-${String(playback.frameIndex).padStart(6, "0")}-terminals.${format}`}
                  format={format}
                  columns={[...TERMINAL_EXPORT_COLUMNS]}
                  rows={exportedTerminals}
                  provenance={{ manifest }}
                />
              ))}
            </div>
          </Panel>
        )}
      </>
    ),
    stations: (
      <>
        <Panel label={t("Base Station")} description="这一统计窗口内各个基站的状态与负载。">
          <StationTable samples={frame?.stations ?? []} selectedNodeId={selectedNodeId} onSelect={setSelectedNodeId} onLocate={locate} />
          {chosenStation !== null && <StationInspector sample={chosenStation} onLocate={locate} onDrillDown={openDetail} />}
        </Panel>
        {details}
        {detailPanel}
      </>
    ),
    terminals: (
      <>
        <Panel label={t("Terminal Node")} description="搜索编号、类型或服务基站；选择一行选中终端。">
          <TerminalList nodes={meta?.nodes.filter((node) => node.role === "terminal") ?? []} samples={terminalSamples} selectedNodeId={selectedNodeId} onSelect={setSelectedNodeId} onLocate={locate} className="twin-terminal-list" />
          {chosenTerminal !== undefined && chosen !== null && (
            <TerminalInspector sample={chosenTerminal} terminalType={chosen.terminal_type} onLocate={locate} onDrillDown={openDetail} />
          )}
        </Panel>
        {details}
        {detailPanel}
      </>
    ),
    experiments: (
      <>
        <Panel label="这次运行的时间轴" description="运行的时间轴标出的事件，按类别计数；播放头所在窗口里的事件在「数据」页逐条列出。">
          {eventKinds.length === 0 ? (
            <p className="text-sm text-muted-foreground">这次运行的时间轴没有标记事件。</p>
          ) : (
            <ul className="flex flex-col gap-1.5 text-field">
              {eventKinds.map((kind) => (
                <li key={kind} className="flex items-center justify-between gap-3">
                  <span className="text-foreground">{eventKindWord(kind)}</span>
                  <span className="tabular-nums text-muted-foreground">{events.filter((event) => event.kind === kind).length}</span>
                </li>
              ))}
            </ul>
          )}
        </Panel>
        <div className="twin-workspace-ways">
          <button type="button" className="cursor-pointer rounded-control border border-input bg-card px-3 text-xs leading-8 font-medium text-foreground shadow-xs hover:bg-accent" aria-pressed={curvesOpen} onClick={() => setCurvesOpen(true)}>
            随时间的曲线
          </button>
        </div>
      </>
    ),
    data: (
      <>
        <Panel label={t("Cell Handover")}>
          <HandoverEventFeed
            markers={meta?.events ?? []}
            inWindow={frame?.handovers ?? []}
            simTimeS={playback.simTimeS}
            onJump={(timeS, nodeId) => {
              playback.seek(timeS)
              setSelectedNodeId(nodeId)
            }}
          />
        </Panel>
        <div className="twin-workspace-ways">
          <button type="button" className="cursor-pointer rounded-control border border-input bg-card px-3 text-xs leading-8 font-medium text-foreground shadow-xs hover:bg-accent" aria-pressed={curvesOpen} onClick={() => setCurvesOpen(true)}>
            随时间的曲线
          </button>
          <button type="button" className="cursor-pointer rounded-control border border-input bg-card px-3 text-xs leading-8 font-medium text-foreground shadow-xs hover:bg-accent" onClick={() => void navigate(WORKSPACE_PART_PATH.datacenter)}>
            运行数据中心
          </button>
        </div>
      </>
    ),
  }

  const durationS = playback.durationS
  const timeline = (
    <div role="group" aria-label="运行的事件" className="flex min-w-0 flex-col gap-1.5">
      <div className="relative h-6 rounded-md border border-border bg-muted/40">
        {events.map((event, index) => (
          <span
            key={`${event.kind}-${index}`}
            aria-hidden="true"
            title={eventMarkerLabel(event)}
            className="absolute top-1.5 h-3 w-1 -translate-x-1/2 rounded-full bg-[var(--info)]"
            style={{ left: `${durationS > 0 ? (event.sim_time_s / durationS) * 100 : 0}%` }}
          />
        ))}
        <span data-playhead-at={playback.simTimeS} aria-hidden="true" className="absolute top-[-0.25rem] h-7 w-0.5 rounded-full bg-[var(--ring)]" style={{ left: `${durationS > 0 ? Math.min(100, (playback.simTimeS / durationS) * 100) : 0}%` }} />
      </div>
      <p className="text-xs leading-5 text-muted-foreground">
        0 s — {durationS.toFixed(1)} s；播放头在 {playback.simTimeS.toFixed(1)} s，每个窗口 {Math.round(playback.windowS * 1000)} ms
        {meta !== null ? `，共 ${meta.frame_count} 个窗口` : ""}。事件 {events.length} 个，随时间的曲线从「数据」页打开。
      </p>
    </div>
  )

  return (
    <TwinWorkspaceFrame
      status={{
        part: "运行回放",
        venue: {
          choices: placeChoices.map((choice) => ({ id: choice.venueId, label: choice.name })),
          chosen: venueIdOfRun,
          onChoose: (next) => void navigate(withQuery(WORKSPACE_PART_PATH.overview, { venue: next })),
        },
        scene: manifest?.scenario_id ?? meta?.scenario_id ?? null,
        run: runId,
        simTimeS: playback.status === "loading" && meta === null ? null : playback.simTimeS,
        durationS: meta === null ? null : durationS,
        playing: playback.playing,
        engine: (meta?.engine_backend ?? manifest?.engine_backend) === undefined ? null : (meta?.engine_backend ?? manifest?.engine_backend) === "python_ref" ? "Python 引擎" : "ns-3 + 5G-LENA 引擎",
        host,
        simplification,
      }}
      stage={meta === null && venue === null ? undefined : (
        <WorkspaceStage
          scene={scene}
          selectedNodeId={selectedNodeId}
          onSelect={setSelectedNodeId}
          camera={camera}
          mode={mode}
          basemapUri={venue?.coordinate_system.basemap_uri ?? null}
          planView={planView}
          onViewChange={setPlanView}
          overlay={
            failed ? (
              <div className="absolute inset-0 z-10 flex items-center justify-center bg-background/70 p-6">
                <p className="rounded-panel border border-border bg-card px-4 py-3 text-sm text-foreground shadow-card">这次运行没有可回放的内容。</p>
              </div>
            ) : (
              <PlaybackOverlay controls={playback} />
            )
          }
        />
      )}
      viewControls={<ViewControls mode={mode} onModeChange={setMode} camera={camera} />}
      playback={<PlaybackBar controls={playback} compact />}
      numbers={numbers}
      tab={tab}
      onTabChange={setTab}
      counts={{ stations: frame?.stations.length ?? meta?.nodes.filter((node) => node.role === "gateway").length, terminals: meta?.nodes.filter((node) => node.role === "terminal").length, experiments: events.length }}
      panels={panels}
      timeline={{ title: "运行的时间轴", children: timeline }}
      drawer={
        curvesOpen && manifest !== null ? (
          <WorkspaceDrawer title="随时间的曲线" onClose={closeCurves} size="wide">
            <Panel label="随时间的曲线" description="全网与所选节点在各统计窗口的读数，与播放头同步。">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <LegendColorbar scale="confidence" />
                <LegendColorbar scale="sinr" className="w-56" />
              </div>
              <TimeSeriesCharts points={series} meta={meta} simTimeS={playback.simTimeS} nodeId={selectedNodeId} onSeek={(timeS) => playback.seek(timeS)} />
            </Panel>
            <ExportButton
              label="导出全程曲线 CSV"
              filename={`${runId}-series.csv`}
              format="csv"
              columns={["start_s", "mean_sinr_db"]}
              rows={series.map((point) => ({ start_s: point.startS, mean_sinr_db: point.meanSinrDb }))}
              provenance={{ manifest }}
            />
          </WorkspaceDrawer>
        ) : undefined
      }
    />
  )
}

/** What names the run, and says how far its numbers may be trusted (features 3 and 4). */
function RunIdentity({ manifest }: { readonly manifest: TwinRunManifestJson | null }): ReactElement {
  const { t } = useTerminology()
  const level = manifest === null ? null : confidenceLevelOf(manifest.confidence_level)
  const items: DescriptionItem[] =
    manifest === null
      ? [{ label: t("Run"), content: "正在读取…" }]
      : [
          { label: t("Run"), content: <span className="font-mono text-sm">{manifest.run_id}</span> },
          { label: "场景", content: manifest.scenario_id },
          { label: t("base_seed"), content: String(manifest.base_seed) },
          {
            label: t("Twin Venue"),
            content:
              manifest.venue_ref === null ? (
                "未关联孪生场所"
              ) : (
                <span className="font-mono text-sm">{manifest.venue_ref}</span>
              ),
          },
          { label: "运行状态", content: <StatusPill status={manifest.runner_state} /> },
          {
            label: "数据来源与适用范围",
            content:
              level === null ? (
                `置信级别未知（网关给出：${manifest.confidence_level}）`
              ) : (
                <ConfidenceBadge level={level} engineBackend={manifest.engine_backend} explain />
              ),
          },
        ]
  return (
    <Panel label="运行标识" description="这次运行是哪一次，用什么种子，在哪个场所，以及它的数字可以信到哪里。">
      <DescriptionList items={items} />
    </Panel>
  )
}
