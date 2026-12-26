/**
 * The orchestration of the real job pipeline (feature 54, checklist B): the six stages a job
 * passes through in the platform — the Remote Job Gateway taking it in, the scenario and its venue
 * being compiled and checked, the Materialized IR being computed, the Simulation Engine running,
 * the traces being analysed and verified, and the RunManifest being archived — with each stage lit,
 * timed and described from the call records the platform wrote while that work was really done.
 *
 * Nothing here moves a stage on by itself. The page reads `GET /api/v1/twin/pipeline/events` and
 * draws what it answers; while the job it follows is still going it asks for the records again every
 * few seconds, and that is all a timer does here. A record's request and response are shown as the
 * gateway redacted them. One chain of records is found by a job id, a run id or a trace id.
 *
 * Scaling the job workers, pausing the queue and resuming it with the waiting jobs run in order,
 * and queueing the smallest job there is are an Administrator's alone: the gateway refuses anyone
 * else with 403 and writes the attempt down, so the page never asks for them for anyone else.
 */

import { useEffect, useId, useMemo, useRef, useState } from "react"
import type { ReactElement } from "react"
import { useSearchParams } from "react-router-dom"
import { useGatewayClient, useSession } from "../../session/SessionContext"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { Button, CheckField, DataTable, DescriptionList, EmptyState, Input, LabeledField, Panel, SelectBox, StatusTag, SuccessNotice } from "../../ui/kit"
import type { DataTableColumnLike, DescriptionItem, Tone } from "../../ui/kit"
import type { JobStageEventJson } from "../api/types"
import { jsonDocument, saveTextFile } from "../datacenter/exports"
import { formatDuration } from "../datacenter/format"
import {
  PIPELINE_STAGES,
  STAGE_WORD,
  callStatusWord,
  eventsCsv,
  jobIdsNaming,
  jobIdsOf,
  jobStateOf,
  stageRecordsOf,
  stageStateOf,
} from "./stageState"
import type { JobRecords, StageState } from "./stageState"
import {
  fetchPipelineEvents,
  fetchPipelineExportCsv,
  fetchPipelineExportJson,
  fetchSchedulerStatus,
  isUnreadableAnswer,
  patchScheduler,
  triggerDiagnosticStep,
} from "./pipelineApi"
import type { SchedulerAdminStatusJson, SchedulerPatch, TraceFilter } from "./pipelineApi"

/** How often the records of a job that is still going are read again. */
const REFRESH_INTERVAL_MS = 3000

/** The range the gateway allows for how many jobs run at once. */
const LEAST_JOB_WORKERS = 1
const MOST_JOB_WORKERS = 32

/** How many of the traced runs have their locked plugins read. */
const RUNS_READ_FOR_POLICIES = 12

/** A request the gateway refused, as the typed errors leave it. */
type Failure = unknown

const TONE_OF_STATE: Readonly<Record<StageState, Tone>> = {
  done: "success",
  running: "processing",
  failed: "error",
  waiting: "neutral",
}

/** A plugin a run locked, as its manifest lists it (`LockedPlugin`). */
export interface LockedPluginJson {
  readonly plugin_id: string
  readonly version: string
  readonly kind: string
  readonly manifest_sha256: string
  readonly dependencies_lock_hash: string
}

/** One version of a Control Policy Plugin, and the traced runs that locked it. */
export interface PolicyVersion {
  /** The version as it is offered: `plugin_id@version`. */
  readonly key: string
  readonly pluginId: string
  readonly version: string
  readonly runIds: readonly string[]
}

/** The control policies several runs locked, each version once with the runs that locked it. */
export function policyVersionsOf(locked: Readonly<Record<string, readonly LockedPluginJson[]>>): readonly PolicyVersion[] {
  const versions = new Map<string, PolicyVersion>()
  for (const [runId, plugins] of Object.entries(locked)) {
    for (const plugin of plugins) {
      if (plugin.kind !== "control_policy") {
        continue
      }
      const key = `${plugin.plugin_id}@${plugin.version}`
      const known = versions.get(key)
      versions.set(key, { key, pluginId: plugin.plugin_id, version: plugin.version, runIds: [...(known?.runIds ?? []), runId] })
    }
  }
  return [...versions.values()].sort((earlier, later) => earlier.key.localeCompare(later.key))
}

