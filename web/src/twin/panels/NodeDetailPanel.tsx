/**
 * One node's detail in one window of a run (features 29, 31 and 45), read only when a person
 * drills into it: the Physical Resource Blocks the scheduler gave the node in the slot being
 * stepped through, and the window's packets one by one — whether each arrived intact, and why
 * one that did not failed.
 *
 * The detail is the third tier of the playback and the heaviest, so it is shown for one node in
 * one window at a time. A run on the containerized engine may keep no record of blocks or
 * packets; the panel says so rather than showing an empty table as if nothing had been scheduled.
 */

import type { ReactElement } from "react"
import { DataTable, Panel, Spinner } from "../../ui/kit"
import type { DataTableColumnLike } from "../../ui/kit"
import type { PlaybackDetailResponseJson, PrbAllocationEntryJson } from "../api/types"
import { SLOT_SECONDS } from "../playback/PlaybackEngine"
import { formatSlotTime } from "../playback/SimClock"
import { formatPower } from "./formatters"

export interface NodeDetailPanelProps {
  readonly detail: PlaybackDetailResponseJson | null
  /** Whether the detail is still being read. */
  readonly loading: boolean
  /** When the window being stepped through starts, in the run's own time: where its slots are numbered from. */
  readonly windowStartS: number
  /** How many slots of a millisecond the window is stepped through. */
  readonly slotsPerWindow: number
  /** The slot of the window being stepped through, counted from zero. */
  readonly slotIndex: number
  readonly slotTimeS: number
  readonly className?: string
}

/** A run of blocks the scheduler gave a node in one slot: where it starts and how long it is. */
export interface PrbSpan {
  readonly start: number
  readonly count: number
}

/** Where a window's slots are numbered from, and how many the window is stepped through. */
export interface SlotPlace {
  /** When the window starts, in the run's own time. */
  readonly startS: number
  readonly slotsPerWindow: number
}

/**
 * The blocks given to the node in one slot of a window.
 *
 * The engine numbers a slot across the whole run, as the clock's time over the length of a slot:
 * the first slot of window 120 of a run in windows of 100 ms is slot 12000, not 0. So the slot at
 * `slotIndex` steps into the window is found at the window's first slot plus that many. Where the
 * run's slots are shorter than a millisecond, the numbers do not lie in the window's hundred
 * slots, and the step is taken instead through the slots the window was scheduled in, in order.
 */
export function prbSpansOfSlot(allocations: readonly PrbAllocationEntryJson[], slotIndex: number, place: SlotPlace): readonly PrbSpan[] {
  const scheduled = [...new Set(allocations.map((entry) => entry.slot_index))].sort((earlier, later) => earlier - later)
  if (scheduled.length === 0) {
    return []
  }
  const firstSlot = Math.round(place.startS / SLOT_SECONDS)
  const numberedWithinTheWindow = scheduled.every((slot) => slot >= firstSlot && slot < firstSlot + place.slotsPerWindow)
  const slot = numberedWithinTheWindow ? firstSlot + slotIndex : (scheduled[slotIndex] ?? -1)
  return allocations
    .filter((entry) => entry.slot_index === slot)
    .map((entry) => ({ start: entry.start_prb, count: entry.prb_count }))
}

/** How wide the band is in blocks where the run's detail does not say: fifty, a slot's worth in the design. */
export const BLOCKS_IN_A_SLOT = 50

const PACKET_COLUMNS: readonly DataTableColumnLike[] = [
  "时刻",
  "流",
  "包",
  "跳",
  "尝试",
  "源 → 目的",
  "结果",
  "接收功率",
  "SINR",
  "误块率",
  "失败原因",
]

