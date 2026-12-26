import { Fragment, useCallback, useEffect, useRef, useState } from "react"
import type { ReactElement } from "react"
import { GatewayError, GatewayUnreachableError, NotSignedInError } from "../../api/gatewayClient"
import type { SignedInUser } from "../../api/gatewayClient"
import { EmptyNotice, LoadingNotice } from "../../results/RequestStates"
import { useGatewayClient } from "../../session/SessionContext"
import {
  AlertNotice,
  Button,
  DataTable,
  DescriptionList,
  LabeledField,
  PageHeader,
  SelectBox,
  StatusTag,
} from "../../ui/kit"
import {
  AUDIT_ACTIONS,
  actionLabel,
  detailKeyLabel,
  detailValueText,
  loadAuditPage,
  outcomeLabel,
} from "./auditApi"
import type { AuditRecord } from "./auditApi"
import { formatTimestamp } from "./timeFormat"
import { cn } from "../../lib/utils"
import "./audit.css"

/**
 * The 审计记录 page, an administrator's alone: the audit records newest first,
 * as a table of the time, the operator, the action and the outcome, each
 * record's detail one opening away. It filters by operator and by action, and
 * pages through the older records the way the gateway pages — by the previous
 * page's last record id. The records are append-only: the page offers no
 * export and nothing that changes or removes a record, and it says so.
 *
 * The page is built from the console's parts: its heading, then the records in
 * one card whose first line holds the two filters and, at its end, the way to
 * reload — a hairline sets that line over the table — with the shared loading
 * and empty notices, and a status for each record's outcome. A record's way to
 * its detail is a quiet word in its row, so many rows fit a screen. A refused request
 * keeps its own `role="alert"` — the page's sentence and the gateway's detail in one
 * alert, with the 重试 inside it — because this page, not the console shell,
 * is what the user must hear from.
 */

const DEFAULT_PAGE_SIZE = 50

export interface AuditPageProps {
  /** How many records one page answers; the gateway allows 1..1000. */
  readonly pageSize?: number
}

export function AuditPage({ pageSize = DEFAULT_PAGE_SIZE }: AuditPageProps): ReactElement {
  const client = useGatewayClient()
  const [users, setUsers] = useState<SignedInUser[] | null>(null)
  const [usersFailed, setUsersFailed] = useState(false)
  const [userId, setUserId] = useState("")
  const [action, setAction] = useState("")
  const [records, setRecords] = useState<AuditRecord[]>([])
  const [initial, setInitial] = useState(true)
  const [failed, setFailed] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [loadingMore, setLoadingMore] = useState(false)
  const [hasMore, setHasMore] = useState(false)
  const [openId, setOpenId] = useState<number | null>(null)
  const requestSeq = useRef(0)
  const olderFailed = useRef(false)

  const describe = useCallback((caught: unknown): string => {
    if (caught instanceof GatewayError && caught.message !== "") {
      return `审计记录加载失败。${caught.message}`
    }
    return "审计记录加载失败。"
  }, [])

  const loadFirstPage = useCallback(async (): Promise<void> => {
    const seq = requestSeq.current + 1
    requestSeq.current = seq
    olderFailed.current = false
    setInitial(true)
    setFailed(false)
    setError(null)
    try {
      const page = await loadAuditPage(client, { userId, action, limit: pageSize })
      if (requestSeq.current !== seq) {
        return
      }
      setRecords(page)
      setHasMore(page.length === pageSize)
      setOpenId(null)
    } catch (caught) {
      if (caught instanceof NotSignedInError || caught instanceof GatewayUnreachableError) {
        return
      }
      if (requestSeq.current !== seq) {
        return
      }
      setFailed(true)
      setError(describe(caught))
    } finally {
      if (requestSeq.current === seq) {
        setInitial(false)
      }
    }
  }, [client, userId, action, pageSize, describe])

  const loadOlder = useCallback(async (): Promise<void> => {
    const last = records[records.length - 1]
    if (last === undefined || loadingMore) {
      return
    }
    setLoadingMore(true)
    olderFailed.current = true
    try {
      const page = await loadAuditPage(client, { userId, action, limit: pageSize, before: last.record_id })
      setRecords((current) => [...current, ...page])
      setHasMore(page.length === pageSize)
      setFailed(false)
      setError(null)
      olderFailed.current = false
    } catch (caught) {
      if (caught instanceof NotSignedInError || caught instanceof GatewayUnreachableError) {
        return
      }
      setFailed(true)
      setError(describe(caught))
    } finally {
      setLoadingMore(false)
    }
  }, [client, records, userId, action, pageSize, describe, loadingMore])

  const retry = useCallback((): void => {
    if (olderFailed.current && records.length > 0) {
      void loadOlder()
    } else {
      void loadFirstPage()
    }
  }, [loadOlder, loadFirstPage, records.length])

  useEffect(() => {
    void loadFirstPage()
  }, [loadFirstPage])

  useEffect(() => {
    let cancelled = false
    async function loadUsers(): Promise<void> {
      try {
        const list = await client.request<SignedInUser[]>("GET", "/api/v1/users")
        if (!cancelled) {
          setUsers(list)
          setUsersFailed(false)
        }
      } catch (caught) {
        if (cancelled || caught instanceof NotSignedInError || caught instanceof GatewayUnreachableError) {
          return
        }
        setUsersFailed(true)
      }
    }
    void loadUsers()
    return () => {
      cancelled = true
    }
  }, [client])

  const usernameOf = (id: string | null): string => {
    if (id === null) {
      return "未知操作人"
    }
    return users?.find((user) => user.user_id === id)?.username ?? id
  }

  return (
    <section className="audit-page flex flex-col gap-6">
      <PageHeader
        title="审计记录"
        description="记录按时间倒序显示。审计记录只允许追加，任何人都不能在这里修改或删除记录。"
      />
      {/* The filters and the records are one card: the two choices and the way to reload on the
          card's first line, the records under them. */}
      <div className="min-w-0 overflow-hidden rounded-panel border border-border bg-card shadow-card">
        <div className={cn("flex flex-wrap items-end gap-x-4 gap-y-3 px-5 py-3", records.length > 0 && "border-b border-border")}>
          <LabeledField label="操作人" className="audit-filter">
            <SelectBox value={userId} onChange={(event) => setUserId(event.target.value)}>
              <option value="">全部用户</option>
              {(users ?? []).map((user) => (
                <option key={user.user_id} value={user.user_id}>
                  {user.username}
                </option>
              ))}
            </SelectBox>
          </LabeledField>
          <LabeledField label="操作类型" className="audit-filter">
            <SelectBox value={action} onChange={(event) => setAction(event.target.value)}>
              <option value="">全部操作</option>
              {AUDIT_ACTIONS.map((entry) => (
                <option key={entry.id} value={entry.id}>
                  {entry.label}
                </option>
              ))}
            </SelectBox>
          </LabeledField>
          <Button variant="outline" className="audit-reload" onClick={() => void loadFirstPage()}>
            重新加载
          </Button>
        </div>
        {records.length > 0 && (
          <DataTable
            bare
            caption="审计记录"
            columns={[
              { label: "时间", className: "w-44" },
              { label: "操作人", className: "w-28" },
              { label: "操作", className: "w-36" },
              { label: "结果", className: "w-24" },
              { label: "明细", className: "w-20" },
            ]}
          >
            {records.map((record) => (
              <AuditRecordRow
                key={record.record_id}
                record={record}
                open={openId === record.record_id}
                operator={usernameOf(record.user_id)}
                onToggle={() => setOpenId(openId === record.record_id ? null : record.record_id)}
              />
            ))}
          </DataTable>
        )}
      </div>
      {usersFailed && <p className="audit-note">用户名单加载失败，操作人将以其标识显示。</p>}
      {error !== null && (
        <AlertNotice onRetry={retry}>
          <p>{error}</p>
        </AlertNotice>
      )}
      {initial && <LoadingNotice label="正在加载审计记录…" />}
      {!initial && !failed && records.length === 0 && (
        <EmptyNotice title="没有符合条件的审计记录。" hint="换一个操作人或操作类型，再重新加载。" />
      )}
      {records.length > 0 && hasMore && (
        <div className="page-actions">
          <Button variant="outline" onClick={() => void loadOlder()} loading={loadingMore}>
            加载更早的记录
          </Button>
        </div>
      )}
    </section>
  )
}

