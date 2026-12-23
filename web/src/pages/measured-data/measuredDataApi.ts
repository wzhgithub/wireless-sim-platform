/**
 * The 实测数据 domain: the gateway's data-asset answers as the console reads
 * them, the paths the assets list at and an asset's file downloads from, the
 * upload that turns one raw export into the user's asset — a multipart POST the
 * JSON-only gateway client cannot send, so this module speaks it itself with the
 * same credentials, the same CSRF header and the same typed errors — and the
 * Chinese names and sentences a user sees. The shape mirrors
 * `wsim/contracts/gateway_api.py` (`AssetSummary`); the adapters are the ones
 * `wsim.cli.main.BUILTIN_ADAPTERS` names plus a registered plugin's id.
 */

import {
  GatewayError,
  GatewayUnreachableError,
  NotSignedInError,
} from "../../api/gatewayClient"
import type { GatewayClient } from "../../api/gatewayClient"
import { errorMessageOf } from "../../results/RequestStates"

// -- shapes -------------------------------------------------------------------

/** One ingested data asset, as GET /api/v1/assets answers it. */
export interface AssetSummaryJson {
  readonly asset_id: string
  readonly version: string
  readonly kind: string
  readonly sha256: string
  /** The user the asset belongs to; null for one ingested from the command line. */
  readonly owner_user_id: string | null
  /** When the asset was ingested, as UTC ISO-8601 text. */
  readonly created_at: string
  readonly has_reference_signal_power_s: boolean
  readonly has_noise_plus_interference: boolean
  readonly has_full_psd: boolean
  /** Whether the asset carries what a measured SINR trace needs. */
  readonly usable_as_measured_sinr_trace: boolean
}

// -- paths --------------------------------------------------------------------

/** The gateway path of the assets listing. */
export function assetsPath(): string {
  return "/api/v1/assets"
}

/** The gateway path that serves one asset's canonical Parquet file as a download. */
export function assetDownloadPath(assetId: string, version: string): string {
  return `/api/v1/assets/${assetId}/versions/${version}/file`
}

// -- requests -----------------------------------------------------------------

/** The user's assets (an administrator's: every asset of the host), ordered by id and version. */
export async function fetchAssets(client: GatewayClient): Promise<AssetSummaryJson[]> {
  return client.request<AssetSummaryJson[]>("GET", assetsPath())
}

// -- the upload ----------------------------------------------------------------

/** One data adapter the gateway ingests a raw export with, and what it is for. */
export interface AdapterOption {
  /** The name the gateway knows the adapter by. */
  readonly value: string
  /** The adapter's Chinese name. */
  readonly label: string
  /** One sentence on what the adapter reads. */
  readonly purpose: string
}

/** The adapters the page offers: the gateway's built-ins and its example plugin. */
export const ADAPTER_OPTIONS: readonly AdapterOption[] = [
  {
    value: "trajectory_attitude",
    label: "轨迹与姿态",
    purpose: "导入记录节点位置和姿态随时间变化的数据。",
  },
  {
    value: "link_loss_or_snr",
    label: "链路损耗或信噪比",
    purpose: "导入记录链路损耗或信噪比序列的数据。",
  },
  {
    value: "interference_psd",
    label: "干扰功率谱密度",
    purpose: "导入记录干扰信号功率谱密度的数据。",
  },
  {
    value: "per_bler_table",
    label: "误包率表",
    purpose: "导入按 SINR 给出误包率的表格数据。",
  },
  {
    value: "plugins_examples.vendor_telemetry",
    label: "供应商遥测（示例插件）",
    purpose: "导入厂商设备导出的遥测数据，来自平台的示例插件。",
  },
]

/** The adapter with one id, for the table's kind column and the select's default. */
export function adapterOptionOf(value: string): AdapterOption {
  return (
    ADAPTER_OPTIONS.find((option) => option.value === value) ?? {
      value,
      label: value,
      purpose: "",
    }
  )
}

/** The Chinese name of an asset's kind, as the ingest recorded it. */
export function assetKindLabel(kind: string): string {
  return adapterOptionOf(kind).label
}

/** The upload form's drafts, before the multipart request is built out of them. */
export interface AssetUploadDraft {
  readonly file: File | null
  readonly adapter: string
  readonly assetId: string
  readonly version: string
  /** The Binding Map as JSON text, as the user typed it. */
  readonly bindingMapJson: string
  /** The data alignment policy as JSON text; empty when the default policy is wanted. */
  readonly alignmentJson: string
}

/** How big one uploaded file may be: the gateway's own limit, 256 MiB. */
export const MAX_UPLOAD_BYTES = 256 * 1024 * 1024

