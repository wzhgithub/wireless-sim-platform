/**
 * The pollers that make the gateway fetch a stream's events from an address (feature 61). An
 * Administrator's alone, since a poller makes the gateway send requests somewhere: the page is
 * shown to an Administrator only, and the gateway is asked nothing of pollers for anyone else.
 *
 * A poller's headers carry secrets. Their values are typed here once, to be sent, and are forgotten
 * the moment the gateway has stored the poller: no answer to the console repeats a value, so the
 * page lists a poller's headers by their names and never shows what they hold.
 *
 * Every address is checked by the gateway for a public host before anything is stored. One that
 * names the loopback, a private network, a link-local address or a host that cannot be resolved is
 * refused (400); one that is not http or https is not a well-formed request (422). Either is
 * shown as the gateway said it.
 */

import { useEffect, useState } from "react"
import type { ReactElement } from "react"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { Badge, Button, CheckField, DataTable, Input, LabeledField, Panel, SelectBox, StatusTag, SuccessNotice } from "../../ui/kit"
import type { RealtimePollerConfigJson, RealtimePollerResponseJson, RealtimeStreamResponseJson } from "../api/types"
import { deletePoller, fetchPollers, savePoller } from "./realtimeApi"

/** One header of the form: a name and the value sent with it, which is a secret. */
interface HeaderRow {
  readonly name: string
  readonly value: string
}

/** A request the gateway refused, as the typed errors leave it. */
type Failure = unknown

/** What the form holds for one new poller, as text and a switch. */
interface Draft {
  readonly pollerId: string
  readonly streamId: string
  readonly url: string
  readonly intervalMs: string
  readonly timeoutMs: string
  readonly enabled: boolean
}

/** The form's blank state. */
const blankDraft = (): Draft => ({ pollerId: "", streamId: "", url: "", intervalMs: "1000", timeoutMs: "2000", enabled: true })

export interface PollerPanelProps {
  /** The streams a poller may fetch for. */
  readonly streams: readonly RealtimeStreamResponseJson[]
}

