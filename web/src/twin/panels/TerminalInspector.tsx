/**
 * One terminal over the window of a run being shown (features 16 and 29): what kind of thing
 * it is, the station serving it, what it received and carried intact and what it did not, and —
 * when a building stands between it and its station — which building.
 *
 * Everything is the engine's own statistic for that window — computed in the run, and never a
 * measurement, which a campaign or a Live Site alone makes; where the engine counted nothing the
 * panel says so with a dash rather than a zero. From here a person finds the terminal in the view
 * and goes into its slots.
 */

import { LocateFixed, StepForward } from "lucide-react"
import type { ReactElement } from "react"
import { Button, DescriptionList, Panel } from "../../ui/kit"
import type { DescriptionItem } from "../../ui/kit"
import type { TerminalWindowSampleJson } from "../api/types"
import { terminalTypeWord } from "../shared/twinScene"
import { formatMbps, formatMs, formatPower } from "./formatters"

export interface TerminalInspectorProps {
  readonly sample: TerminalWindowSampleJson
  /** The terminal's type in its own words, as the run's cast lists it: `pedestrian`, `agv`, `uav`. */
  readonly terminalType: string
  /** Takes the view close to the terminal. */
  readonly onLocate: (nodeId: string) => void
  /** Opens the terminal's detail: its packets and Physical Resource Blocks slot by slot in the window. */
  readonly onDrillDown: () => void
  readonly className?: string
}

/** One terminal in the window being shown. */
export function TerminalInspector({ sample, terminalType, onLocate, onDrillDown, className }: TerminalInspectorProps): ReactElement {
  const items: DescriptionItem[] = [
    { label: "终端", content: <span className="font-mono text-sm">{sample.node_id}</span> },
    { label: "类型", content: terminalTypeWord(terminalType) },
    { label: "服务基站", content: sample.serving_node_id === null ? "无服务基站" : <span className="font-mono text-sm">{sample.serving_node_id}</span> },
    { label: "RSRP", content: `${formatPower(sample.rsrp_dbm)} dBm` },
    { label: "SINR", content: `${formatPower(sample.sinr_db)} dB` },
    { label: "有效吞吐", content: formatMbps(sample.effective_throughput_mbps) },
    { label: "队列深度", content: `${sample.queue_depth} 个包` },
    { label: "丢包", content: `${sample.lost_packets} 个` },
    { label: "重传", content: `${sample.retransmissions} 次` },
    { label: "平均时延", content: formatMs(sample.mean_latency_ms) },
    { label: "占用资源块", content: `${sample.prb_used} 个` },
    { label: "小区切换", content: `${sample.handover_count} 次` },
  ]
  if (sample.occluded) {
    items.push({
      label: "遮挡",
      content: `被遮挡${sample.occluding_obstacle_ids.length > 0 ? ` · ${sample.occluding_obstacle_ids.join("、")}` : ""}`,
    })
  }
  return (
    <Panel
      label="终端详情"
      description="这一统计窗口内的接收质量与业务统计。"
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
      <DescriptionList items={items} />
    </Panel>
  )
}
