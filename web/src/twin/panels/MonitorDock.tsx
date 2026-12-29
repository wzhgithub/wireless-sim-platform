/**
 * The monitor of the scene: the right-hand column of the Twin Workspace, as the reference page 课题四
 * draws its own — one column of sections, each holding what the scene and the run on screen have to
 * show (the record's Q4 and Q5).
 *
 * What is shown is read from what is on screen, and from nothing else — never from which place the
 * scene was made in:
 *
 * - the station the scene sets out, and the two rates it carried in the window on screen;
 * - the curves of the run over its time, where windows of it are on screen, with its events marked;
 * - how each station's Physical Resource Blocks were divided, where the run measured it or the
 *   scene's stations schedule them;
 * - a row for each terminal the scene sets out, with the rate it carried;
 * - the scheduling policy the scene's stations advertise, where they schedule by a named order.
 *
 * A section that has nothing to show is not drawn at all. While no run of the scene is on screen
 * the scene is the preview of its script: every number of the radio reads a dash, and the monitor
 * says so in the words every preview is shown under (`SCRIPT_PREVIEW_LABEL`). No number is ever
 * made up for a scene that has not been run.
 */

import { ArrowUp, RadioTower } from "lucide-react"
import { useMemo } from "react"
import type { ReactElement, ReactNode } from "react"
import { SegmentedControl } from "../../ui/kit"
import { cn } from "../../lib/utils"
import type { PlaybackFrameJson, PlaybackNodeInfoJson, StationWindowSampleJson, TerminalWindowSampleJson } from "../api/types"
import type { PlaybackController } from "../playback/usePlaybackController"
import { SCRIPT_PREVIEW_LABEL } from "../shared/scriptPreviewMotion"
import { schedulerWord } from "../workspace/scenePolicy"
import type { ScenePolicy } from "../workspace/scenePolicy"
import { PrbLoadBar } from "./PrbLoadBar"
import type { PrbShare } from "./PrbLoadBar"
import { TerminalList } from "./TerminalList"
import { TimeSeriesCharts } from "./TimeSeriesCharts"

/** How many terminals have a share of their own in a station's bar; the rest of them are shown together, in the grey after them. */
const MOST_NAMED_SHARES = 4

export interface MonitorDockProps {
  /** The playback of the run on screen; null while the scene is the preview of its script. */
  readonly playback: PlaybackController | null
  /** The stations and terminals on screen, as the scene's script or the run's cast lists them. */
  readonly cast: readonly PlaybackNodeInfoJson[]
  /**
   * Whether the scene on screen is the preview of its script, no run of it having been made — as
   * the opening view shows a place before its first run. The monitor then says so, in the words every
   * preview is shown under. Where it is false, a dash only says that no window of a run is on screen.
   */
  readonly preview?: boolean
  /** What is becoming of the run the engine is making of the scene, said while no run is on screen. */
  readonly waiting?: ReactNode
  readonly selectedNodeId: string | null
  readonly onSelect: (nodeId: string) => void
  readonly onLocate: (nodeId: string) => void
  /** Takes the view along after a terminal that moves. */
  readonly onFollow?: (nodeId: string) => void
  /** The scheduling policy the scene's stations advertise; null where the scene has no order to choose. */
  readonly policy: ScenePolicy | null
  /** Asks for the scene under another of its schedulers; null where the choice cannot be made now. */
  readonly onPolicy?: ((scheduler: string) => void) | null
  /** Whether another run of the scene is being computed, so that the policy is not chosen twice at once. */
  readonly computing?: boolean
  readonly className?: string
}

/** Whether a node of the cast is a station: a cell of its own, on the ground of role GATEWAY or RELAY. */
const isStation = (node: PlaybackNodeInfoJson): boolean => node.role === "gateway" || node.role === "relay"

/** The rates the stations on screen carried together over a window. */
interface Rates {
  readonly uplinkMbps: number
  readonly downlinkMbps: number
  readonly attached: number
}

/** What the stations carried between them in a window; one station's alone where one is chosen. */
function ratesIn(frame: PlaybackFrameJson, selectedNodeId: string | null): Rates | null {
  const chosen = selectedNodeId === null ? undefined : frame.stations.find((station) => station.node_id === selectedNodeId)
  if (chosen !== undefined) {
    return { uplinkMbps: chosen.uplink_throughput_mbps, downlinkMbps: chosen.downlink_throughput_mbps, attached: chosen.attached_terminals }
  }
  const carried = frame.stations.reduce<Rates>(
    (sum, station) => ({ uplinkMbps: sum.uplinkMbps + station.uplink_throughput_mbps, downlinkMbps: sum.downlinkMbps + station.downlink_throughput_mbps, attached: sum.attached + station.attached_terminals }),
    { uplinkMbps: 0, downlinkMbps: 0, attached: 0 },
  )
  return frame.stations.length === 0 ? null : carried
}