/** The six stages of the pipeline, each as the followed job's records give it. */
function PipelineStages({ records }: { readonly records: JobRecords }): ReactElement {
  const stageRecords = stageRecordsOf(records)
  return (
    <ol aria-label="作业链路的六个阶段" className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
      {PIPELINE_STAGES.map(({ stage, label, detail }, index) => {
        const record = stageRecords[index] ?? null
        const state: StageState = record === null ? "waiting" : stageStateOf(record)
        return (
          <li
            key={stage}
            data-stage={stage}
            aria-current={state === "running" ? "step" : undefined}
            className="flex min-w-0 flex-col gap-1.5 rounded-lg border border-border bg-card p-3 aria-[current=step]:border-ring aria-[current=step]:bg-link-soft"
          >
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <span className="flex size-6 shrink-0 items-center justify-center rounded-full bg-muted text-xs leading-none font-semibold text-muted-foreground">
                {index + 1}
              </span>
              <span className="min-w-0 flex-1 text-sm leading-5 font-semibold text-foreground">{label}</span>
              <StatusTag tone={TONE_OF_STATE[state]}>{STAGE_WORD[state]}</StatusTag>
            </div>
            <p className="text-xs leading-5 text-muted-foreground">{detail}</p>
            <p className="font-mono text-xs leading-5 text-muted-foreground">
              {stage}
              {record !== null && record.elapsed_ms !== null && <span className="font-sans"> · 耗时 {formatDuration(record.elapsed_ms)} ms</span>}
              {stage === "archive" && record?.run_id != null && <span className="font-sans"> · 运行 </span>}
              {stage === "archive" && record?.run_id != null && record.run_id}
            </p>
          </li>
        )
      })}
    </ol>
  )
}

/** The form that names one chain of records: by a job, by its run, or by its trace. */
function TraceForm({
  draft,
  onDraft,
  onTrace,
  onClear,
}: {
  readonly draft: Readonly<Record<"job_id" | "run_id" | "trace_id", string>>
  readonly onDraft: (field: "job_id" | "run_id" | "trace_id", value: string) => void
  readonly onTrace: () => void
  readonly onClear: () => void
}): ReactElement {
  return (
    <form
      className="grid gap-x-6 gap-y-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_minmax(0,1fr)_auto]"
      onSubmit={(event) => {
        event.preventDefault()
        onTrace()
      }}
    >
      <LabeledField label="作业 ID" hint="一次作业的编号；它的全部阶段记录由此串起。">
        <Input value={draft.job_id} onChange={(event) => onDraft("job_id", event.target.value)} />
      </LabeledField>
      <LabeledField label="运行 ID" hint="作业归档后产生的运行编号。">
        <Input value={draft.run_id} onChange={(event) => onDraft("run_id", event.target.value)} />
      </LabeledField>
      <LabeledField label="追踪编号" hint="同一次提交的全部阶段记录共用的追踪编号。">
        <Input value={draft.trace_id} onChange={(event) => onDraft("trace_id", event.target.value)} />
      </LabeledField>
      <div className="flex flex-wrap items-end gap-2">
        <Button type="submit">追踪</Button>
        <Button variant="outline" onClick={onClear}>
          清除筛选
        </Button>
      </div>
    </form>
  )
}

const CALL_COLUMNS: readonly DataTableColumnLike[] = [
  "时刻",
  "作业",
  { label: "阶段", className: "min-w-44" },
  "状态",
  { label: "接口路径", className: "min-w-40" },
  { label: "耗时", className: "cell-number" },
  "",
]

/** The call records as a log: one row for each, and the way to see what a call was given and answered. */
function CallLog({ records, onInspect }: { readonly records: readonly JobStageEventJson[]; readonly onInspect: (event: JobStageEventJson, index: number) => void }): ReactElement {
  return (
    <DataTable caption="调用记录表" bare columns={CALL_COLUMNS} tableClassName="text-xs">
      {records.map((event, index) => (
        <tr key={`${event.job_id}-${event.event_id}`}>
          <td className="whitespace-nowrap font-mono">{event.started_at}</td>
          <td className="font-mono">{event.job_id}</td>
          <td className="font-mono">{event.stage}</td>
          <td>{callStatusWord(event.status)}</td>
          <td className="font-mono">{event.api_path === "" ? "—" : event.api_path}</td>
          <td className="cell-number">{event.elapsed_ms === null ? "—" : `${formatDuration(event.elapsed_ms)} ms`}</td>
          <td className="text-right">
            <Button variant="ghost" size="sm" aria-label={`查看第 ${index + 1} 条记录的载荷`} onClick={() => onInspect(event, index)}>
              查看载荷
            </Button>
          </td>
        </tr>
      ))}
    </DataTable>
  )
}

