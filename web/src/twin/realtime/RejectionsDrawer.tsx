/**
 * The events a stream refused, each with its reason (feature 61): the diagnostic drawer a person
 * opens when a collector's data does not arrive as expected. What the platform refused and why is
 * read from the gateway, which keeps the newest of them; a refusal is never worked out here.
 */

import { useEffect, useState } from "react"
import type { ReactElement } from "react"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { Button, DataTable } from "../../ui/kit"
import type { RejectedRealtimeEventJson } from "../api/types"
import { fetchRejections } from "./realtimeApi"

/** How the gateway's reasons for a refusal are said in Chinese; one it has no word for is named as it wrote it. */
export const REJECTION_WORD: Readonly<Record<string, string>> = {
  invalid_envelope: "事件信封不符合契约",
  invalid_timestamp: "时间戳不是 UTC 时刻的文本",
  unknown_object: "绑定映射里没有这个对象",
  unknown_interface: "绑定映射里没有这个接口",
  invalid_payload: "载荷不符合这类事件的要求",
}

export interface RejectionsDrawerProps {
  readonly streamId: string
  readonly onClose: () => void
}

/** The newest events a stream refused, and why. */
export function RejectionsDrawer({ streamId, onClose }: RejectionsDrawerProps): ReactElement {
  const client = useGatewayClient()
  const [rejections, setRejections] = useState<readonly RejectedRealtimeEventJson[] | null>(null)
  const [failure, setFailure] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let current = true
    setFailure(null)
    fetchRejections(client, streamId).then(
      (answer) => {
        if (current) {
          setRejections(answer)
        }
      },
      (error: unknown) => {
        if (current) {
          setFailure(error)
          setRejections(null)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, streamId, attempt])

  return (
    <aside aria-label="拒绝明细" className="flex min-w-0 flex-col gap-3 rounded-xl border border-border bg-card p-4 shadow-card">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-col gap-0.5">
          <h2 className="text-sm leading-5 font-semibold text-foreground">拒绝明细</h2>
          <p className="text-xs leading-5 text-muted-foreground">网关最近拒绝的事件及其原因：格式不对、映射里没有这个对象，或载荷不符合要求。</p>
        </div>
        <div className="flex gap-2">
          <Button variant="ghost" size="sm" onClick={() => setAttempt((tries) => tries + 1)}>
            重新读取
          </Button>
          <Button variant="outline" size="sm" onClick={onClose}>
            关闭拒绝明细
          </Button>
        </div>
      </div>
      {failure !== null && <ErrorNotice error={failure} headline="无法读取拒绝明细：" onRetry={() => setAttempt((tries) => tries + 1)} />}
      {rejections === null && failure === null && <LoadingNotice label="正在读取拒绝明细…" />}
      {rejections !== null &&
        (rejections.length === 0 ? (
          <p className="text-sm leading-6 text-muted-foreground">数据流没有拒绝任何事件。</p>
        ) : (
          <DataTable caption="拒绝明细表" bare columns={["序号", "事件 ID", "对象", "原因", "说明"]} tableClassName="text-xs">
            {rejections.map((rejection, index) => (
              <tr key={`${rejection.index}-${index}`}>
                <td className="cell-number">{rejection.index}</td>
                <td className="font-mono">{rejection.event_id === "" ? "—" : rejection.event_id}</td>
                <td className="font-mono">{rejection.object_id === "" ? "—" : rejection.object_id}</td>
                <td className="font-mono">{rejection.reason}</td>
                <td>
                  {REJECTION_WORD[rejection.reason] ?? ""}
                  {rejection.message === "" ? "" : ` ${rejection.message}`}
                </td>
              </tr>
            ))}
          </DataTable>
        ))}
    </aside>
  )
}
