/**
 * The streams a user may read, and the form that configures one (feature 61): where its events come
 * from, how long an event stays current, and its Binding Map — the one mapping that says which node
 * of the scenario a collector's own name for a thing stands for.
 *
 * The gateway decides whether a configuration holds. The form sends what the contract asks and
 * shows what the gateway answered; it joins nothing itself.
 */

import { useEffect, useState } from "react"
import type { ReactElement } from "react"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { Button, CheckField, Input, LabeledField, Panel, SelectBox, SuccessNotice } from "../../ui/kit"
import type { RealtimeStreamConfigJson, RealtimeStreamResponseJson } from "../api/types"
import { saveStream } from "./realtimeApi"

/** What the form holds for one new stream, as text and switches. */
interface Draft {
  readonly streamId: string
  readonly name: string
  readonly sourceKind: RealtimeStreamConfigJson["source_kind"]
  readonly staleAfterMs: string
  readonly futureToleranceMs: string
  readonly bindingMap: string
  readonly enabled: boolean
}

const EMPTY_BINDING_MAP = '{\n  "raw_to_node_id": {},\n  "raw_to_interface_id": {},\n  "raw_time_origin_iso": ""\n}'

const EMPTY_DRAFT: Draft = {
  streamId: "",
  name: "",
  sourceKind: "live_field",
  staleAfterMs: "10000",
  futureToleranceMs: "0",
  bindingMap: EMPTY_BINDING_MAP,
  enabled: true,
}

/** The blank binding map, written out again as the form shows it when it is emptied. */
function emptyDraft(): Draft {
  return { ...EMPTY_DRAFT, bindingMap: EMPTY_BINDING_MAP }
}

/** A draft as the gateway's contract asks for it, or the one sentence on what is wrong with it. */
export function configOfDraft(draft: Draft): { readonly ok: true; readonly config: RealtimeStreamConfigJson } | { readonly ok: false; readonly problem: string } {
  const streamId = draft.streamId.trim()
  if (streamId === "") {
    return { ok: false, problem: "数据流 ID 不能为空。" }
  }
  const staleAfterMs = Number(draft.staleAfterMs)
  if (draft.staleAfterMs.trim() === "" || !Number.isFinite(staleAfterMs) || staleAfterMs <= 0) {
    return { ok: false, problem: "多久算过期必须是大于 0 的毫秒数。" }
  }
  const futureToleranceMs = Number(draft.futureToleranceMs)
  if (draft.futureToleranceMs.trim() === "" || !Number.isFinite(futureToleranceMs) || futureToleranceMs < 0) {
    return { ok: false, problem: "未来容差必须是 0 或更大的毫秒数。" }
  }
  let bindingMap: unknown
  try {
    bindingMap = JSON.parse(draft.bindingMap)
  } catch {
    return { ok: false, problem: "绑定映射必须是一个 JSON 对象。" }
  }
  if (typeof bindingMap !== "object" || bindingMap === null || Array.isArray(bindingMap)) {
    return { ok: false, problem: "绑定映射必须是一个 JSON 对象。" }
  }
  return {
    ok: true,
    config: {
      stream_id: streamId,
      name: draft.name.trim(),
      source_kind: draft.sourceKind,
      binding_map: bindingMap as RealtimeStreamConfigJson["binding_map"],
      stale_after_ms: staleAfterMs,
      future_tolerance_ms: futureToleranceMs,
      enabled: draft.enabled,
    },
  }
}

export interface StreamConfigPanelProps {
  readonly streams: readonly RealtimeStreamResponseJson[] | null
  readonly failure: unknown
  /** The stream followed; empty when none is. */
  readonly value: string
  readonly onSelect: (streamId: string) => void
  readonly onSaved: (stream: RealtimeStreamResponseJson) => void
  readonly onReload: () => void
}

