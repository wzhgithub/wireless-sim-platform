/**
 * What the Run Data Center works out, all of it from what the gateway answered (features 30–32,
 * 55 and 60): where a slot is numbered, which events fall in a window, how the errors of a
 * reconstruction are grouped, and what a run's manifest says about where its data comes from.
 *
 * Nothing here is a reading of its own. Each function arranges what a route answered so that a
 * page can show it, and says "—" or nothing where the answer does not say.
 */

import type { DataOriginJson, PlaybackDetailResponseJson, PlaybackFrameJson, PlaybackMetaJson } from "../api/types"
import { coverageOriginWords } from "../shared/coverageSource"
import { SLOT_SECONDS } from "../playback/PlaybackEngine"
import type { AlgorithmBenchmarkResultJson, AlgorithmMetricJson } from "../api/types"
import type { DataDictionaryFieldJson, DataDictionarySourceJson, DataRunManifestJson } from "./datacenterApi"
import type { AssetSummaryJson } from "./datacenterApi"

/**
 * The number a slot of a window carries across the run, as the engine numbers it.
 *
 * The engine numbers a slot as the clock's time over the length of a slot, so the first slot of
 * window 120 of a run in windows of 100 ms is slot 12000, not 0. Where a run kept a record of its
 * resource blocks, that record's numbers are followed when they do not lie in the window's own
 * slots (a run whose slots are shorter than a millisecond, say); where it kept none, the clock
 * alone numbers the slot.
 */
export function slotNumberOf(detail: PlaybackDetailResponseJson, slotIndex: number, windowStartS: number, slotsPerWindow: number): number {
  const firstSlot = Math.round(windowStartS / SLOT_SECONDS)
  const scheduled = [...new Set(detail.prb_allocations.map((entry) => entry.slot_index))].sort((earlier, later) => earlier - later)
  if (scheduled.length === 0) {
    return firstSlot + slotIndex
  }
  const numberedWithinTheWindow = scheduled.every((slot) => slot >= firstSlot && slot < firstSlot + slotsPerWindow)
  return numberedWithinTheWindow ? firstSlot + slotIndex : (scheduled[Math.min(slotIndex, scheduled.length - 1)] ?? firstSlot + slotIndex)
}

/** How many slots of a millisecond a window is stepped through, from the window's length. */
export function slotsPerWindowOf(windowMs: number): number {
  return Math.max(1, Math.round(windowMs / 1000 / SLOT_SECONDS))
}

/** One event of one window of a run, as the trace lists it. */
export interface WindowEvent {
  readonly simTimeS: number
  readonly kind: "handover" | "occlusion" | "interference" | "fault" | "control_decision" | "crc_failure"
  readonly nodeId: string | null
  readonly detail: string
}

/** The kinds of event a window's trace can be filtered by, and the word each is shown in. */
export const EVENT_FILTERS: readonly { readonly kind: WindowEvent["kind"]; readonly word: string }[] = [
  { kind: "handover", word: "小区切换" },
  { kind: "occlusion", word: "遮挡" },
  { kind: "crc_failure", word: "CRC 失败" },
  { kind: "interference", word: "干扰" },
  { kind: "fault", word: "故障" },
  { kind: "control_decision", word: "控制决策" },
]

/** The word an event's kind is shown in; a kind the list does not name is shown as it was given. */
export function eventWord(kind: WindowEvent["kind"]): string {
  return EVENT_FILTERS.find((filter) => filter.kind === kind)?.word ?? kind
}

/**
 * The events of one window: the moments the run's timeline marks inside it, the handovers it
 * holds, and the packets of the chosen node that failed their CRC — the hop was received and its
 * check failed, which is a failure of the PHY and never of the MAC or the route.
 */
export function windowEventsOf(meta: PlaybackMetaJson | null, frame: PlaybackFrameJson | null, detail: PlaybackDetailResponseJson | null): readonly WindowEvent[] {
  const startS = frame?.start_s ?? 0
  const stopS = frame?.stop_s ?? 0
  const marked = (meta?.events ?? [])
    .filter((event) => event.sim_time_s >= startS && event.sim_time_s < stopS)
    .map((event): WindowEvent => ({ simTimeS: event.sim_time_s, kind: event.kind, nodeId: event.node_id, detail: event.label }))
  const handovers = (frame?.handovers ?? []).map(
    (handover): WindowEvent => ({
      simTimeS: handover.sim_time_s,
      kind: "handover",
      nodeId: handover.node_id,
      detail: `${handover.previous_station_id ?? "无服务基站"} → ${handover.target_station_id}${handover.reason === "" ? "" : `（${handover.reason}）`}`,
    }),
  )
  const failedChecks = (detail?.packets ?? [])
    .filter((packet) => packet.failure_reason === "CRC_FAILED")
    .map(
      (packet): WindowEvent => ({
        simTimeS: packet.sim_time_s,
        kind: "crc_failure",
        nodeId: packet.src_node_id,
        detail: `包 ${packet.lineage.flow_packet_id} 的第 ${packet.lineage.attempt_id} 次传输未通过校验，失败原因 ${packet.failure_reason}，SINR ${packet.effective_sinr_db === null ? "—" : `${packet.effective_sinr_db.toFixed(1)} dB`}`,
      }),
    )
  return [...marked, ...handovers, ...failedChecks].sort((earlier, later) => earlier.simTimeS - later.simTimeS)
}