/** One record's request and response, as the gateway redacted them. */
function PayloadInspector({ event, onClose }: { readonly event: JobStageEventJson; readonly onClose: () => void }): ReactElement {
  const items: DescriptionItem[] = [
    { label: "记录", content: <span className="font-mono text-sm">{`#${event.event_id} · ${event.job_id} · ${event.stage}`}</span> },
    { label: "接口路径", content: event.api_path === "" ? "平台内部调用" : <span className="font-mono text-sm">{event.api_path}</span> },
    { label: "开始", content: <span className="font-mono text-sm">{event.started_at}</span> },
    { label: "结束", content: <span className="font-mono text-sm">{event.finished_at ?? "尚未结束"}</span> },
    { label: "耗时", content: event.elapsed_ms === null ? "尚未测得" : `${formatDuration(event.elapsed_ms)} ms` },
  ]
  return (
    <Panel
      label="载荷详情"
      description="这一阶段被给予什么、回答了什么，按网关写入调用记录时的样子显示：凭据的值从不写入记录，只留下它被抹去的标记。"
      extra={
        <Button variant="ghost" size="sm" onClick={onClose}>
          关闭
        </Button>
      }
    >
      <DescriptionList items={items} />
      <section aria-label="脱敏后的请求" className="flex min-w-0 flex-col gap-1">
        <h3 className="text-xs leading-5 font-medium text-muted-foreground">脱敏后的请求</h3>
        <pre className="max-h-64 overflow-auto rounded-lg bg-muted p-3 font-mono text-xs leading-5 text-foreground">{jsonDocument(event.request_summary)}</pre>
      </section>
      <section aria-label="脱敏后的响应" className="flex min-w-0 flex-col gap-1">
        <h3 className="text-xs leading-5 font-medium text-muted-foreground">脱敏后的响应</h3>
        <pre className="max-h-64 overflow-auto rounded-lg bg-muted p-3 font-mono text-xs leading-5 text-foreground">{jsonDocument(event.response_summary)}</pre>
      </section>
    </Panel>
  )
}

/**
 * The versions of the Control Policy Plugin that the traced runs locked, read from each run's own
 * manifest. A run's manifest is the one place that says which version it ran with.
 */
function PolicyVersions({
  records,
  value,
  onChange,
  onPolicies,
}: {
  readonly records: readonly JobStageEventJson[]
  readonly value: string
  readonly onChange: (key: string) => void
  /** Told each time the versions that can be offered change, so that the page can narrow its log by one. */
  readonly onPolicies: (policies: readonly PolicyVersion[]) => void
}): ReactElement {
  const client = useGatewayClient()
  const read = useRef(new Map<string, Promise<readonly LockedPluginJson[]>>())
  const runIds = useMemo(() => {
    const unique = [...new Set(records.flatMap((event) => (event.run_id === null ? [] : [event.run_id])))]
    return unique.slice(0, RUNS_READ_FOR_POLICIES)
  }, [records])
  const runKey = runIds.join("\n")
  const [lockedOf, setLockedOf] = useState<Readonly<Record<string, readonly LockedPluginJson[]>>>({})

  useEffect(() => {
    let current = true
    Promise.all(
      runIds.map((runId) => {
        let reading = read.current.get(runId)
        if (reading === undefined) {
          // A run whose manifest cannot be read locks nothing as far as this page can say.
          reading = client
            .request<{ readonly manifest: { readonly locked_plugins?: readonly LockedPluginJson[] } }>("GET", `/api/v1/runs/${encodeURIComponent(runId)}`)
            .then((answer) => answer.manifest.locked_plugins ?? [], () => [])
          read.current.set(runId, reading)
        }
        return reading.then((plugins) => [runId, plugins] as const)
      }),
    ).then((entries) => {
      if (current) {
        setLockedOf(Object.fromEntries(entries))
      }
    })
    return () => {
      current = false
    }
    // The runs are named by the key they are joined into, so that an unchanged list is not read again.
  }, [client, runKey])

  const policies = useMemo(() => policyVersionsOf(lockedOf), [lockedOf])
  useEffect(() => {
    onPolicies(policies)
  }, [policies, onPolicies])
  if (runIds.length === 0) {
    return <p className="text-sm leading-6 text-muted-foreground">追踪的记录里还没有已归档的运行，所以没有可读的策略版本。</p>
  }
  if (Object.keys(lockedOf).length < runIds.length) {
    return <LoadingNotice label="正在读取这些运行锁定的控制策略版本…" />
  }
  if (policies.length === 0) {
    return <p className="text-sm leading-6 text-muted-foreground">这些运行没有锁定控制策略插件：它们的场景没有绑定控制策略。</p>
  }
  return (
    <LabeledField label="策略版本" hint="每个版本来自运行自己的清单。选定一个版本，调用记录就只显示锁定它的那些运行的作业。">
      <SelectBox value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">全部运行</option>
        {policies.map((policy) => (
          <option key={policy.key} value={policy.key}>
            {`${policy.key} · ${policy.runIds.length} 次运行`}
          </option>
        ))}
      </SelectBox>
    </LabeledField>
  )
}

