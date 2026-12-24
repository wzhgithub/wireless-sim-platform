/**
 * The 作业 page: every job the signed-in user may see, newest first, one row per
 * job with its kind, its status, the scenario it ran and a link to the job's own
 * page. While a job is pending or running, the page asks the gateway again every
 * few seconds (design summary 8.4), so a user who stays here sees the job
 * finish; older pages load behind the first one through the listing's cursor.
 * The page keeps its loading, empty and error states, and a failed job shows the
 * error it stopped on beside its status.
 */

import { useCallback, useEffect, useState } from "react"
import type { ReactElement } from "react"
import { EmptyNotice, ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { formatUtcTime } from "../../results/metrics"
import { useGatewayClient } from "../../session/SessionContext"
import { Button, DataTable, PageHeader, StatusTag, TextLink } from "../../ui/kit"
import type { Tone } from "../../ui/kit"
import type { JobResource, JobStatusJson } from "./jobsApi"
import {
  fetchJobsPage,
  isActiveJob,
  jobError,
  jobKindLabel,
  jobPagePath,
  jobScenarioId,
  jobStatusLabel,
} from "./jobsApi"
import { useIntervalRefresh } from "./useIntervalRefresh"
import "./jobs.css"

/** How many jobs one page of the listing holds. */
export const JOBS_PAGE_SIZE = 50

/** The colour a job's state is shown in. */
const TONE_OF_STATUS: Readonly<Record<JobStatusJson, Tone>> = {
  pending: "warning",
  running: "processing",
  succeeded: "success",
  failed: "error",
  cancelled: "neutral",
}

/** How often the page asks again while a job is pending or running. */
export const JOBS_REFRESH_INTERVAL_MS = 2000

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
    <section className="jobs-page">
      <PageHeader
        title="作业"
        description="您提交的每一次运行、试验和复现，最新的在前；有作业在排队或运行时，列表会自己刷新。"
      />
      {error !== null && <ErrorNotice error={error} onRetry={() => void load()} />}
      {jobs === null && error === null && <LoadingNotice label="正在加载作业…" />}
      {jobs !== null && jobs.length === 0 && (
        <EmptyNotice title="还没有作业" hint="提交一个场景后，作业会出现在这里。" />
      )}
      {jobs !== null && jobs.length > 0 && (
        <DataTable
          caption="作业"
          columns={["类型", "状态", "场景", "提交时间", "操作"]}
          className="jobs-table"
        >
          {jobs.map((job) => (
            <JobRow key={job.job_id} job={job} />
          ))}
        </DataTable>
      )}
      {hasMore && (
        <div className="page-actions">
          <Button onClick={() => void loadMore()} disabled={loadingMore}>
            {loadingMore ? "正在加载…" : "加载更多"}
          </Button>
        </div>
      )}
    </section>
  )
}

/** One row of the listing: the job as the user scans it, its error when it failed. */
function JobRow({ job }: { job: JobResource }): ReactElement {
  const error = job.status === "failed" ? jobError(job) : null
  const created =
    job.created_at === undefined
      ? "—" // the gateway's listing does not carry the creation time yet
      : formatUtcTime(job.created_at)
  return (
    <tr>
      <td>{jobKindLabel(job.job_kind)}</td>
      <td>
        <StatusTag tone={TONE_OF_STATUS[job.status]}>{jobStatusLabel(job.status)}</StatusTag>
        {error !== null && (
          <p className="job-row-error">
            作业运行失败
            <code>{error.error_code}</code>
            <span className="error-detail">网关返回：{error.message}</span>
          </p>
        )}
      </td>
      <td>{jobScenarioId(job) ?? "—"}</td>
      <td>{created}</td>
      <td>
        <TextLink to={jobPagePath(job.job_id)} aria-label={`查看作业 ${job.job_id} 详情`}>
          详情
        </TextLink>
      </td>
    </tr>
  )
}
