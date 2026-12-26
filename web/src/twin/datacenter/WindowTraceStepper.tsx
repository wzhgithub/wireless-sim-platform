/**
 * The protocol trace of a run, stepped through window by window and slot by slot (features 30,
 * 31 and 45): one statistics window at a time, and inside it one slot of a millisecond at a time
 * for a chosen node, with the Physical Resource Blocks the scheduler gave it in that slot.
 *
 * Everything shown is read from the playback's own tiers as a person reaches it: the window's frame
 * when the playhead moves, and a node's slots and packets only when a node is chosen. The engine
 * numbers a slot across the whole run, so the first slot of window 120 is shown as slot 12000.
 *
 * A run on the containerized engine may have kept no record of resource blocks: the bar is then
 * left empty and the page says so, rather than showing an empty bar as if nothing had been scheduled.
 */

import { useEffect, useState } from "react"
import type { ReactElement } from "react"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { Button, DataTable, Input, LabeledField, Panel, SelectBox } from "../../ui/kit"
import { fetchPlaybackDetail, fetchPlaybackFrames } from "../api/twinClient"
import { useTerminology } from "../terminology/TerminologyProvider"
import type { PlaybackDetailResponseJson, PlaybackFrameJson, PlaybackMetaJson, TwinRunManifestJson } from "../api/types"
import { PrbAllocationBar, prbSpansOfSlot } from "../panels/NodeDetailPanel"
import { ExportButton } from "../shared/ExportButton"
import type { ExportRow } from "../shared/ExportButton"
import { formatMeasure } from "./format"
import { EVENT_FILTERS, eventWord, slotNumberOf, slotsPerWindowOf, windowEventsOf } from "./datacenterLogic"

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
  "occluded",
  "prb_used",
] as const

/** A request the gateway refused, as the typed errors leave it. */
type Failure = unknown

export interface WindowTraceStepperProps {
  readonly runId: string
  readonly meta: PlaybackMetaJson | null
  readonly manifest: TwinRunManifestJson | null
  /** The window the playhead is on; the page keeps it, so that a snapshot can put it back. */
  readonly windowIndex: number
  readonly onWindowIndex: (index: number) => void
  /** The node whose slots are stepped through; empty for none. The page keeps it for a snapshot. */
  readonly nodeId: string
  readonly onNodeId: (nodeId: string) => void
}