/** The pollers of this host, and the form that sets one up. */
export function PollerPanel({ streams }: PollerPanelProps): ReactElement {
  const client = useGatewayClient()
  const [attempt, setAttempt] = useState(0)
  const [pollers, setPollers] = useState<readonly RealtimePollerResponseJson[] | null>(null)
  const [readFailure, setReadFailure] = useState<Failure>(null)
  const [draft, setDraft] = useState<Draft>(blankDraft)
  const [headers, setHeaders] = useState<readonly HeaderRow[]>([{ name: "", value: "" }])
  const [removing, setRemoving] = useState<string | null>(null)
  const [actionFailure, setActionFailure] = useState<Failure>(null)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    let current = true
    setReadFailure(null)
    fetchPollers(client).then(
      (answer) => {
        if (current) {
          setPollers(answer)
        }
      },
      (error: unknown) => {
        if (current) {
          setReadFailure(error)
          setPollers(null)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, attempt])

  const set = (field: "pollerId" | "streamId" | "url" | "intervalMs" | "timeoutMs", value: string): void => {
    setDraft((current) => ({ ...current, [field]: value }))
  }

  const create = (): void => {
    setActionFailure(null)
    setNotice(null)
    const config: RealtimePollerConfigJson = {
      poller_id: draft.pollerId.trim(),
      stream_id: draft.streamId,
      url: draft.url.trim(),
      poll_interval_ms: Number(draft.intervalMs),
      timeout_ms: Number(draft.timeoutMs),
      headers: Object.fromEntries(headers.filter((header) => header.name.trim() !== "").map((header) => [header.name.trim(), header.value])),
      enabled: draft.enabled,
    }
    savePoller(client, config).then(
      (stored) => {
        // What was typed as a secret is let go at once: the form is emptied, headers first.
        setDraft(blankDraft())
        setHeaders([{ name: "", value: "" }])
        setNotice(`已建立拉取器 ${stored.poller_id}。`)
        setAttempt((tries) => tries + 1)
      },
      (error: unknown) => {
        setActionFailure(error)
      },
    )
  }

  const remove = (pollerId: string): void => {
    setRemoving(pollerId)
    setActionFailure(null)
    setNotice(null)
    deletePoller(client, pollerId).then(
      () => {
        setRemoving(null)
        setNotice(`已移除拉取器 ${pollerId}；它为之拉取的数据流保持不变。`)
        setAttempt((tries) => tries + 1)
      },
      (error: unknown) => {
        setRemoving(null)
        setActionFailure(error)
      },
    )
  }

  return (
    <Panel
      label="拉取器"
      description="拉取器让网关按固定周期从一个地址读取数据流的事件，仅管理员可用。网关只接受公网地址，回环、内网与链路本地地址都会被拒绝。"
      extra={
        <Button variant="ghost" size="sm" onClick={() => setAttempt((tries) => tries + 1)}>
          重新读取
        </Button>
      }
    >
      {readFailure !== null && <ErrorNotice error={readFailure} headline="无法读取拉取器：" onRetry={() => setAttempt((tries) => tries + 1)} />}
      {pollers === null && readFailure === null && <LoadingNotice label="正在读取拉取器…" />}
      {pollers !== null &&
        (pollers.length === 0 ? (
          <p className="text-sm leading-6 text-muted-foreground">没有拉取器。</p>
        ) : (
          <DataTable caption="拉取器表" bare columns={["ID", "数据流", "地址", "周期（ms）", "超时（ms）", "请求头", "状态", ""]} tableClassName="text-xs">
            {pollers.map((poller) => (
              <tr key={poller.poller_id}>
                <td className="font-mono">{poller.poller_id}</td>
                <td className="font-mono">{poller.stream_id}</td>
                <td className="max-w-72 truncate font-mono" title={poller.url}>
                  {poller.url}
                </td>
                <td className="cell-number">{poller.poll_interval_ms}</td>
                <td className="cell-number">{poller.timeout_ms}</td>
                <td>
                  <span className="flex flex-wrap gap-1">
                    {poller.header_names.length === 0 && <span className="text-muted-foreground">—</span>}
                    {poller.header_names.map((name) => (
                      <Badge key={name}>{name}</Badge>
                    ))}
                  </span>
                </td>
                <td>
                  <StatusTag tone={poller.enabled ? "success" : "neutral"}>{poller.enabled ? "启用" : "停用"}</StatusTag>
                </td>
                <td className="text-right">
                  <Button variant="ghost" size="sm" loading={removing === poller.poller_id} disabled={removing !== null} aria-label={`移除拉取器 ${poller.poller_id}`} onClick={() => remove(poller.poller_id)}>
                    移除
                  </Button>
                </td>
              </tr>
            ))}
          </DataTable>
        ))}
      {notice !== null && <SuccessNotice>{notice}</SuccessNotice>}
      {actionFailure !== null && <ErrorNotice error={actionFailure} headline="网关拒绝了这个拉取器：" />}

      <form
        className="grid gap-x-6 gap-y-4 md:grid-cols-2"
        onSubmit={(event) => {
          event.preventDefault()
          create()
        }}
      >
        <LabeledField label="拉取器 ID" hint="拉取器的编号。">
          <Input value={draft.pollerId} required onChange={(event) => set("pollerId", event.target.value)} />
        </LabeledField>
        <LabeledField label="拉取的数据流" hint="读到的事件进入这条数据流。">
          <SelectBox value={draft.streamId} required onChange={(event) => set("streamId", event.target.value)}>
            <option value="">选择数据流</option>
            {streams.map((stream) => (
              <option key={stream.config.stream_id} value={stream.config.stream_id}>
                {stream.config.name === "" ? stream.config.stream_id : stream.config.name}
              </option>
            ))}
          </SelectBox>
        </LabeledField>
        <LabeledField label="拉取地址" hint="http 或 https 地址；必须是公网主机。">
          <Input type="url" value={draft.url} required onChange={(event) => set("url", event.target.value)} />
        </LabeledField>
        <div className="grid grid-cols-2 gap-4">
          <LabeledField label="拉取周期（毫秒）" hint="每隔多久读取一次。">
            <Input type="number" inputMode="numeric" value={draft.intervalMs} required onChange={(event) => set("intervalMs", event.target.value)} />
          </LabeledField>
          <LabeledField label="超时（毫秒）">
            <Input type="number" inputMode="numeric" value={draft.timeoutMs} required onChange={(event) => set("timeoutMs", event.target.value)} />
          </LabeledField>
        </div>
        <div className="flex items-end pb-2">
          <CheckField label="启用" checked={draft.enabled} onChange={(enabled) => setDraft((current) => ({ ...current, enabled }))} />
        </div>
        <div className="flex flex-col gap-2 md:col-span-2">
          <p className="text-sm font-medium text-foreground">随请求发送的请求头</p>
          {headers.map((header, index) => (
            <div key={index} className="grid grid-cols-2 gap-3">
              <Input
                aria-label={`请求头 ${index + 1} 的名称`}
                placeholder="名称，如 Authorization"
                value={header.name}
                onChange={(event) => setHeaders((rows) => rows.map((row, at) => (at === index ? { ...row, name: event.target.value } : row)))}
              />
              <Input
                type="password"
                aria-label={`请求头 ${index + 1} 的值`}
                placeholder="值（不会显示）"
                autoComplete="off"
                value={header.value}
                onChange={(event) => setHeaders((rows) => rows.map((row, at) => (at === index ? { ...row, value: event.target.value } : row)))}
              />
            </div>
          ))}
          <div>
            <Button variant="outline" size="sm" onClick={() => setHeaders((rows) => [...rows, { name: "", value: "" }])}>
              添加请求头
            </Button>
          </div>
          <p className="text-xs leading-5 text-muted-foreground">请求头的值是机密：发送后即清空，网关的回答里只有请求头的名称。</p>
        </div>
        <div className="md:col-span-2">
          <Button type="submit">新建拉取器</Button>
        </div>
      </form>
    </Panel>
  )
}
