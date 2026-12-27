/**
 * The 作业 page: every job the signed-in user may see, newest first, one row per
 * job — the scenario it ran as the row's main word, its kind as a quiet badge,
 * its status as a state tag, the time it was submitted (a faint dash until the
 * gateway answers one) and a link to the job's own page at the end of the row.
 * A failed job carries the reason it stopped on under its state. While a job is
 * pending or running, the page asks the gateway again every few seconds (design
 * summary 8.4), so a user who stays here sees the job finish; older pages load
 * behind the first one through the listing's cursor. The page keeps its
 * loading, empty and error states.
 */

import { useCallback, useEffect, useMemo, useState } from "react"
import type { ReactElement } from "react"
import { Activity, CircleCheck, CircleX, Hourglass } from "lucide-react"
import { EmptyNotice, ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { formatCount, formatUtcTime } from "../../results/metrics"
import { useGatewayClient } from "../../session/SessionContext"
import { Badge, Button, DataTable, PageHeader, StatCard, StatGrid, StatusTag, TextLink } from "../../ui/kit"
import type { DataTableColumnLike } from "../../ui/kit"
import type { JobResource } from "./jobsApi"
import {
  fetchJobsPage,
  isActiveJob,
  jobError,
  jobKindLabel,
  jobPagePath,
  jobScenarioId,
  jobStatusLabel,
  TONE_OF_JOB_STATUS,
} from "./jobsApi"
import { useIntervalRefresh } from "./useIntervalRefresh"
import "./jobs.css"

/** How many jobs one page of the listing holds. */
export const JOBS_PAGE_SIZE = 50

/** How often the page asks again while a job is pending or running. */
export const JOBS_REFRESH_INTERVAL_MS = 2000

/** The listing's columns, in the order the rows give their cells. The four that hold one short
 * value are only as wide as it (`w-px` on the header, the value kept on one line); the scenario's
 * name has the room the panel has left, and breaks wherever it must when that is not enough for
 * it on one line — so the table is never wider than its panel, and the row's status and its way to
 * the job stay in view on a narrow window. */
const JOB_COLUMNS: readonly DataTableColumnLike[] = [
  { label: "场景" },
  { label: "类型", className: "w-px" },
  { label: "状态", className: "w-px" },
  { label: "提交时间", className: "w-px" },
  { label: "操作", className: "w-px" },
]

/** The numbers the page counts, in one compact row between its heading and the list: the list is
 * what a person comes for, and stays the first block under the heading. */
function JobStats({ jobs }: { jobs: JobResource[] }): ReactElement {
  const counts = useMemo(() => {
    const tally = { running: 0, pending: 0, succeeded: 0, failed: 0 }
    for (const job of jobs) {
      if (job.status in tally) {
        tally[job.status as keyof typeof tally] += 1
      }
    }
    return tally
  }, [jobs])
  return (
    <StatGrid note="统计范围为已加载的作业；已取消的作业不计入。">
      <StatCard inline label="运行中" value={formatCount(counts.running)} icon={<Activity />} tone="processing" />
      <StatCard inline label="排队中" value={formatCount(counts.pending)} icon={<Hourglass />} tone="warning" />
      <StatCard inline label="已完成" value={formatCount(counts.succeeded)} icon={<CircleCheck />} tone="success" />
      <StatCard inline label="失败" value={formatCount(counts.failed)} icon={<CircleX />} tone="error" />
    </StatGrid>
  )
}

/** The faint dash a cell shows while the gateway answers nothing for it yet. */
function FaintDash(): ReactElement {
  return <span className="text-muted-foreground/60">—</span>
}

/** Folds one fresh first page into the loaded list: updates in place, new jobs on top. */
function mergeJobs(fresh: JobResource[], previous: JobResource[]): JobResource[] {
  const freshIds = new Set(fresh.map((job) => job.job_id))
  return [...fresh, ...previous.filter((job) => !freshIds.has(job.job_id))]
}

/** The 作业 page. */
export function JobsPage(): ReactElement {
  const client = useGatewayClient()
  const [jobs, setJobs] = useState<JobResource[] | null>(null)
  const [hasMore, setHasMore] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState<unknown>(null)

  const load = useCallback(async (): Promise<void> => {
    try {
      const page = await fetchJobsPage(client, { limit: JOBS_PAGE_SIZE })
      setJobs(page)
      setHasMore(page.length >= JOBS_PAGE_SIZE)
      setError(null)
    } catch (caught) {
      setError(caught)
    }
  }, [client])

  useEffect(() => {
    void load()
  }, [load])

  const refresh = useCallback(async (): Promise<void> => {
    try {
      const page = await fetchJobsPage(client, { limit: JOBS_PAGE_SIZE })
      // A poll that fails (a dead network, say) leaves the list as it is; the
      // session notices an unreachable gateway for the whole console anyway.
      setJobs((previous) => mergeJobs(page, previous ?? []))
    } catch {
      // nothing to do: the next tick asks again
    }
  }, [client])

  const watching = jobs?.some(isActiveJob) ?? false
  useIntervalRefresh(() => void refresh(), watching ? JOBS_REFRESH_INTERVAL_MS : null)

  async function loadMore(): Promise<void> {
    const lastJobId = jobs === null ? null : (jobs[jobs.length - 1]?.job_id ?? null)
    if (lastJobId === null || loadingMore) {
      return
    }
    setLoadingMore(true)
    try {
      const page = await fetchJobsPage(client, { limit: JOBS_PAGE_SIZE, before: lastJobId })
      setJobs((previous) => [...(previous ?? []), ...page])
      setHasMore(page.length >= JOBS_PAGE_SIZE)
    } catch (caught) {
      setError(caught)
    } finally {
      setLoadingMore(false)
    }
  }

  return (
    <section className="jobs-page flex flex-col gap-6">
      <PageHeader
        title="作业"
        description="您提交的每一次运行、试验和复现，最新的在前；有作业在排队或运行时，列表会自己刷新。"
      />
      {error !== null && <ErrorNotice error={error} onRetry={() => void load()} />}
      {jobs === null && error === null && <LoadingNotice label="正在加载作业…" />}
      {jobs !== null && jobs.length === 0 && (
        <EmptyNotice
          title="还没有作业"
          hint="提交一个场景后，作业会出现在这里。"
          action={<TextLink to="/scenarios">前往场景提交</TextLink>}
        />
      )}
      {jobs !== null && jobs.length > 0 && (
        <>
          {/* The counts and the list are one block: a tally of what the list holds, and the list
              itself a step under it. */}
          <div className="flex min-w-0 flex-col gap-4">
            <JobStats jobs={jobs} />
            <DataTable caption="作业" columns={JOB_COLUMNS} tableClassName="jobs-table">
              {jobs.map((job) => (
                <JobRow key={job.job_id} job={job} />
              ))}
            </DataTable>
          </div>
        </>
      )}
      {hasMore && (
        <div className="page-actions">
          {/* The one "load more" pattern of the console's listings: an outline
              button whose busy state is the spinner alone — the label stays put. */}
          <Button variant="outline" loading={loadingMore} onClick={() => void loadMore()}>
            加载更多
          </Button>
        </div>
      )}
    </section>
  )
}

/** One row of the listing: the job as the user scans it, its error when it failed. */
function JobRow({ job }: { job: JobResource }): ReactElement {
  const error = job.status === "failed" ? jobError(job) : null
  const scenario = jobScenarioId(job)
  return (
    <tr>
      {/* The scenario's name is the one that gives way when the panel has no room for it on one
          line: it is a name a machine gave, and breaks wherever it must (the stylesheet's rule for
          `cell-name`), where every other cell keeps its one value whole. */}
      <td className={scenario === null ? undefined : "cell-name font-medium"}>
        {scenario === null ? <FaintDash /> : scenario}
      </td>
      <td>
        <Badge tone="outline">{jobKindLabel(job.job_kind)}</Badge>
      </td>
      <td>
        <StatusTag tone={TONE_OF_JOB_STATUS[job.status]}>{jobStatusLabel(job.status)}</StatusTag>
        {error !== null && (
          <p className="job-row-error">
            <span className="font-medium text-destructive">作业运行失败</span>
            <code>{error.error_code}</code>
            <span className="error-detail">网关返回：{error.message}</span>
          </p>
        )}
      </td>
      <td>
        {/* The gateway's listing does not carry the creation time yet: a faint dash, not a word. */}
        {job.created_at === undefined ? <FaintDash /> : formatUtcTime(job.created_at)}
      </td>
      <td>
        <TextLink to={jobPagePath(job.job_id)} aria-label={`查看作业 ${job.job_id} 详情`}>
          详情
        </TextLink>
      </td>
    </tr>
  )
}
