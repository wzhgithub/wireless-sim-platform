/**
 * Live data bound to the terminals of the scenario (feature 61): each node a stream reported on,
 * standing where its newest report put it, with what the platform made of that report — live, stale
 * or future — and its readings as small curves (feature 33).
 *
 * Every reading here is the Live Site's own report, not a result of the engine, and each says so
 * with the mark "实测（实时）". The page moves a node only when the platform did, and never labels a
 * terminal as anything but a terminal, whatever vocabulary is in use.
 */

import { useMemo, useState } from "react"
import type { ReactElement } from "react"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { Badge, DataTable, Panel, StatusTag } from "../../ui/kit"
import type { DataTableColumnLike, Tone } from "../../ui/kit"
import { useTerminology } from "../terminology/TerminologyProvider"
import { Viewport2D } from "../viewport2d/Viewport2D"
import { formatMeasure } from "../datacenter/format"
import type { RealtimeStreamSnapshotJson } from "../api/types"
import type { Vec3 } from "../api/types"
import { LiveSparklineCard } from "./LiveSparklineCard"
import { liveSceneOf, readingUnit } from "./liveBinding"
import type { LiveEntity } from "./liveBinding"
import { SOCKET_WORD } from "./useRealtimeStream"
import type { RealtimeStreamLive } from "./useRealtimeStream"

/** How a report's status is written, and the ground it is shown on. */
const STATUS_WORD: Readonly<Record<string, string>> = {
  live: "live · 实时",
  stale: "stale · 过期",
  future: "future · 超前",
  rejected: "rejected · 已拒绝",
}

const STATUS_TONE: Readonly<Record<string, Tone>> = {
  live: "success",
  stale: "warning",
  future: "error",
  rejected: "error",
}

const BINDING_COLUMNS: readonly DataTableColumnLike[] = [
  { label: "节点", className: "min-w-28" },
  "接口",
  { label: "坐标（m）", className: "min-w-36" },
  { label: "速度（m/s）", className: "min-w-32" },
  "最近事件时间",
  "状态",
  "来源",
]

/** A point in metres as a line of a table writes it: 8.25, 3.4, 0.5; a point not reported is said so. */
export function pointText(point: Vec3 | null): string {
  return point === null ? "尚未上报位置" : point.map(formatMeasure).join(", ")
}

/** One node as the stream last reported it. */
function BindingRow({ entity }: { readonly entity: LiveEntity }): ReactElement {
  return (
    <tr>
      <th scope="row" className="text-left font-mono font-normal">
        {entity.nodeId}
      </th>
      <td className="font-mono">{entity.interfaceId ?? "—"}</td>
      <td className="tabular-nums">{pointText(entity.positionM)}</td>
      <td className="tabular-nums">{entity.velocityMps === null ? "—" : entity.velocityMps.map(formatMeasure).join(", ")}</td>
      <td className="font-mono text-xs">{entity.lastEventTimestampUtc ?? "—"}</td>
      <td>
        <StatusTag tone={STATUS_TONE[entity.status] ?? "neutral"}>{STATUS_WORD[entity.status] ?? entity.status}</StatusTag>
      </td>
      <td>
        <Badge className="border-success/40 text-success-text">实测（实时）</Badge>
      </td>
    </tr>
  )
}

export interface LiveBindingPanelProps {
  readonly live: RealtimeStreamLive
  readonly snapshot: RealtimeStreamSnapshotJson | null
}

/** The nodes a stream reported on, where their newest reports put them, with their readings. */
export function LiveBindingPanel({ live, snapshot }: LiveBindingPanelProps): ReactElement {
  const { t } = useTerminology()
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const scene = useMemo(() => liveSceneOf(live.entities), [live.entities])
  const { entities, readings, snapshotFailure, refusal, socket } = live
  const reading = snapshot === null ? null : snapshot.received

  return (
    <Panel
      label="实时绑定"
      description="数据流的每个事件由网关绑定到场景里的节点。下表是各节点最近一次上报的位置与状态，随数据流的推送实时更新。"
      extra={
        <p role="status" aria-label="连接状态" className="text-sm leading-5 text-muted-foreground">
          连接状态：<span className="text-foreground">{SOCKET_WORD[socket]}</span>
        </p>
      }
    >
      {snapshotFailure !== null && <ErrorNotice error={snapshotFailure} headline="无法读取数据流的状态：" />}
      {refusal !== null && (
        <p role="status" aria-label="数据流的拒绝" className="text-sm leading-6 text-muted-foreground">
          数据流拒绝了所推送的内容：{refusal.message}（{refusal.error_code}）
        </p>
      )}
      <p className="text-sm leading-6 text-muted-foreground">
        {reading === null ? "正在读取数据流的状态…" : `数据流已收到 ${reading} 条事件`}
        {snapshot !== null && `：live ${snapshot.live}、stale ${snapshot.stale}、future ${snapshot.future}、rejected ${snapshot.rejected}。`}
      </p>
      {entities.length === 0 ? (
        snapshotFailure === null && <LoadingNotice label="还没有节点上报；推送事件或等待采集器上报后，绑定会出现在这里。" />
      ) : (
        <>
          <DataTable caption="实时绑定表" columns={BINDING_COLUMNS} tableClassName="text-xs">
            {entities.map((entity) => (
              <BindingRow key={entity.key} entity={entity} />
            ))}
          </DataTable>
          {readings.length > 0 && (
            <ul aria-label="实时读数" className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-4">
              {readings.map((measure) => (
                <LiveSparklineCard
                  key={`${measure.nodeId}·${measure.field}`}
                  title={`${measure.nodeId} · ${measure.field}`}
                  values={measure.values}
                  unit={readingUnit(measure.field)}
                  source={{ kind: "live" }}
                />
              ))}
            </ul>
          )}
          <div className="flex min-w-0 flex-col gap-2">
            <div className="min-h-64">
              <Viewport2D
                scene={scene}
                selectedNodeId={selectedNodeId}
                onSelect={setSelectedNodeId}
                basemapUri={null}
                className="h-72"
              />
            </div>
            <p className="text-xs leading-5 text-muted-foreground">
              上报了位置的{t("Terminal Node")}按最新一次上报画在平面图上；拖动平移，滚轮缩放。
            </p>
          </div>
        </>
      )}
    </Panel>
  )
}
