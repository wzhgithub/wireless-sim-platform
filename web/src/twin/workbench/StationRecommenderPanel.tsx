/**
 * Which base stations to leave on (feature 51): the gateway's search over the ways a scene can be
 * staffed, ranked, with the way to adopt one of them.
 *
 * The search is the gateway's, and it is an estimate: each way is assessed with the same link
 * budget the live estimate uses, never by a run, and every number it answers says so. What a way
 * costs is read off it directly: how many stations it leaves off.
 *
 * Two rules of the Live Site hold here as everywhere. A station the venue's site owns is never
 * named as one that may be switched off — the gateway would refuse the request — and adopting a
 * combination never switches one: it is on in every way considered. Adopting a combination is a
 * live edit that switches off the stations the combination leaves out, and on those it keeps.
 */

import { useState } from "react"
import type { ReactElement } from "react"
import type { GatewayClient } from "../../api/gatewayClient"
import { Button, DataTable, StatusTag } from "../../ui/kit"
import type { StationRecommendationResponseJson } from "../api/types"
import { recommendStations, workbenchErrorMessage } from "./workbenchApi"
import { isLockedNode } from "./liveEditModel"
import type { WorkbenchDraft } from "./liveEditModel"

/** The most stations the gateway's search considers switching. */
export const MAX_CANDIDATES = 12

export interface StationRecommenderProps {
  readonly client: GatewayClient
  readonly draft: WorkbenchDraft
  readonly disabled: boolean
  readonly sessionId: string | null
  /** Switches the scene to a way of being staffed: the stations it keeps are on, the others off. */
  readonly onApply: (stationIds: readonly string[]) => void
}

/** Asks which stations to leave on, shows the ways ranked, and adopts one. */
export function StationRecommenderPanel({ client, draft, disabled, sessionId, onApply }: StationRecommenderProps): ReactElement {
  const [answer, setAnswer] = useState<StationRecommendationResponseJson | null>(null)
  const [asking, setAsking] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  const candidates = draft.stationIds.filter((nodeId) => !isLockedNode(draft, nodeId))

  const recommend = async (): Promise<void> => {
    if (sessionId === null) {
      return
    }
    setAsking(true)
    setFailure(null)
    try {
      setAnswer(await recommendStations(client, { session_id: sessionId, candidate_station_ids: candidates.slice(0, MAX_CANDIDATES) }))
    } catch (error) {
      setFailure(workbenchErrorMessage(error))
    } finally {
      setAsking(false)
    }
  }

  return (
    <section aria-label="基站组合推荐" className="flex min-w-0 flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" disabled={disabled || asking || sessionId === null || candidates.length === 0} onClick={() => void recommend()}>
          推荐基站组合
        </Button>
        <span className="text-xs leading-5 text-muted-foreground">
          {candidates.length === 0
            ? "这个场景的基站都属于现场（Live Site），没有可以关闭的。"
            : `可以关闭的基站：${candidates.join("、")}。属于现场的基站不参与，也始终开启。`}
        </span>
      </div>
      {asking && <p className="text-xs text-muted-foreground">正在评估各组合（估算）…</p>}
      {failure !== null && <p className="text-sm text-destructive">{failure}</p>}
      {answer !== null && (
        <DataTable caption="基站组合推荐" bare columns={["保留开启的基站", "覆盖率", "平均吞吐", "平均 RSRP", "关闭", "可行性", "来源", ""]}>
          {answer.candidates.map((candidate, index) => {
            const off = draft.stationIds.length - candidate.station_ids.length
            return (
              <tr key={candidate.station_ids.join("|")} data-combination={index} aria-selected={answer.recommended === candidate}>
                <td className="font-mono text-xs">{candidate.station_ids.join(" ")}</td>
                <td className="cell-number">{(candidate.coverage_ratio * 100).toFixed(0)}%</td>
                <td className="cell-number">{candidate.mean_effective_throughput_mbps.toFixed(2)}</td>
                <td className="cell-number">{candidate.mean_rsrp_dbm === null ? "—" : `${candidate.mean_rsrp_dbm.toFixed(1)} dBm`}</td>
                <td className="cell-number">{off} 台</td>
                <td>
                  <StatusTag tone={candidate.feasible ? "success" : "warning"}>{candidate.feasible ? "满足目标" : "不满足目标"}</StatusTag>
                </td>
                <td>{candidate.is_estimate ? <StatusTag tone="processing">估算</StatusTag> : "引擎"}</td>
                <td>
                  <Button variant="ghost" size="sm" disabled={disabled} aria-label={`应用组合 ${index + 1}`} onClick={() => onApply(candidate.station_ids)}>
                    应用
                  </Button>
                </td>
              </tr>
            )
          })}
        </DataTable>
      )}
      {answer !== null && (
        <p className="text-xs leading-5 text-muted-foreground">
          <StatusTag tone="processing">估算</StatusTag> 评估了 {answer.combinations_evaluated} 种组合；每个数字都是链路预算估算，不是引擎的运行结果。应用后先按估算显示，再由引擎精确重算。
        </p>
      )}
    </section>
  )
}