/**
 * Whether the form is ready to send. Every problem is one Chinese sentence of
 * the console's own, checked before any request leaves the page.
 */
export function uploadDraftError(draft: AssetUploadDraft): string | null {
  if (draft.file === null) {
    return "请选择要上传的实测数据文件。"
  }
  if (draft.adapter.trim() === "") {
    return "请选择数据适配器。"
  }
  if (draft.assetId.trim() === "") {
    return "请填写数据资产编号。"
  }
  if (draft.version.trim() === "") {
    return "请填写数据资产的版本。"
  }
  if (!isJsonObjectText(draft.bindingMapJson)) {
    return "绑定映射必须是一段 JSON 文本（一个键值映射）。"
  }
  if (draft.alignmentJson.trim() !== "" && !isJsonObjectText(draft.alignmentJson)) {
    return "对齐策略必须是一段 JSON 文本（一个键值映射），或者留空使用默认策略。"
  }
  return null
}

function isJsonObjectText(text: string): boolean {
  try {
    const parsed: unknown = JSON.parse(text)
    return typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)
  } catch {
    return false
  }
}

/** Sends one upload as the gateway's multipart form and answers the new asset's summary. */
export async function uploadAsset(
  fetchImpl: typeof fetch,
  draft: AssetUploadDraft,
): Promise<AssetSummaryJson> {
  const body = new FormData()
  body.append("file", draft.file!, draft.file!.name)
  body.append("adapter", draft.adapter)
  body.append("asset_id", draft.assetId)
  body.append("version", draft.version)
  body.append("binding_map", draft.bindingMapJson)
  if (draft.alignmentJson.trim() !== "") {
    body.append("alignment", draft.alignmentJson)
  }
  let response: Response
  try {
    response = await fetchImpl(assetsPath(), {
      method: "POST",
      credentials: "include",
      headers: { "X-CSRF-Token": "wsim-console" },
      body,
    })
  } catch {
    throw new GatewayUnreachableError()
  }
  if (!response.ok) {
    throw await refusalFrom(response)
  }
  return (await response.json()) as AssetSummaryJson
}

/** Turns one refusal into the same typed errors the gateway client answers with. */
async function refusalFrom(response: Response): Promise<GatewayError> {
  let envelope: Record<string, unknown> | null = null
  try {
    const parsed: unknown = await response.json()
    if (typeof parsed === "object" && parsed !== null) {
      envelope = parsed as Record<string, unknown>
    }
  } catch {
    envelope = null
  }
  const code = typeof envelope?.["error_code"] === "string" ? envelope["error_code"] : ""
  const message =
    typeof envelope?.["message"] === "string" ? envelope["message"] : `the gateway answered HTTP ${response.status}`
  const details =
    typeof envelope?.["details"] === "object" && envelope?.["details"] !== null
      ? (envelope["details"] as Record<string, unknown>)
      : {}
  if (response.status === 401) {
    return new NotSignedInError(response.status, code, message, details)
  }
  return new GatewayError(response.status, code, message, details)
}

// -- the sentences an upload's refusal is shown with -----------------------------

/**
 * One Chinese sentence of the console's own for whatever an upload met: the
 * gateway's refusals of an upload each name their reason — a malformed export,
 * a file too large, an id and version that already exist, an adapter the
 * gateway does not know — and the gateway's own message travels along as detail.
 */
export function uploadRefusalMessage(error: unknown): string {
  if (error instanceof GatewayError) {
    const reason = error.details["reason"]
    if (error.status === 400 && reason === "file_too_large") {
      return "文件太大：超过网关允许的上传上限（256 MiB），没有写入存储。"
    }
    if (error.status === 400 && reason === "invalid_binding_map") {
      return "绑定映射不是网关能读取的 JSON。"
    }
    if (error.status === 400 && reason === "invalid_alignment") {
      return "对齐策略不是网关能读取的 JSON。"
    }
    if (error.status === 400) {
      return "实测数据没有被导入：网关拒绝了这次上传。"
    }
    if (error.status === 404) {
      return "网关不认识这个数据适配器。"
    }
    if (error.status === 409 && reason === "duplicate_content") {
      // The platform keeps one copy of a file: the same bytes are one asset, whoever uploads
      // them. This upload's bytes make an asset that is somebody else's; the gateway does not
      // say whose, as it does not for any other user's record.
      return "同样内容的实测数据已经存在，内容不可更改：平台对同一份文件只保留一份。"
    }
    if (error.status === 409) {
      return "这个编号和版本的实测数据已经存在，内容不可更改。"
    }
    if (error.status === 422) {
      return "实测数据没有通过适配器的检查。"
    }
    if (error.status === 403) {
      return "此操作需要管理员权限。"
    }
  }
  return errorMessageOf(error)
}
