/**
 * The playback of a run (features 1–18, 21, 28–29, 34–35, 40–45, 56, 63–70, 73 and 75): the
 * place the run was made in, drawn in three dimensions or as a plan, with the playhead moved
 * along the run a window at a time; and beside it what the run measured in the window at the
 * playhead — every station with its load, every terminal of a run of a thousand, the handovers
 * as they happen, and the curves of the run with its events marked.
 *
 * The page opens on a run named in its address (`?run_id=…`). It reads the run a page of fifty
 * windows at a time, never whole, and a node's slots and packets only when a person drills into
 * that node. Its keys work it wherever the person is not typing. Every number says where it
 * comes from and how far it may be trusted, and so does every file the page exports.
 */

import { useEffect, useMemo, useRef, useState } from "react"
import type { ReactElement } from "react"
import { useSearchParams } from "react-router-dom"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { DescriptionList, EmptyState, PageHeader, Panel } from "../../ui/kit"
import type { DescriptionItem } from "../../ui/kit"
import { fetchTwinRunManifest, fetchTwinVenue } from "../../twin/api/twinClient"
import type { TwinRunManifestJson, TwinVenueJson } from "../../twin/api/types"
import { CollapsibleSection } from "../../twin/shared/CollapsibleSection"
import { ConfidenceBadge, confidenceLevelOf } from "../../twin/shared/ConfidenceBadge"
import { ExportButton } from "../../twin/shared/ExportButton"
import type { ExportRow } from "../../twin/shared/ExportButton"
import { HintBar } from "../../twin/shared/HintBar"
import { LegendColorbar } from "../../twin/shared/LegendColorbar"
import { StatusPill } from "../../twin/shared/StatusPill"
import { SubNavAnchors } from "../../twin/shared/SubNavAnchors"
import { ToastStack, siteLockedRefusal, useToasts } from "../../twin/shared/ToastStack"
import { TwinPageProviders } from "../../twin/shared/TwinPageProviders"
import { buildTwinScene } from "../../twin/shared/twinScene"
import { HandoverEventFeed } from "../../twin/panels/HandoverEventFeed"
import { NodeDetailPanel } from "../../twin/panels/NodeDetailPanel"
import { StationInspector } from "../../twin/panels/StationInspector"
import { StationTable } from "../../twin/panels/StationTable"
import { TerminalInspector } from "../../twin/panels/TerminalInspector"
import { TerminalList } from "../../twin/panels/TerminalList"
import { TimeSeriesCharts } from "../../twin/panels/TimeSeriesCharts"
import { PLAYBACK_KEYS_HINT, PlaybackBar } from "../../twin/playback/PlaybackBar"
import { PlaybackOverlay } from "../../twin/playback/PlaybackOverlay"
import { usePlaybackController } from "../../twin/playback/usePlaybackController"
import { usePlaybackShortcuts } from "../../twin/playback/usePlaybackShortcuts"
import { useCameraControls } from "../../twin/viewport3d/cameraControls"
import { Viewport3D } from "../../twin/viewport3d/Viewport3D"
import { TerminologySwitcher } from "../../twin/terminology/TerminologySwitcher"
import { useTerminology } from "../../twin/terminology/TerminologyProvider"
import "./twin.css"

/** Where a run's id is read from in the page's address. */
const RUN_ID_PARAMETER = "run_id"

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

/** The playback of a run: the page names one in its address. */
export function TwinPlaybackPage(): ReactElement {
  const [searchParams] = useSearchParams()
  const runId = (searchParams.get(RUN_ID_PARAMETER) ?? "").trim()
  return (
    <TwinPageProviders>
      <div className="twin-page">
        <PageHeader
          title="孪生回放"
          description="把一次运行按窗口回放：在场所里看节点移动与切换，在面板里读这一窗口的测量与业务。"
          extra={<TerminologySwitcher className="w-56" />}
        />
        {runId === "" ? (
          <Panel label="打开一次运行">
            <EmptyState
              title="地址中没有给出要回放的运行。"
              hint="从运行详情页打开回放，或在地址中以 run_id 给出要回放的运行，例如 /twin/playback?run_id=run-1。"
            />
          </Panel>
        ) : (
          <RunPlayback key={runId} runId={runId} />
        )}
      </div>
      <ToastStack />
    </TwinPageProviders>
  )
}

/** One run's playback, begun again when a person asks to try once more. */
function RunPlayback({ runId }: { readonly runId: string }): ReactElement {
  const [attempt, setAttempt] = useState(0)
  return <RunView key={attempt} runId={runId} onRetry={() => setAttempt((tries) => tries + 1)} />
}

interface RunViewProps {
  readonly runId: string
  readonly onRetry: () => void
}

