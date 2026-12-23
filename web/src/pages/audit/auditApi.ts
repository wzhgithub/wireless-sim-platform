/**
 * The 审计记录 page's one gateway route, and the Chinese names of the actions
 * and outcomes the records carry. The gateway writes English identifiers (the
 * vocabulary of `wsim/gateway/identity.py` plus the stages' own actions); the
 * page shows a Chinese name for each and keeps the identifier as detail.
 */

import type { GatewayClient } from "../../api/gatewayClient"

/** One audit record as GET /api/v1/audit answers it. */
export interface AuditRecord {
  readonly record_id: number
  /** When the action happened, as UTC ISO-8601 text. */
  readonly occurred_at: string
  /** The acting user, or null where there is none — a sign-in that named nobody. */
  readonly user_id: string | null
  /** What was done, as an English identifier. */
  readonly action: string
  /** How it went, as an English identifier. */
  readonly outcome: string
  /** The record's own detail, as the gateway wrote it. */
  readonly detail: Readonly<Record<string, unknown>>
}

/** The actions the console names in Chinese, in the order the filter lists them. */
export const AUDIT_ACTIONS: readonly { readonly id: string; readonly label: string }[] = [
  { id: "sign_in", label: "登录" },
  { id: "sign_out", label: "退出登录" },
  { id: "create_user", label: "创建用户" },
  { id: "set_user_password", label: "重置口令" },
  { id: "set_user_active", label: "停用或启用用户" },
  { id: "set_user_admin", label: "设置管理员权限" },
  { id: "create_access_token", label: "创建访问令牌" },
  { id: "revoke_access_token", label: "撤销访问令牌" },
  { id: "bootstrap_administrator", label: "创建首个管理员" },
  { id: "submit_job", label: "提交作业" },
  { id: "ingest_asset", label: "导入实测数据" },
]

/** The outcomes the console names in Chinese. */
export const AUDIT_OUTCOMES: readonly { readonly id: string; readonly label: string }[] = [
  { id: "success", label: "成功" },
  { id: "failure", label: "失败" },
]

/** The Chinese name of an action; an identifier the console does not know shows as itself. */
export function actionLabel(action: string): string {
  return AUDIT_ACTIONS.find((entry) => entry.id === action)?.label ?? action
}

/** The Chinese name of an outcome; an identifier the console does not know shows as itself. */
export function outcomeLabel(outcome: string): string {
  return AUDIT_OUTCOMES.find((entry) => entry.id === outcome)?.label ?? outcome
}

/** The Chinese names the console gives the detail fields records commonly carry. */
const DETAIL_KEY_LABELS: Readonly<Record<string, string>> = {
  username: "用户名",
  user_id: "用户标识",
  reason: "原因",
  is_admin: "管理员",
  is_active: "启用",
  token_id: "令牌编号",
  name: "名称",
  job_id: "作业编号",
  job_kind: "作业类型",
  parent_run_id: "父运行编号",
  experiment_id: "试验编号",
  asset_id: "资产编号",
  version: "版本",
  kind: "类型",
  sha256: "内容摘要",
  assigned_jobs: "归属的作业数",
}

/** The Chinese name of one detail field, or the field's own key. */
export function detailKeyLabel(key: string): string {
  return DETAIL_KEY_LABELS[key] ?? key
}

/** How one detail value reads: 是/否 for the flags, the text itself otherwise. */
export function detailValueText(value: unknown): string {
  if (typeof value === "boolean") {
    return value ? "是" : "否"
  }
  if (value === null || value === undefined) {
    return ""
  }
  return String(value)
}

export interface AuditQuery {
  /** Only the records of this user. */
  readonly userId?: string
  /** Only the records of this action identifier. */
  readonly action?: string
  /** How many records one page answers; the gateway allows 1..1000. */
  readonly limit: number
  /** The previous page's last record id; only older records return. */
  readonly before?: number
}

/** Sends one page of audit records — the newest first, as the gateway answers. */
export async function loadAuditPage(client: GatewayClient, query: AuditQuery): Promise<AuditRecord[]> {
  const params = new URLSearchParams()
  if (query.userId !== undefined && query.userId !== "") {
    params.set("user_id", query.userId)
  }
  if (query.action !== undefined && query.action !== "") {
    params.set("action", query.action)
  }
  params.set("limit", String(query.limit))
  if (query.before !== undefined) {
    params.set("before", String(query.before))
  }
  const suffix = params.size === 0 ? "" : `?${params.toString()}`
  return client.request<AuditRecord[]>(`GET`, `/api/v1/audit${suffix}`)
}