/** The scheduler as it stands, with what an Administrator may change about it. */
function SchedulerControls(): ReactElement {
  const client = useGatewayClient()
  const [attempt, setAttempt] = useState(0)
  const [status, setStatus] = useState<SchedulerAdminStatusJson | null>(null)
  const [readFailure, setReadFailure] = useState<Failure>(null)
  const [actionFailure, setActionFailure] = useState<Failure>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [workers, setWorkers] = useState("")
  const [workersTouched, setWorkersTouched] = useState(false)
  const [busy, setBusy] = useState<"workers" | "pause" | "resume" | null>(null)
  const workersErrorId = useId()

  useEffect(() => {
    let current = true
    setReadFailure(null)
    fetchSchedulerStatus(client).then(
      (answer) => {
        if (current) {
          setStatus(answer)
        }
      },
      (error: unknown) => {
        if (current) {
          setReadFailure(error)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, attempt])

  useEffect(() => {
    if (status !== null && !workersTouched) {
      setWorkers(String(status.max_job_workers))
    }
  }, [status, workersTouched])

  const requested = Number(workers.trim())
  const workersIsValid = /^\d+$/.test(workers.trim()) && Number.isInteger(requested) && requested >= LEAST_JOB_WORKERS && requested <= MOST_JOB_WORKERS

  const change = (what: "workers" | "pause" | "resume", patch: SchedulerPatch, said: (answer: SchedulerAdminStatusJson) => string): void => {
    // A number outside the range the gateway accepts is not sent at all: the field says what is wrong.
    if (what === "workers" && !workersIsValid) {
      setWorkersTouched(true)
      return
    }
    setBusy(what)
    setActionFailure(null)
    setNotice(null)
    patchScheduler(client, patch).then(
      (answer) => {
        setStatus(answer)
        setNotice(said(answer))
        setBusy(null)
      },
      (error: unknown) => {
        setActionFailure(error)
        setBusy(null)
      },
    )
  }

  const items: DescriptionItem[] =
    status === null
      ? []
      : [
          { label: "并发上限", content: `${status.max_job_workers} 个作业` },
          { label: "队列", content: status.paused ? "已暂停" : "未暂停" },
          { label: "排队作业", content: String(status.jobs_pending) },
          { label: "运行中的作业", content: String(status.jobs_running) },
          { label: "占用作业的 Worker", content: String(status.active_workers) },
        ]

  return (
    <Panel
      label="调度器控制"
      description="调整网关同时运行多少个作业，或暂停、恢复作业队列。每次调整都由网关记入审计记录。"
      extra={<Button variant="ghost" size="sm" onClick={() => setAttempt((tries) => tries + 1)}>重新读取</Button>}
    >
      {readFailure !== null && <ErrorNotice error={readFailure} headline="无法读取调度器状态：" onRetry={() => setAttempt((tries) => tries + 1)} />}
      {status === null && readFailure === null && <LoadingNotice label="正在读取调度器状态…" />}
      {status !== null && (
        <>
          <DescriptionList items={items} />
          {notice !== null && <SuccessNotice>{notice}</SuccessNotice>}
          {actionFailure !== null && <ErrorNotice error={actionFailure} headline="网关拒绝了这次调整：" />}
          <div className="grid gap-x-6 gap-y-4 lg:grid-cols-2">
            <LabeledField
              label="最大并发 Worker 数"
              hint={`从 ${LEAST_JOB_WORKERS} 到 ${MOST_JOB_WORKERS} 的整数：调大后同时运行的作业更多，调小后新作业排队。`}
            >
              <Input
                type="number"
                inputMode="numeric"
                value={workers}
                status={workersTouched && !workersIsValid ? "error" : undefined}
                aria-invalid={workersTouched && !workersIsValid ? true : undefined}
                disabled={busy !== null}
                onChange={(event) => {
                  setWorkersTouched(true)
                  setWorkers(event.target.value)
                }}
              />
            </LabeledField>
            <div className="flex flex-col gap-1.5">
              <Button
                className="self-start lg:mt-6"
                loading={busy === "workers"}
                disabled={busy !== null}
                aria-describedby={workersTouched && !workersIsValid ? workersErrorId : undefined}
                onClick={() =>
                  change("workers", { max_job_workers: requested }, (answer) => `并发上限已改为 ${answer.max_job_workers} 个作业，立即生效。`)
                }
              >
                应用并发数
              </Button>
              {workersTouched && !workersIsValid && (
                <p id={workersErrorId} role="alert" className="text-xs leading-5 text-destructive">
                  并发数必须是 {LEAST_JOB_WORKERS} 到 {MOST_JOB_WORKERS} 的整数。
                </p>
              )}
            </div>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" loading={busy === "pause"} disabled={busy !== null || status.paused} onClick={() => change("pause", { paused: true }, () => "队列已暂停：之后提交的作业将排队等待，直到队列恢复。")}>
              暂停队列
            </Button>
            <Button
              variant="outline"
              loading={busy === "resume"}
              disabled={busy !== null || !status.paused}
              onClick={() => change("resume", { paused: false }, (answer) => `队列已恢复：${answer.jobs_pending} 个排队作业将按提交顺序补算。`)}
            >
              恢复并补算
            </Button>
          </div>
          <p className="text-xs leading-5 text-muted-foreground">
            诊断作业是一条真实的作业：只有两个节点的最短一次运行，依次走完六个阶段并各留下一条调用记录。
          </p>
        </>
      )}
    </Panel>
  )
}

/** The job pipeline's orchestration, as a page of the Digital Twin. */
export function PipelinePage(): ReactElement {
  const client = useGatewayClient()
  const { user, resolving } = useSession()
  // Who is signed in is asked of the gateway as the page opens. Until it has answered, nothing is
  // said about who may change the scheduler: an Administrator is never told the controls are not theirs.
  const roleKnown = !resolving
  const isAdmin = user?.is_admin === true
  const [searchParams] = useSearchParams()

  const filterOfQuery = (): TraceFilter => ({
    job_id: searchParams.get("job_id") ?? undefined,
    run_id: searchParams.get("run_id") ?? undefined,
    trace_id: searchParams.get("trace_id") ?? undefined,
  })
  const [filter, setFilter] = useState<TraceFilter>(filterOfQuery)
  const [draft, setDraft] = useState<Readonly<Record<"job_id" | "run_id" | "trace_id", string>>>({
    job_id: filter.job_id ?? "",
    run_id: filter.run_id ?? "",
    trace_id: filter.trace_id ?? "",
  })
  const [tick, setTick] = useState(0)
  const [events, setEvents] = useState<readonly JobStageEventJson[] | null>(null)
  const [eventsFailure, setEventsFailure] = useState<Failure>(null)
  const [followedJobId, setFollowedJobId] = useState("")
  const [autoRefresh, setAutoRefresh] = useState(true)
  const [inspected, setInspected] = useState<JobStageEventJson | null>(null)
  const [policyKey, setPolicyKey] = useState("")
  const [policies, setPolicies] = useState<readonly PolicyVersion[]>([])
  const [exporting, setExporting] = useState(false)
  const [exportFailure, setExportFailure] = useState<Failure>(null)
  const [exported, setExported] = useState<string | null>(null)
  const [diagnosticFailure, setDiagnosticFailure] = useState<Failure>(null)
  const [diagnosticNotice, setDiagnosticNotice] = useState<string | null>(null)

  useEffect(() => {
    let current = true
    setEventsFailure(null)
    fetchPipelineEvents(client, filter).then(
      (answer) => {
        if (current) {
          setEvents(answer)
        }
      },
      (error: unknown) => {
        if (current) {
          setEventsFailure(error)
          setEvents(null)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, filter, tick])

  const followed = followedJobId !== "" ? followedJobId : (jobIdsOf(events ?? [])[0] ?? "")
  const followedRecords = useMemo(() => (events ?? []).filter((event) => event.job_id === followed), [events, followed])
  const inProgress = followed !== "" && jobStateOf(followedRecords) === "running"

  // While the job followed is still going, its records are read again every few seconds. Nothing
  // else happens on a timer: each stage is lit only as the records say it stands.
  useEffect(() => {
    if (!autoRefresh || !inProgress) {
      return
    }
    const timer = window.setInterval(() => setTick((tries) => tries + 1), REFRESH_INTERVAL_MS)
    return () => window.clearInterval(timer)
  }, [autoRefresh, inProgress])

  const policyJobs = useMemo(
    () => (policyKey === "" ? null : jobIdsNaming(events ?? [], "run_id", policies.find((policy) => policy.key === policyKey)?.runIds ?? [])),
    [events, policies, policyKey],
  )
  const logged = policyJobs === null ? (events ?? []) : (events ?? []).filter((event) => policyJobs.has(event.job_id))

  const trace = (): void => {
    const next: TraceFilter = {
      job_id: draft.job_id.trim() === "" ? undefined : draft.job_id.trim(),
      run_id: draft.run_id.trim() === "" ? undefined : draft.run_id.trim(),
      trace_id: draft.trace_id.trim() === "" ? undefined : draft.trace_id.trim(),
    }
    setPolicyKey("")
    setFollowedJobId("")
    setFilter(next)
    setTick((tries) => tries + 1)
  }

  const follow = (jobId: string, filterFields: Partial<Record<"job_id" | "run_id" | "trace_id", string>>): void => {
    setFollowedJobId(jobId)
    setFilter(filterFields)
    setDraft({ job_id: filterFields.job_id ?? "", run_id: filterFields.run_id ?? "", trace_id: filterFields.trace_id ?? "" })
  }

  const exportRecords = (format: "csv" | "json"): void => {
    setExporting(true)
    setExportFailure(null)
    setExported(null)
    if (format === "json") {
      fetchPipelineExportJson(client, filter).then(
        (document) => {
          saveTextFile("pipeline-events.json", jsonDocument(document), "application/json;charset=utf-8")
          setExported("调用记录已按网关的导出格式保存。")
          setExporting(false)
        },
        (error: unknown) => {
          setExportFailure(error)
          setExporting(false)
        },
      )
      return
    }
    // The console's client carries JSON alone, so the gateway's CSV cannot pass through it: the
    // same records are written here, with every cell made safe for a spreadsheet.
    const writeHere = (): void => {
      saveTextFile("pipeline-events.csv", eventsCsv(logged), "text/csv;charset=utf-8")
      setExported("调用记录已写成表格文件；会被表格软件当作公式执行的单元格已按文本保存。")
      setExporting(false)
    }
    fetchPipelineExportCsv(client, filter).then(
      () => writeHere(),
      (error: unknown) => {
        if (!isUnreadableAnswer(error)) {
          setExportFailure(error)
          setExporting(false)
          return
        }
        writeHere()
      },
    )
  }

  const runDiagnosticStep = (): void => {
    setDiagnosticFailure(null)
    setDiagnosticNotice(null)
    triggerDiagnosticStep(client).then(
      (job) => {
        setDiagnosticNotice(`已提交诊断作业 ${job.job_id}；下面按它的作业编号追踪六个阶段的真实记录。`)
        follow(job.job_id, { job_id: job.job_id })
        setTick((tries) => tries + 1)
      },
      (error: unknown) => {
        setDiagnosticFailure(error)
      },
    )
  }

  return (
    <div className="flex min-w-0 flex-col gap-6">
      <Panel label="追踪调用链" description="以作业编号、运行编号或追踪编号查找一条完整的调用链：从提交到归档与审计。">
        <TraceForm
          draft={draft}
          onDraft={(field, value) => setDraft((current) => ({ ...current, [field]: value }))}
          onTrace={trace}
          onClear={() => {
            setDraft({ job_id: "", run_id: "", trace_id: "" })
            setPolicyKey("")
            setFollowedJobId("")
            setFilter({})
            setTick((tries) => tries + 1)
          }}
        />
        {diagnosticNotice !== null && <SuccessNotice>{diagnosticNotice}</SuccessNotice>}
        {eventsFailure !== null && <ErrorNotice error={eventsFailure} headline="无法读取调用记录：" />}
      </Panel>

      <Panel
        label="作业链路"
        description="作业依次经过的六个真实阶段。每个阶段是否完成、耗时多少，都来自网关在执行时写下的调用记录。"
        extra={
          <LabeledField label="追踪的作业" className="w-56">
            <SelectBox value={followed} onChange={(event) => setFollowedJobId(event.target.value)}>
              {jobIdsOf(events ?? []).length === 0 && <option value="">没有作业</option>}
              {jobIdsOf(events ?? []).map((jobId) => (
                <option key={jobId} value={jobId}>
                  {jobId}
                </option>
              ))}
            </SelectBox>
          </LabeledField>
        }
      >
        <PipelineStages records={followedRecords} />
      </Panel>

      <Panel
        label="调用记录"
        description="每次真实调用的时刻、阶段、耗时与状态；点击“查看载荷”看这一步被给予和回答了什么。"
        flush
        extra={
          <>
            <CheckField label="自动刷新" checked={autoRefresh} onChange={setAutoRefresh} />
            <Button variant="ghost" size="sm" onClick={() => setTick((tries) => tries + 1)}>
              刷新
            </Button>
            <Button variant="outline" size="sm" loading={exporting} disabled={logged.length === 0} onClick={() => exportRecords("json")}>
              导出 JSON
            </Button>
            <Button variant="outline" size="sm" disabled={exporting || logged.length === 0} onClick={() => exportRecords("csv")}>
              导出 CSV
            </Button>
          </>
        }
      >
        {events === null && eventsFailure === null && <LoadingNotice label="正在读取调用记录…" />}
        {exported !== null && <p className="px-5 text-xs leading-5 text-muted-foreground">{exported}</p>}
        {exportFailure !== null && <ErrorNotice error={exportFailure} headline="无法导出调用记录：" />}
        {logged.length > 0 ? (
          <CallLog records={logged} onInspect={(event) => setInspected(event)} />
        ) : (
          events !== null && <EmptyState className="m-5" title="没有符合条件的调用记录。" hint="换一个作业、运行或追踪编号，或清除筛选。" />
        )}
      </Panel>

      {inspected !== null && <PayloadInspector event={inspected} onClose={() => setInspected(null)} />}

      <Panel label="控制策略版本" description="一次运行用哪个版本的控制策略插件，写在它自己的运行清单里。">
        <PolicyVersions records={events ?? []} value={policyKey} onChange={setPolicyKey} onPolicies={setPolicies} />
        <p className="text-xs leading-5 text-muted-foreground">
          网关没有切换某个会话默认策略版本的接口：要换一个版本，请在提交作业之前修改场景里的插件绑定；提交后可在上方按运行编号追踪它。
        </p>
      </Panel>

      {roleKnown &&
        (isAdmin ? (
          <>
            <SchedulerControls />
            <Panel label="单步诊断" description="提交一条最小的真实作业，让六个阶段完整走一遍，便于演示与链路健康检查。">
              {diagnosticFailure !== null && <ErrorNotice error={diagnosticFailure} headline="无法提交诊断作业：" />}
              <div>
                <Button onClick={runDiagnosticStep}>单步诊断</Button>
              </div>
            </Panel>
          </>
        ) : (
          <Panel label="调度器控制" description="调整并发 Worker 数、暂停或恢复作业队列，以及提交单步诊断作业。">
            <p className="text-sm leading-6 text-muted-foreground">调度器控制仅管理员可用：调整并发 Worker 数、暂停或恢复队列、提交诊断作业都需要管理员权限。</p>
          </Panel>
        ))}
    </div>
  )
}