/** The playback of the run, and the panels read beside it. */
function RunView({ runId, onRetry }: RunViewProps): ReactElement {
  const client = useGatewayClient()
  const { t } = useTerminology()
  const toasts = useToasts()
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

  if (playback.status === "failed") {
    return (
      <>
        <ErrorNotice error={playback.error} headline="无法读取这次运行的回放：" notFoundMessage="网关中没有这次运行。" onRetry={onRetry} />
        <RunIdentity manifest={manifest} />
      </>
    )
  }

  return (
    <>
      <RunIdentity manifest={manifest} />
      {manifestFailure !== null && <ErrorNotice error={manifestFailure} headline="无法读取这次运行的清单：" />}
      {/* A page of the run the gateway refused: the playhead rests at it until it is read again. */}
      {playback.status === "ready" && playback.error !== null && (
        <ErrorNotice error={playback.error} headline="无法读取这一段的窗口：" onRetry={() => playback.retryPage()} />
      )}
      <SubNavAnchors
        anchors={[
          { id: "playback-viewport", label: "场景视图" },
          { id: "playback-stations", label: t("Base Station") },
          { id: "playback-terminals", label: t("Terminal Node") },
          { id: "playback-handovers", label: t("Cell Handover") },
          { id: "playback-curves", label: "随时间的曲线" },
        ]}
      />
      {playback.status === "loading" && <LoadingNotice label="正在读取这次运行…" />}
      <div className="twin-playground">
        <div className="flex min-w-0 flex-col gap-4">
          <CollapsibleSection id="playback-viewport" label="场景视图" description="这次运行所在的场所，三维或二维。">
            {venueFailure !== null && (
              <ErrorNotice error={venueFailure} headline="无法读取这次运行所在的场所，视图只画出节点：" />
            )}
            <div className="twin-playground-viewport relative">
              <Viewport3D
                scene={scene}
                selectedNodeId={selectedNodeId}
                onSelect={setSelectedNodeId}
                camera={camera}
                basemapUri={venue?.coordinate_system.basemap_uri ?? null}
                className="h-[28rem]"
              />
              <PlaybackOverlay controls={playback} />
            </div>
            <HintBar>拖动旋转视角，右键拖动平移，滚轮缩放；点击节点查看详情。{PLAYBACK_KEYS_HINT}</HintBar>
          </CollapsibleSection>

          <PlaybackBar controls={playback} onOpenDetail={selectedNodeId === null ? undefined : openDetail} />

          <CollapsibleSection id="playback-curves" label="随时间的曲线" description="全网与所选节点在各统计窗口的读数，与播放头同步。">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <LegendColorbar scale="confidence" />
              <LegendColorbar scale="sinr" className="w-56" />
            </div>
            <TimeSeriesCharts
              points={series}
              meta={meta}
              simTimeS={playback.simTimeS}
              nodeId={selectedNodeId}
              onSeek={(timeS) => playback.seek(timeS)}
            />
            {manifest !== null && (
              <ExportButton
                label="导出全程曲线 CSV"
                filename={`${runId}-series.csv`}
                format="csv"
                columns={["start_s", "mean_sinr_db"]}
                rows={series.map((point) => ({ start_s: point.startS, mean_sinr_db: point.meanSinrDb }))}
                provenance={{ manifest }}
              />
            )}
          </CollapsibleSection>
        </div>

        <div className="twin-playground-side flex min-w-0 flex-col gap-4">
          <CollapsibleSection id="playback-stations" label={t("Base Station")} description="这一统计窗口内各个基站的状态与负载。">
            <StationTable
              samples={frame?.stations ?? []}
              selectedNodeId={selectedNodeId}
              onSelect={setSelectedNodeId}
              onLocate={locate}
            />
            {chosenStation !== null && <StationInspector sample={chosenStation} onLocate={locate} onDrillDown={openDetail} />}
          </CollapsibleSection>

          <CollapsibleSection id="playback-terminals" label={t("Terminal Node")} description="搜索编号、类型或服务基站；选择一行选中终端。">
            <TerminalList
              nodes={meta?.nodes.filter((node) => node.role === "terminal") ?? []}
              samples={terminalSamples}
              selectedNodeId={selectedNodeId}
              onSelect={setSelectedNodeId}
              onLocate={locate}
              className="twin-terminal-list"
            />
            {chosenTerminal !== undefined && chosen !== null && (
              <TerminalInspector sample={chosenTerminal} terminalType={chosen.terminal_type} onLocate={locate} onDrillDown={openDetail} />
            )}
          </CollapsibleSection>

          <CollapsibleSection id="playback-handovers" label={t("Cell Handover")}>
            <HandoverEventFeed
              markers={meta?.events ?? []}
              inWindow={frame?.handovers ?? []}
              simTimeS={playback.simTimeS}
              onJump={(timeS, nodeId) => {
                playback.seek(timeS)
                setSelectedNodeId(nodeId)
              }}
            />
          </CollapsibleSection>

          {detailOpen && (
            <CollapsibleSection id="playback-detail" label="逐时隙明细">
              <NodeDetailPanel
                detail={playback.detail}
                loading={playback.detailLoading}
                windowStartS={playback.frame?.start_s ?? playback.frameIndex * playback.windowS}
                slotsPerWindow={playback.slotsPerWindow}
                slotIndex={playback.slotIndex}
                slotTimeS={playback.slotTimeS}
              />
            </CollapsibleSection>
          )}
        </div>
      </div>

      {manifest !== null && (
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