/** One error of one reconstruction, by the method it belongs to. */
export interface ErrorRow {
  readonly algorithmId: string
  readonly method: string
  readonly mae?: AlgorithmMetricJson
  readonly nmae?: AlgorithmMetricJson
  readonly rmse?: AlgorithmMetricJson
}

/** A mutable row while the errors are being gathered; each is read only once it is complete. */
type ErrorRowBeingMade = { -readonly [Key in keyof ErrorRow]: ErrorRow[Key] }

const ERROR_NAME = /^(?:(.+)_)?(mae|nmae|rmse)(?:_db)?$/

/**
 * The errors several algorithms reported, grouped by the method each belongs to. An algorithm
 * names an error after the method it scored (`mc_fm_mae`, `archive_queue_rmse`); an error it
 * names alone (`mae_db`, `nmae`) is its own result.
 */
export function errorRowsOf(results: readonly AlgorithmBenchmarkResultJson[]): readonly ErrorRow[] {
  const rows: ErrorRow[] = []
  for (const result of results) {
    for (const [name, metric] of Object.entries(result.metrics)) {
      const match = ERROR_NAME.exec(name)
      if (match === null) {
        continue
      }
      const method = match[1] === undefined ? "本算法" : match[1]
      const place = rows.findIndex((row) => row.algorithmId === result.algorithm_id && row.method === method)
      const before: ErrorRowBeingMade = place < 0 ? { algorithmId: result.algorithm_id, method } : { ...(rows[place] as ErrorRow) }
      before[match[2] as "mae" | "nmae" | "rmse"] = metric
      const after = before
      if (place < 0) {
        rows.push(after)
      } else {
        rows[place] = after
      }
    }
  }
  return rows
}

/** The channel authority an asset can carry: a measured SINR trace where it has what one needs, else a measured loss trace. */
export function channelAuthorityOf(asset: Pick<AssetSummaryJson, "usable_as_measured_sinr_trace">): "measured_sinr_trace" | "measured_loss_trace" {
  return asset.usable_as_measured_sinr_trace ? "measured_sinr_trace" : "measured_loss_trace"
}

/** One thing a run's data comes from, as its manifest names it. */
export interface DataSourceRow {
  readonly item: string
  readonly digest: string | null
  /** The channel authority this data can stand under; null where that is declared by the scenario's Radio Interfaces and not by the data. */
  readonly authority: "physical_model" | "measured_loss_trace" | "measured_sinr_trace" | null
  readonly note: string
}

const ENGINE_LABEL: Readonly<Record<string, string>> = { python_ref: "Python 引擎", ns3_5g_lena: "ns-3 + 5G-LENA 引擎" }

/**
 * Where a run's data comes from: its scenario, its build plan, the engine, each asset it bound,
 * each intermediate table computed for it, each trace it wrote and each control policy it locked,
 * each by the digest the manifest holds.
 *
 * The channel authority of an asset is read from the asset itself — whether it carries what a
 * measured SINR trace needs, which is a reference signal power and a noise-plus-interference
 * floor or a full PSD. A run's own output carries no authority of its own: that is declared by
 * each Radio Interface of its scenario, which the manifest does not repeat.
 */
export function dataSourceRowsOf(manifest: DataRunManifestJson, assets: readonly AssetSummaryJson[]): readonly DataSourceRow[] {
  const visible = new Map(assets.map((asset) => [asset.sha256, asset]))
  const declaredByInterfaces = null
  const rows: DataSourceRow[] = [
    { item: "场景规格", digest: manifest.scenario_canonical_digest, authority: declaredByInterfaces, note: "运行所用的场景，按规范摘要识别。" },
    { item: "构建计划", digest: manifest.build_plan_digest, authority: declaredByInterfaces, note: "场景编译成的执行计划。" },
    {
      item: "引擎",
      digest: manifest.engine_image_digest,
      authority: "physical_model",
      note: `${ENGINE_LABEL[manifest.engine_backend] ?? manifest.engine_backend}：射频接口未声明实测权威时，由它按物理模型计算信道。`,
    },
  ]
  for (const [name, digest] of Object.entries(manifest.asset_digests ?? {})) {
    const asset = visible.get(digest)
    rows.push({
      item: `实测采集数据资产 ${name}`,
      digest,
      authority: asset === undefined ? null : channelAuthorityOf(asset),
      note:
        asset === undefined
          ? "不在当前可见的资产之列，无法判断它能承载哪种信道权威。"
          : asset.usable_as_measured_sinr_trace
            ? "带有参考信号功率与噪声加干扰（或完整功率谱），可承载实测 SINR 轨迹。"
            : "没有实测 SINR 轨迹所需的全部字段，只能承载实测传播损耗轨迹。",
    })
  }
  for (const [kind, digest] of Object.entries(manifest.materialized_ir_digests ?? {})) {
    rows.push({ item: `物化中间表 ${kind}`, digest, authority: declaredByInterfaces, note: "编译期由物化插件算出的表。" })
  }
  for (const [category, digest] of Object.entries(manifest.artifact_checksums ?? {})) {
    rows.push({ item: `运行轨迹 ${category}`, digest, authority: declaredByInterfaces, note: "这次运行写下的记录。" })
  }
  for (const plugin of manifest.locked_plugins ?? []) {
    rows.push({
      item: `${plugin.kind === "control_policy" ? "控制策略插件" : "插件"} ${plugin.plugin_id}@${plugin.version}`,
      digest: plugin.manifest_sha256,
      authority: declaredByInterfaces,
      note: "运行锁定的插件版本。",
    })
  }
  return rows
}

