/**
 * One base station over the window of a run being shown (features 15 and 28): whether it is on,
 * how many terminals it serves, what it carried in both directions, and how busy its Physical
 * Resource Blocks were — all as the engine measured them in that window.
 *
 * From here a person finds the station in the view, and goes into its slots: the detail of one
 * window slot by slot, read only when asked for.
 */

import { LocateFixed, StepForward } from "lucide-react"
import type { ReactElement } from "react"
import { Button, DescriptionList, Panel, StatusTag } from "../../ui/kit"
import type { StationWindowSampleJson } from "../api/types"
import { formatMbps } from "./formatters"
import { PrbLoadBar } from "./PrbLoadBar"

export interface StationInspectorProps {
  readonly sample: StationWindowSampleJson
  /** Takes the view close to the station. */
  readonly onLocate: (nodeId: string) => void
  /** Opens the station's detail: its Physical Resource Blocks slot by slot in the window. */
  readonly onDrillDown: () => void
  readonly className?: string
}

/** One base station in the window being shown. */
export function StationInspector({ sample, onLocate, onDrillDown, className }: StationInspectorProps): ReactElement {
  return (
    <Panel
      label="基站详情"
      description="这一统计窗口内的状态、接入与负载。"
      className={className}
      extra={
        <>
          <Button variant="outline" size="sm" icon={<LocateFixed />} onClick={() => onLocate(sample.node_id)}>
            在视图中定位
          </Button>
          <Button variant="outline" size="sm" icon={<StepForward />} onClick={onDrillDown}>
            查看逐时隙明细
          </Button>
        </>
      }
    >
      {/* Every number here is the engine's own statistic for the window, and the panel says so (the record's Q4). */}
      <p role="note" aria-label="数据来源" className="text-xs leading-5 text-muted-foreground">
        这些数字由仿真引擎在这一次运行里计算，是引擎的统计，不是估算。
      </p>
      <DescriptionList
        items={[
          { label: "基站", content: <span className="font-mono text-sm">{sample.node_id}</span> },
          {
            label: "状态",
            content: <StatusTag tone={sample.online ? "success" : "neutral"}>{sample.online ? "在线" : "离线"}</StatusTag>,
          },
          { label: "接入终端", content: `${sample.attached_terminals} 个终端` },
          { label: "下行吞吐", content: sample.online ? formatMbps(sample.downlink_throughput_mbps) : "—" },
          { label: "上行吞吐", content: sample.online ? formatMbps(sample.uplink_throughput_mbps) : "—" },
          { label: "PRB 负载", content: <PrbLoadBar utilization={sample.prb_utilization} /> },
        ]}
      />
    </Panel>
  )
}
