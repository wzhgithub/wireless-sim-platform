/**
 * Events a person has offline (feature 61): a file of them is read and previewed before anything is
 * pushed, then pushed to a stream over HTTP. What the platform made of each — live, stale, future
 * or rejected, with the reason of each refusal — is its own answer, and is shown as it came.
 *
 * A file is read as the gateway's push route reads one: the IDL's batch envelope, an array of
 * events, one event, or NDJSON. The preview names an event whose envelope the frozen contract
 * would refuse, so that it can be put right before the push; what the five kinds of payload must
 * hold is left to the gateway, which checks each event as it is taken in.
 */

import { useState } from "react"
import type { ReactElement } from "react"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice } from "../../results/RequestStates"
import { Button, DataTable, FileField, Panel } from "../../ui/kit"
import type { RealtimeEventBatchJson, RealtimeIngestResultJson, RealtimeStreamConfigJson } from "../api/types"
import { envelopeProblemOf, readEventDocument } from "./liveBinding"
import type { EventDocument } from "./liveBinding"
import { pushEvents } from "./realtimeApi"

/** How many events a preview lists; a larger file is counted whole and listed in part. */
const MOST_PREVIEWED = 100

/** The text a file holds, read as a person's editor reads it. */
function textOfFile(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      resolve(String(reader.result))
    }
    reader.onerror = () => {
      reject(reader.error ?? new Error("the file could not be read"))
    }
    reader.readAsText(file)
  })
}

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value)

const text = (value: unknown): string => (typeof value === "string" ? value : value === undefined ? "" : JSON.stringify(value))

/** What one event of a preview shows. */
export interface PreviewRow {
  readonly index: number
  readonly eventId: string
  readonly objectId: string
  readonly eventType: string
  readonly timestamp: string
  /** Why the contract would refuse the event's envelope; null when it would not. */
  readonly problem: string | null
}

/** The rows a preview lists for a file's events. */
export function previewRowsOf(events: readonly unknown[]): readonly PreviewRow[] {
  return events.slice(0, MOST_PREVIEWED).map((event, index) => {
    const record = isRecord(event) ? event : {}
    return {
      index,
      eventId: text(record["event_id"]),
      objectId: text(record["object_id"]),
      eventType: text(record["event_type"]),
      timestamp: text(record["timestamp_utc"]),
      problem: envelopeProblemOf(event),
    }
  })
}

/** The word a document's kind is shown in. */
export const DOCUMENT_WORD: Readonly<Record<Exclude<EventDocument["kind"], "unreadable">, string>> = {
  batch: "批次信封",
  array: "事件数组",
  event: "单个事件",
  ndjson: "NDJSON",
}

export interface EventUploadPanelProps {
  /** The stream events are pushed to; null when none is followed. */
  readonly stream: RealtimeStreamConfigJson | null
  /** What the platform made of the last push, and the way to say so. */
  readonly counts: RealtimeIngestResultJson | null
  readonly noteCounts: (result: RealtimeIngestResultJson) => void
}