/** How a station's blocks in use were divided among the terminals it served in a window: each terminal's share of the whole bar. */
function sharesIn(station: StationWindowSampleJson, terminals: readonly TerminalWindowSampleJson[]): readonly PrbShare[] {
  // The blocks the station granted or scheduled in the window went to the terminals it serves; each
  // one's share of the bar is its share of those blocks, taken out of the share of the bar in use.
  const given = terminals.filter((terminal) => terminal.serving_node_id === station.node_id && terminal.prb_used > 0)
  const used = given.reduce((sum, terminal) => sum + terminal.prb_used, 0)
  if (used === 0) {
    return []
  }
  const named = given.slice(0, MOST_NAMED_SHARES).map((terminal, slot) => ({ label: terminal.node_id, value: (station.prb_utilization * terminal.prb_used) / used, slot }))
  const rest = given.slice(MOST_NAMED_SHARES)
  if (rest.length === 0) {
    return named
  }
  const restBlocks = rest.reduce((sum, terminal) => sum + terminal.prb_used, 0)
  return [...named, { label: `其他 ${rest.length} 个终端`, value: (station.prb_utilization * restBlocks) / used, slot: MOST_NAMED_SHARES }]
}

/** One of the two rates a station leads with: its name, the number large and its unit, on the tint of its direction. */
function RateCard({ direction, name, note, mbps, icon }: { readonly direction: "uplink" | "downlink"; readonly name: string; readonly note: ReactNode; readonly mbps: number | null; readonly icon: ReactNode }): ReactElement {
  return (
    <div className="twin-monitor-rate" data-direction={direction}>
      <span className="name">
        {icon}
        {name}
      </span>
      <span className="value">
        <b>{mbps === null ? "—" : mbps.toFixed(2)}</b>
        {mbps !== null && " "}
        {mbps !== null && <em>Mbit/s</em>}
      </span>
      <small>{note}</small>
    </div>
  )
}