/** The blocks given in one slot, drawn as one row of the band's blocks. */
export function PrbAllocationBar({ spans, blocks = BLOCKS_IN_A_SLOT }: { readonly spans: readonly PrbSpan[]; readonly blocks?: number }): ReactElement {
  const used = spans.reduce((total, span) => total + span.count, 0)
  const widest = Math.max(blocks, ...spans.map((span) => span.start + span.count))
  return (
    <svg
      role="img"
      aria-label="时隙资源分配"
      aria-description={
        used === 0 ? "这个时隙没有分配给该节点" : `这个时隙分配给该节点 ${used} 个资源块，共 ${widest} 个`
      }
      viewBox={`0 0 ${widest} 1`}
      preserveAspectRatio="none"
      className="block h-4 w-full rounded-sm"
    >
      {Array.from({ length: widest }, (_block, index) => (
        <rect key={index} x={index + 0.08} y={0.15} width={0.84} height={0.7} className="fill-muted" />
      ))}
      {spans.map((span) => (
        <rect key={`${span.start}-${span.count}`} data-prb-span={`${span.start}-${span.count}`} x={span.start + 0.08} y={0.15} width={span.count - 0.16} height={0.7} className="fill-control" />
      ))}
    </svg>
  )
}

/** One node's blocks and packets in one window, slot by slot. */
export function NodeDetailPanel({ detail, loading, windowStartS, slotsPerWindow, slotIndex, slotTimeS, className }: NodeDetailPanelProps): ReactElement {
  return (
    <Panel label="逐时隙明细" level={3} description="这一窗口内该节点的资源块分配与逐包记录，由仿真引擎在这一次运行里计算，不是估算。" className={className}>
      {loading && (
        <p role="status" className="flex items-center gap-2 text-sm leading-5 text-muted-foreground">
          <Spinner />
          正在读取这一窗口的逐时隙明细…
        </p>
      )}
      {detail !== null && (
        <>
          <p className="text-xs leading-5 text-muted-foreground">
            时隙 {formatSlotTime(slotTimeS)} s · 窗口内第 {slotIndex + 1} 个时隙
          </p>
          {detail.prb_allocations.length === 0 && detail.packets.length === 0 ? (
            <p className="text-sm leading-6 text-muted-foreground">这次运行没有保留这一窗口的资源块分配与逐包记录。</p>
          ) : (
            <>
              <div className="flex flex-col gap-1.5">
                <span className="text-xs leading-5 text-muted-foreground">资源块（上行与下行）</span>
                <PrbAllocationBar spans={prbSpansOfSlot(detail.prb_allocations, slotIndex, { startS: windowStartS, slotsPerWindow })} />
              </div>
              {detail.packets.length > 0 && (
                <DataTable caption="逐包记录" bare columns={PACKET_COLUMNS}>
                  {detail.packets.map((packet) => (
                    <tr key={`${packet.lineage.transmission_id}-${packet.lineage.attempt_id}`}>
                      <td className="cell-number">{packet.sim_time_s.toFixed(4)} s</td>
                      <td className="cell-code">{packet.lineage.flow_id}</td>
                      <td className="cell-code">{packet.lineage.flow_packet_id}</td>
                      <td className="cell-number">{packet.lineage.hop_id}</td>
                      <td className="cell-number">{packet.lineage.attempt_id}</td>
                      <td className="cell-code">
                        {packet.src_node_id} → {packet.dst_node_id}
                      </td>
                      <td>{packet.delivered_hop ? "送达" : "未送达"}</td>
                      <td className="cell-number">{formatPower(packet.rx_power_dbm)} dBm</td>
                      <td className="cell-number">{formatPower(packet.effective_sinr_db)} dB</td>
                      <td className="cell-number">{packet.per === null ? "—" : `${(packet.per * 100).toFixed(0)}%`}</td>
                      <td className="cell-code">{packet.failure_reason ?? "—"}</td>
                    </tr>
                  ))}
                </DataTable>
              )}
            </>
          )}
        </>
      )}
      {!loading && detail === null && <p className="text-sm leading-6 text-muted-foreground">选择一个终端或基站，并打开它的逐时隙明细。</p>}
    </Panel>
  )
}