/** A file of events: previewed, then pushed to a stream. */
export function EventUploadPanel({ stream, counts, noteCounts }: EventUploadPanelProps): ReactElement {
  const client = useGatewayClient()
  const [document, setDocument] = useState<EventDocument | null>(null)
  const [pushing, setPushing] = useState(false)
  const [pushFailure, setPushFailure] = useState<unknown>(null)

  const events = document !== null && document.kind !== "unreadable" ? document.events : []
  const rows = previewRowsOf(events)

  const push = (): void => {
    if (stream === null || events.length === 0) {
      return
    }
    setPushing(true)
    setPushFailure(null)
    // The push is made to the stream followed, so the envelope names that stream and its own source.
    pushEvents(client, stream.stream_id, {
      schema_version: "1.0",
      stream_id: stream.stream_id,
      source_kind: stream.source_kind,
      // The events are sent as the file wrote them: the gateway checks each one as it takes it in.
      events: events as RealtimeEventBatchJson["events"],
    }).then(
      (result) => {
        setPushing(false)
        noteCounts(result)
      },
      (error: unknown) => {
        setPushing(false)
        setPushFailure(error)
      },
    )
  }

  return (
    <Panel label="离线导入与推送" description="选一个 JSON 文件：先在这里预览，再推送到所选数据流。推送后由网关逐条校验、绑定并标记。">
      <FileField
        label="选择 JSON 文件"
        accept=".json,.ndjson,application/json"
        onFile={(file) => {
          setPushFailure(null)
          void textOfFile(file).then(
            (content) => setDocument(readEventDocument(content)),
            () => setDocument({ kind: "unreadable", reason: "文件无法读取。" }),
          )
        }}
      />
      {document?.kind === "unreadable" && (
        <p role="alert" className="text-sm leading-6 text-destructive">
          {document.reason}
        </p>
      )}
      {document !== null && document.kind !== "unreadable" && (
        <>
          <p role="status" className="text-sm leading-6 text-muted-foreground">
            共 {events.length.toLocaleString("en-US")} 个事件（{DOCUMENT_WORD[document.kind]}）
            {events.length > rows.length && `，下面只列出前 ${rows.length} 个`}
            {rows.some((row) => row.problem !== null) && "；有事件的信封不符合契约，网关会拒绝它"}
          </p>
          {rows.length > 0 ? (
            <DataTable caption="事件预览" bare columns={["序号", "事件 ID", "对象", "类型", "时间", "提示"]} tableClassName="text-xs">
              {rows.map((row) => (
                <tr key={row.index}>
                  <td className="cell-number">{row.index}</td>
                  <td className="font-mono">{row.eventId === "" ? "—" : row.eventId}</td>
                  <td className="font-mono">{row.objectId === "" ? "—" : row.objectId}</td>
                  <td className="font-mono">{row.eventType === "" ? "—" : row.eventType}</td>
                  <td className="font-mono">{row.timestamp === "" ? "—" : row.timestamp}</td>
                  <td className={row.problem === null ? "text-muted-foreground" : "text-destructive"}>{row.problem ?? "—"}</td>
                </tr>
              ))}
            </DataTable>
          ) : (
            <p className="text-sm leading-6 text-muted-foreground">这个文件里没有事件。</p>
          )}
        </>
      )}
      <div className="flex flex-wrap items-center gap-3">
        <Button disabled={stream === null || events.length === 0 || pushing} loading={pushing} onClick={push}>
          推送到数据流
        </Button>
        {stream === null && <span className="text-xs leading-5 text-muted-foreground">先在上方选择一个数据流。</span>}
      </div>
      {pushFailure !== null && <ErrorNotice error={pushFailure} headline="网关没有收下这批事件：" />}
      {counts !== null && (
        <div className="flex flex-col gap-2">
          <p role="status" aria-label="推送结果" className="text-sm leading-6 text-foreground">
            收到 {counts.received} 条：live {counts.live}、stale {counts.stale}、future {counts.future}、rejected {counts.rejected}。
          </p>
          {counts.rejections.length > 0 && (
            <DataTable caption="本次推送被拒绝的事件" bare columns={["序号", "事件 ID", "对象", "原因", "说明"]} tableClassName="text-xs">
              {counts.rejections.map((rejection, index) => (
                <tr key={`${rejection.index}-${index}`}>
                  <td className="cell-number">{rejection.index}</td>
                  <td className="font-mono">{rejection.event_id === "" ? "—" : rejection.event_id}</td>
                  <td className="font-mono">{rejection.object_id === "" ? "—" : rejection.object_id}</td>
                  <td className="font-mono">{rejection.reason}</td>
                  <td>{rejection.message}</td>
                </tr>
              ))}
            </DataTable>
          )}
        </div>
      )}
    </Panel>
  )
}