/** The streams a user may read, and the form that configures another. */
export function StreamConfigPanel({ streams, failure, value, onSelect, onSaved, onReload }: StreamConfigPanelProps): ReactElement {
  const client = useGatewayClient()
  const [draft, setDraft] = useState<Draft>(emptyDraft)
  const [saving, setSaving] = useState(false)
  const [saveFailure, setSaveFailure] = useState<unknown>(null)
  const [problem, setProblem] = useState<string | null>(null)
  const [saved, setSaved] = useState<string | null>(null)

  // A form that sent nothing wrong shows no problem until it is sent once more.
  useEffect(() => {
    setProblem(null)
  }, [draft])

  const set = (field: keyof Draft, text: string): void => {
    setDraft((current) => ({ ...current, [field]: text }))
  }

  const submit = (): void => {
    const config = configOfDraft(draft)
    if (!config.ok) {
      setProblem(config.problem)
      return
    }
    setSaving(true)
    setSaveFailure(null)
    setSaved(null)
    saveStream(client, config.config).then(
      (answer) => {
        setSaving(false)
        setSaved(answer.config.stream_id)
        setDraft(emptyDraft())
        onSaved(answer)
      },
      (error: unknown) => {
        setSaving(false)
        setSaveFailure(error)
      },
    )
  }

  return (
    <Panel
      label="数据流配置"
      description="一条数据流按它的绑定映射把采集器的编号对应到场景里的节点；事件超过有效期算过期，超前网关时钟太多算未来。"
      extra={
        <Button variant="ghost" size="sm" onClick={onReload}>
          刷新列表
        </Button>
      }
    >
      {failure !== null && <ErrorNotice error={failure} headline="无法读取数据流列表：" onRetry={onReload} />}
      {streams === null && failure === null && <LoadingNotice label="正在读取数据流…" />}
      {streams !== null && (
        <LabeledField label="数据流" hint="要推送事件或订阅实时数据的数据流。">
          <SelectBox value={value} onChange={(event) => onSelect(event.target.value)}>
            {streams.length === 0 && <option value="">还没有数据流</option>}
            {streams.map((stream) => (
              <option key={stream.config.stream_id} value={stream.config.stream_id}>
                {stream.config.name === "" ? stream.config.stream_id : stream.config.name}
              </option>
            ))}
          </SelectBox>
        </LabeledField>
      )}
      <form
        className="grid gap-x-6 gap-y-4 md:grid-cols-2"
        onSubmit={(event) => {
          event.preventDefault()
          submit()
        }}
      >
        <LabeledField label="数据流 ID" hint="数据流的编号，推送与订阅都用它。">
          <Input value={draft.streamId} required onChange={(event) => set("streamId", event.target.value)} />
        </LabeledField>
        <LabeledField label="名称" hint="页面上的叫法；留空时显示编号。">
          <Input value={draft.name} onChange={(event) => set("name", event.target.value)} />
        </LabeledField>
        <LabeledField label="事件来源" hint="现场实时上报，或导入的事件文件回放。">
          <SelectBox value={draft.sourceKind} onChange={(event) => set("sourceKind", event.target.value)}>
            <option value="live_field">现场实时</option>
            <option value="replay">回放</option>
          </SelectBox>
        </LabeledField>
        <LabeledField label="多久算过期（毫秒）" hint="事件比这更早，平台把它记为过期。">
          <Input type="number" inputMode="numeric" value={draft.staleAfterMs} onChange={(event) => set("staleAfterMs", event.target.value)} />
        </LabeledField>
        <LabeledField label="未来容差（毫秒）" hint="事件比网关时钟超前更多时，平台把它记为未来。">
          <Input type="number" inputMode="numeric" value={draft.futureToleranceMs} onChange={(event) => set("futureToleranceMs", event.target.value)} />
        </LabeledField>
        <div className="flex items-end pb-2">
          <CheckField label="启用" checked={draft.enabled} onChange={(enabled) => setDraft((current) => ({ ...current, enabled }))} />
        </div>
        <LabeledField
          label="绑定映射（JSON）"
          hint="raw_to_node_id 把采集器的对象编号对应到节点，raw_to_interface_id 对应到射频接口；写了任何一条，没写到的对象就会被拒绝。"
          className="md:col-span-2"
        >
          <textarea
            className="flex w-full min-w-0 rounded-md border border-input bg-card px-3 py-2 font-mono text-xs leading-5 text-foreground shadow-xs"
            rows={5}
            value={draft.bindingMap}
            onChange={(event) => set("bindingMap", event.target.value)}
          />
        </LabeledField>
        <div className="flex flex-col gap-3 md:col-span-2">
          {problem !== null && (
            <p role="alert" className="text-sm leading-6 text-destructive">
              {problem}
            </p>
          )}
          {saveFailure !== null && <ErrorNotice error={saveFailure} headline="网关拒绝了这个数据流：" />}
          {saved !== null && <SuccessNotice>已保存数据流 {saved}，现在可以推送事件或订阅它的实时数据。</SuccessNotice>}
          <div className="flex justify-end">
            <Button type="submit" loading={saving}>
              保存数据流
            </Button>
          </div>
        </div>
      </form>
    </Panel>
  )
}