/** The window the playhead is on, stepped through a slot at a time for a chosen node. */
export function WindowTraceStepper({ runId, meta, manifest, windowIndex, onWindowIndex, nodeId, onNodeId }: WindowTraceStepperProps): ReactElement {
  const client = useGatewayClient()
  const { t } = useTerminology()
  const [frame, setFrame] = useState<PlaybackFrameJson | null>(null)
  const [frameFailure, setFrameFailure] = useState<Failure>(null)
  const [slotIndex, setSlotIndex] = useState(0)
  const [detail, setDetail] = useState<PlaybackDetailResponseJson | null>(null)
  const [detailFailure, setDetailFailure] = useState<Failure>(null)
  const [jump, setJump] = useState("")
  const [eventKind, setEventKind] = useState("")

  const frameCount = meta?.frame_count ?? 0
  const windowMs = meta?.window_ms ?? 100
  const slotsPerWindow = slotsPerWindowOf(windowMs)
  const terminals = (meta?.nodes ?? []).filter((node) => node.role === "terminal")

  // The window is read when the playhead reaches it, and never before.
  useEffect(() => {
    if (runId === "") {
      setFrame(null)
      setFrameFailure(null)
      return
    }
    let current = true
    setFrameFailure(null)
    fetchPlaybackFrames(client, runId, { fromIdx: windowIndex, limit: 1 }).then(
      (page) => {
        if (current) {
          setFrame(page.frames[0] ?? null)
        }
      },
      (error: unknown) => {
        if (current) {
          setFrameFailure(error)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, runId, windowIndex])

  // A node's slots and packets are the heaviest to read, so they are read for one node in one window at a time.
  useEffect(() => {
    setDetail(null)
    setSlotIndex(0)
    if (runId === "" || nodeId === "") {
      return
    }
    let current = true
    setDetailFailure(null)
    fetchPlaybackDetail(client, runId, { windowIdx: windowIndex, nodeId }).then(
      (answer) => {
        if (current) {
          setDetail(answer)
        }
      },
      (error: unknown) => {
        if (current) {
          setDetailFailure(error)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, runId, windowIndex, nodeId])

  const windowStartS = frame?.start_s ?? (windowIndex * windowMs) / 1000
  const slot = detail === null ? null : slotNumberOf(detail, slotIndex, windowStartS, slotsPerWindow)
  const spans = detail === null ? [] : prbSpansOfSlot(detail.prb_allocations, slotIndex, { startS: windowStartS, slotsPerWindow })
  const emptyTrace = detail !== null && detail.prb_allocations.length === 0 && detail.packets.length === 0
  const events = windowEventsOf(meta, frame, detail)
  // With no kind chosen, every event of the window is shown.
  const shownEvents = eventKind === "" ? events : events.filter((event) => event.kind === eventKind)
  const exported: ExportRow[] = (frame?.terminals ?? []).map((sample) => ({
    node_id: sample.node_id,
    terminal_type: terminals.find((node) => node.node_id === sample.node_id)?.terminal_type ?? "",
    serving_node_id: sample.serving_node_id,
    rsrp_dbm: sample.rsrp_dbm,
    sinr_db: sample.sinr_db,
    effective_throughput_mbps: sample.effective_throughput_mbps,
    queue_depth: sample.queue_depth,
    lost_packets: sample.lost_packets,
    retransmissions: sample.retransmissions,
    occluded: sample.occluded,
    prb_used: sample.prb_used,
  }))

  const goTo = (index: number): void => {
    onWindowIndex(Math.min(Math.max(index, 0), Math.max(frameCount - 1, 0)))
  }

  return (
    <Panel
      label="窗口回溯"
      description="一次运行逐窗回看：上一窗、下一窗，或按事件类型筛选；选定终端后按 1 ms 的时隙查看它分到的资源块。"
    >
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" disabled={windowIndex <= 0} onClick={() => goTo(windowIndex - 1)}>
          上一窗
        </Button>
        <span className="min-w-40 text-center text-sm leading-5 tabular-nums text-foreground">
          第 {windowIndex + 1} / {Math.max(frameCount, 1)} 窗
        </span>
        <Button variant="outline" disabled={windowIndex >= frameCount - 1} onClick={() => goTo(windowIndex + 1)}>
          下一窗
        </Button>
        <LabeledField label="窗口序号" className="w-28">
          <Input type="number" inputMode="numeric" min={0} value={jump} placeholder={String(windowIndex)} onChange={(event) => setJump(event.target.value)} />
        </LabeledField>
        <Button
          variant="ghost"
          className="mt-6"
          onClick={() => {
            if (jump.trim() !== "" && Number.isInteger(Number(jump))) {
              goTo(Number(jump))
            }
            setJump("")
          }}
        >
          跳到窗口
        </Button>
        <LabeledField label="事件类型" className="w-44">
          <SelectBox value={eventKind} onChange={(event) => setEventKind(event.target.value)}>
            <option value="">全部事件</option>
            {EVENT_FILTERS.map((filter) => (
              <option key={filter.kind} value={filter.kind}>
                {filter.word}
              </option>
            ))}
          </SelectBox>
        </LabeledField>
      </div>
      <p className="text-sm leading-6 text-muted-foreground">
        {frame === null
          ? "正在读取这一窗口…"
          : `窗口 ${windowIndex}：${formatMeasure(frame.start_s)} s 到 ${formatMeasure(frame.stop_s)} s（${windowMs} ms，${slotsPerWindow} 个时隙）`}
      </p>
      {frameFailure !== null && <ErrorNotice error={frameFailure} headline="无法读取这一窗口：" />}
      {manifest !== null && (
        <div className="flex flex-wrap gap-2">
          {(["csv", "json"] as const).map((format) => (
            <ExportButton
              key={format}
              label={format === "csv" ? "导出本窗口 CSV" : "导出本窗口 JSON"}
              filename={`${runId}-window-${String(windowIndex).padStart(6, "0")}-terminals.${format}`}
              format={format}
              columns={[...TERMINAL_EXPORT_COLUMNS]}
              rows={exported}
              provenance={{ manifest }}
            />
          ))}
        </div>
      )}
      {frame !== null && <FrameSummary frame={frame} />}

      <div className="flex flex-wrap items-end gap-3">
        <LabeledField label={t("Terminal Node")} hint="选定后读取它在这一窗口的逐时隙记录。" className="w-56">
          <SelectBox value={nodeId} onChange={(event) => onNodeId(event.target.value)}>
            <option value="">不选择</option>
            {terminals.map((node) => (
              <option key={node.node_id} value={node.node_id}>
                {node.node_id}
              </option>
            ))}
          </SelectBox>
        </LabeledField>
        <Button variant="outline" disabled={nodeId === "" || slotIndex <= 0} onClick={() => setSlotIndex((slot) => Math.max(0, slot - 1))}>
          上一时隙
        </Button>
        <Button variant="outline" disabled={nodeId === "" || slotIndex >= slotsPerWindow - 1} onClick={() => setSlotIndex((slot) => Math.min(slotsPerWindow - 1, slot + 1))}>
          下一时隙
        </Button>
      </div>
      {nodeId === "" && <p className="text-sm leading-6 text-muted-foreground">选定一个{t("Terminal Node")}后，这里显示它在这个窗口每个 1 ms 时隙分到的资源块。</p>}
      {nodeId !== "" && (
        <div className="flex min-w-0 flex-col gap-2">
          {detailFailure !== null && <ErrorNotice error={detailFailure} headline="无法读取这个终端的逐时隙记录：" />}
          {detail === null && detailFailure === null && <LoadingNotice label="正在读取逐时隙记录…" />}
          <p role="status" aria-label="当前时隙" className="text-sm leading-6 tabular-nums text-foreground">
            {detail !== null ? `窗口 ${windowIndex} · 时隙 ${slot}（窗口内第 ${slotIndex + 1} 个，1 ms）` : `窗口 ${windowIndex} · 窗口内第 ${slotIndex + 1} 个时隙`}
          </p>
          <PrbAllocationBar spans={spans} />
          {detail !== null && emptyTrace && (
            <p className="text-xs leading-5 text-muted-foreground">
              这次运行没有保留这一窗口的资源块分配记录（容器化 ns-3 + 5G-LENA 引擎的运行可能不归档 PRB
              轨迹）；资源分配条留空，时隙仍按仿真时钟编号。
            </p>
          )}
        </div>
      )}

      <div className="flex flex-col gap-2">
        <h3 className="text-sm font-medium text-foreground">窗口内的事件</h3>
        {shownEvents.length === 0 ? (
          <p className="text-sm leading-6 text-muted-foreground">这个窗口里没有这一类事件。</p>
        ) : (
          <DataTable caption="窗口内的事件表" bare columns={["时刻", "类型", "节点", "说明"]} tableClassName="text-xs">
            {shownEvents.map((event, index) => (
              <tr key={`${event.simTimeS}-${index}`}>
                <td className="cell-number">{formatMeasure(event.simTimeS)} s</td>
                <td>{eventWord(event.kind)}</td>
                <td className="font-mono">{event.nodeId ?? "全网"}</td>
                <td className="text-muted-foreground">{event.detail}</td>
              </tr>
            ))}
          </DataTable>
        )}
      </div>
    </Panel>
  )
}

/** What the network measured over the window. */
function FrameSummary({ frame }: { readonly frame: PlaybackFrameJson }): ReactElement {
  const { t } = useTerminology()
  const network = frame.network
  return (
    <dl className="grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-3 lg:grid-cols-6">
      <div>
        <dt className="text-xs text-muted-foreground">平均 SINR</dt>
        <dd className="tabular-nums">{network.mean_sinr_db === null ? "—" : `${formatMeasure(network.mean_sinr_db)} dB`}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">端到端送达率</dt>
        <dd className="tabular-nums">{formatMeasure(network.e2e_delivery_ratio * 100)}%</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">跳传输数</dt>
        <dd className="tabular-nums">{network.total_hop_transmissions}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">{t("Base Station")}</dt>
        <dd className="tabular-nums">{frame.stations.length}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">{t("Terminal Node")}</dt>
        <dd className="tabular-nums">{frame.terminals.length}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">切换</dt>
        <dd className="tabular-nums">{frame.handovers.length}</dd>
      </div>
    </dl>
  )
}