/** The colour a record's outcome is shown in; an identifier the console does not know stays neutral. */
function outcomeToneOf(outcome: string): "success" | "error" | "neutral" {
  if (outcome === "success") {
    return "success"
  }
  if (outcome === "failure") {
    return "error"
  }
  return "neutral"
}

/** One record of the listing: its row, and the detail it opens beneath itself. */
function AuditRecordRow({
  record,
  open,
  operator,
  onToggle,
}: {
  readonly record: AuditRecord
  readonly open: boolean
  readonly operator: string
  readonly onToggle: () => void
}): ReactElement {
  return (
    <Fragment>
      <tr>
        <td className="audit-time">{formatTimestamp(record.occurred_at)}</td>
        <td>{operator}</td>
        <td>{actionLabel(record.action)}</td>
        <td>
          <StatusTag tone={outcomeToneOf(record.outcome)}>{outcomeLabel(record.outcome)}</StatusTag>
        </td>
        <td>
          {/* A quiet word: a record's row stays one compact line until it is opened. */}
          <Button
            size="sm"
            variant="ghost"
            className="h-7 px-2.5"
            aria-expanded={open}
            aria-controls={`audit-detail-${record.record_id}`}
            onClick={onToggle}
          >
            {open ? "收起" : "查看"}
          </Button>
        </td>
      </tr>
      {open && (
        <tr className="audit-detail-row">
          <td colSpan={5}>
            <div id={`audit-detail-${record.record_id}`}>
              <DescriptionList
                className="audit-detail"
                items={[
                  { label: "记录编号", content: record.record_id },
                  { label: "操作标识", content: record.action },
                  { label: "结果标识", content: record.outcome },
                  { label: "操作人标识", content: record.user_id ?? "（无）" },
                  // Each detail row carries its record's own key: two of the record's
                  // keys can wear the same label, and the label alone would collide.
                  ...Object.entries(record.detail).map(([key, value]) => ({
                    key: `detail:${key}`,
                    label: detailKeyLabel(key),
                    content: detailValueText(value),
                  })),
                ]}
              />
            </div>
          </td>
        </tr>
      )}
    </Fragment>
  )
}