/** The fields of a dictionary that match a search and a source: by where they lie, their type, what they say and the source they belong to. */
export function filterFields(
  fields: readonly DataDictionaryFieldJson[],
  sources: readonly DataDictionarySourceJson[],
  query: string,
  sourceId: string,
): readonly DataDictionaryFieldJson[] {
  const words = query.trim().toLowerCase()
  const titleOf = new Map(sources.map((source) => [source.source_id, source.title]))
  return fields.filter((field) => {
    if (sourceId !== "" && field.source_id !== sourceId) {
      return false
    }
    if (words === "") {
      return true
    }
    return [field.path, field.type, field.description, titleOf.get(field.source_id) ?? ""].some((word) => word.toLowerCase().includes(words))
  })
}

/** The five things that can stand behind a value, as the glossary names them under Data Origin, in Chinese. */
const ORIGIN_KIND_WORD: Readonly<Record<DataOriginJson["kind"], string>> = {
  configuration: "配置",
  geometry: "由几何推导",
  engine_statistic: "仿真引擎统计",
  collected_data: "由真实采集数据资产推导",
  network_event: "网络身份或事件",
}

/** Who computed a value, where the gateway's word for it is not a tracer's: the engine, a measurement or an estimate. */
const COMPUTER_WORD: Readonly<Record<string, string>> = { simulation_engine: "仿真引擎", measurement: "实测", estimate: "估算" }

/**
 * Who computed a value, in the console's words. A tracer is named as every page names it — the one
 * table of those words, `coverageOriginWords` — and a word the console has not heard of is written
 * as the gateway gives it.
 */
const computedByWord = (computedBy: string): string => COMPUTER_WORD[computedBy] ?? coverageOriginWords(computedBy, computedBy).computedBy

/**
 * What stands behind a field of the dictionary, in words a person reads: which of the five stands
 * behind it, who computed it, and — where another was asked and this one answered — who was asked.
 * An estimate is marked as one, so that it is never read as an exact value. Nothing stands behind a
 * field that is not a quantity, and null is answered for it.
 */
export function fieldOriginWords(origin: DataOriginJson | null): string | null {
  if (origin === null) {
    return null
  }
  const words = [ORIGIN_KIND_WORD[origin.kind]]
  if (origin.computed_by !== "") {
    const asked = origin.asked_of === null ? "" : `（请求由 ${computedByWord(origin.asked_of)} 计算，这台主机上没有它）`
    words.push(`${computedByWord(origin.computed_by)}${asked}`)
  }
  if (origin.is_estimate && origin.computed_by !== "estimate") {
    words.push("估算")
  }
  return words.join(" · ")
}

/**
 * A dictionary field as a row of a download. A sample that is a number stays a number, so that a
 * negative one is written as the number it is and not as a text a spreadsheet would guard; a
 * nested one is written as JSON, so that it stays whole. What stands behind the field is written
 * in the gateway's own words, as the rest of the row is, and in three cells left empty for a field
 * that is not a quantity.
 */
export function fieldRow(field: DataDictionaryFieldJson): readonly (string | number | boolean | null | undefined)[] {
  const value = field.sample
  const sample =
    typeof value === "number" || typeof value === "boolean"
      ? value
      : typeof value === "string"
        ? value
        : value === null || value === undefined
          ? ""
          : JSON.stringify(value)
  return [field.source_id, field.path, field.type, field.unit ?? "", field.description, sample, field.origin?.kind ?? "", field.origin?.computed_by ?? "", field.origin === null ? "" : field.origin.is_estimate]
}

/** The columns a download of the field table names, in the dictionary's own order: what stands behind a field comes last, as it does in the dictionary. */
export const FIELD_EXPORT_COLUMNS: readonly string[] = ["source_id", "path", "type", "unit", "description", "sample", "origin_kind", "origin_computed_by", "origin_is_estimate"]