/** The monitor of the scene: one column of sections, each holding what the scene and the run on screen have to show. */
export function MonitorDock({ playback, cast, preview = false, waiting, selectedNodeId, onSelect, onLocate, onFollow, policy, onPolicy, computing = false, className }: MonitorDockProps): ReactElement {
  // Only a window of the run that is on screen carries numbers of the radio; anything else is the preview.
  const frame = playback !== null && playback.status === "ready" ? playback.frame : null
  const stations = cast.filter(isStation)
  const terminals = cast.filter((node) => node.role === "terminal")
  const rates = frame === null ? null : ratesIn(frame, selectedNodeId)
  const chosenStation = selectedNodeId !== null && stations.some((station) => station.node_id === selectedNodeId) ? selectedNodeId : null
  const samples = useMemo(() => new Map((frame?.terminals ?? []).map((sample) => [sample.node_id, sample] as const)), [frame])
  // The series of the run is read as it stands whenever another window has been read.
  const seriesRevision = playback?.seriesRevision ?? 0
  const series = useMemo(() => playback?.series() ?? [], [playback, seriesRevision])

  // How the blocks were divided: as the run measured it where a window is on screen, and — where the
  // scene's stations schedule them — as the empty bars of a preview otherwise.
  const measured = frame?.stations ?? []
  const prbStations = frame !== null ? measured : policy === null ? [] : stations.map((station) => ({ node_id: station.node_id }))
  const prbRows = prbStations.map((station) => {
    const sample = measured.find((candidate) => candidate.node_id === station.node_id)
    return { nodeId: station.node_id, utilization: sample?.prb_utilization ?? null, shares: sample === undefined ? [] : sharesIn(sample, frame?.terminals ?? []) }
  })
  // How many terminals the stations serve: as the run measured it where a window is on screen, and
  // as the script sets them out before any run — no station serves a terminal until a run says which.
  const counted = frame === null ? stations : measured
  const attached = frame === null ? terminals.length : measured.reduce((sum, station) => sum + station.attached_terminals, 0)
  // What stands where a number of the radio would be and none is on screen.
  const uncomputed = preview ? SCRIPT_PREVIEW_LABEL : "—"

  const stationWord =
    counted.length === 0
      ? "尚未读到基站"
      : counted.length === 1 && stations.length === 1
      ? `${stations[0]?.node_id ?? ""} · ${String(attached)} 个终端`
      : `${String(counted.length)} 座基站 · ${String(attached)} 个终端${frame === null ? "" : "接入"}`

  return (
    <div role="region" aria-label="监测" className={cn("twin-monitor", className)}>
      <section className="twin-monitor-section" aria-label="基站运行状态">
        <div className="twin-monitor-head">
          <h2>
            <RadioTower aria-hidden="true" />
            基站运行状态
          </h2>
          <span className="twin-monitor-station">
            <span data-mark aria-hidden="true" />
            {stationWord}
          </span>
        </div>
        <div className="twin-monitor-rates">
          <RateCard direction="uplink" name="上行吞吐量" icon={<ArrowUp aria-hidden="true" />} mbps={rates === null ? null : rates.uplinkMbps} note={rates === null ? uncomputed : chosenStation === null ? "各基站合计" : "这座基站的"} />
          <RateCard direction="downlink" name="下行吞吐量" icon={<ArrowUp aria-hidden="true" />} mbps={rates === null ? null : rates.downlinkMbps} note={rates === null ? uncomputed : `接入 ${String(rates.attached)} 个终端`} />
        </div>
        {waiting !== undefined && frame === null && <div className="twin-monitor-preview">{waiting}</div>}
        {frame !== null && series.length > 0 && playback !== null && (
          <>
            {/* What the curves hold follows what is chosen: a station's traffic and load, a terminal's own measures, or the network's alone. */}
            <div className="twin-monitor-chart-title">
              <span>
                {chosenStation !== null ? `${chosenStation} 的吞吐与负载` : selectedNodeId !== null ? "全网与所选终端随时间的读数" : "全网平均 SINR 随时间"}
              </span>
              <span>事件已标出，点击可跳转</span>
            </div>
            <TimeSeriesCharts compact points={series} meta={playback.meta} simTimeS={playback.simTimeS} nodeId={selectedNodeId} onSeek={(timeS) => playback.seek(timeS)} />
          </>
        )}
      </section>

      {prbRows.length > 0 && (
        <section className="twin-monitor-section" aria-label="PRB 分配">
          <div className="twin-monitor-head">
            <h3>PRB 分配</h3>
            <span className="twin-monitor-aside">{frame === null ? uncomputed : "当前窗口 · 右侧为利用率"}</span>
          </div>
          {prbRows.map((row) => (
            <div key={row.nodeId} className="twin-monitor-prb-row">
              <span className="name" title={row.nodeId}>
                {row.nodeId}
              </span>
              <PrbLoadBar className="twin-prb-stack" stacked utilization={row.utilization} shares={row.shares} label={`${row.nodeId} 的 PRB 分配`} />
            </div>
          ))}
        </section>
      )}

      {terminals.length > 0 && (
        <section className="twin-monitor-section" aria-label="终端业务">
          <div className="twin-monitor-head">
            <h3>终端业务</h3>
            <span className="twin-monitor-aside">有效速率 · Mbit/s · {terminals.length.toLocaleString("en-US")} 个终端</span>
          </div>
          <TerminalList nodes={terminals} samples={samples} selectedNodeId={selectedNodeId} onSelect={onSelect} onLocate={onLocate} measure="rate" onFollow={onFollow} label="监测的终端" summary={false} className="twin-monitor-terminals" />
        </section>
      )}

      {policy !== null && policy.choices.length > 1 && (
        <section className="twin-monitor-section" aria-label="调度策略">
          <div className="twin-monitor-head">
            <h3>调度策略</h3>
            <span className="twin-monitor-aside">{policy.lockedNodeIds.length > 0 ? `现场（Live Site）的 ${String(policy.lockedNodeIds.length)} 座基站保持原策略` : "由基站调度"}</span>
          </div>
          <SegmentedControl
            label="调度策略"
            className="twin-monitor-policy"
            value={policy.current}
            options={[policy.current, ...policy.choices.filter((scheduler) => scheduler !== policy.current)].map((scheduler) => ({ value: scheduler, label: schedulerWord(scheduler) }))}
            onChange={(scheduler) => onPolicy?.(scheduler)}
            disabled={computing || onPolicy === undefined || onPolicy === null}
          />
        </section>
      )}
    </div>
  )
}
