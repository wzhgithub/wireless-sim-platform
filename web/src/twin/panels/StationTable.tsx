/**
 * Every base station of the window being shown, one row each (feature 15): whether it is on,
 * how many terminals it serves, what it carried, and how busy its Physical Resource Blocks were.
 *
 * A row's first cell is the way to choose the station, and to find it in the view; the row of
 * the station chosen is marked as chosen. A run on the containerized engine may report no
 * allocation of blocks at all: its load is then zero, as the engine says.
 */

import { LocateFixed } from "lucide-react"
import type { ReactElement } from "react"
import { Button, DataTable, EmptyState, StatusTag } from "../../ui/kit"
import type { DataTableColumnLike } from "../../ui/kit"
import type { StationWindowSampleJson } from "../api/types"
import { formatMbps } from "./formatters"
import { PrbLoadBar } from "./PrbLoadBar"

export interface StationTableProps {
  readonly samples: readonly StationWindowSampleJson[]
  readonly selectedNodeId: string | null
  readonly onSelect: (nodeId: string) => void
  /** Takes the view close to the station. */
  readonly onLocate: (nodeId: string) => void
  readonly className?: string
}

const COLUMNS: readonly DataTableColumnLike[] = ["基站", "状态", "接入终端", "下行吞吐", "上行吞吐", "PRB 负载"]

/** The base stations of the window being shown. */
export function StationTable({ samples, selectedNodeId, onSelect, onLocate, className }: StationTableProps): ReactElement {
  if (samples.length === 0) {
    return <EmptyState title="这个窗口没有基站。" className={className} />
  }
  return (
    <DataTable caption="基站列表" columns={COLUMNS} bare className={className}>
      {samples.map((station) => {
        const selected = station.node_id === selectedNodeId
        return (
          <tr key={station.node_id} aria-selected={selected}>
            <td>
              <span className="flex flex-wrap items-center gap-1.5">
                <Button variant="ghost" size="sm" className="font-mono" aria-label={`选择 ${station.node_id}`} onClick={() => onSelect(station.node_id)}>
                  {station.node_id}
                </Button>
                <Button variant="ghost" size="icon-sm" aria-label={`定位 ${station.node_id}`} onClick={() => onLocate(station.node_id)}>
                  <LocateFixed />
                </Button>
              </span>
            </td>
            <td>
              <StatusTag tone={station.online ? "success" : "neutral"}>{station.online ? "在线" : "离线"}</StatusTag>
            </td>
            <td className="cell-number">{station.attached_terminals}</td>
            <td className="cell-number">{station.online ? formatMbps(station.downlink_throughput_mbps) : "—"}</td>
            <td className="cell-number">{station.online ? formatMbps(station.uplink_throughput_mbps) : "—"}</td>
            <td>
              <PrbLoadBar utilization={station.prb_utilization} label={`${station.node_id} 的 PRB 负载`} />
            </td>
          </tr>
        )
      })}
    </DataTable>
  )
}
