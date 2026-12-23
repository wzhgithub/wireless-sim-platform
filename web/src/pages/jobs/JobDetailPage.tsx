/**
 * The page of one job: what it is, how it ended, and — when it succeeded — what
 * it produced, as a link to the run's page (a single run or a reproduction) or
 * to the experiment's page. On this page a user also reproduces the run the job
 * produced: the replay mode is chosen here, the reproduction is submitted, and
 * the page follows the new job by navigating to its own page. While the job is
 * pending or running, the page asks the gateway again every few seconds.
 */

import { useCallback, useEffect, useState } from "react"
import type { ReactElement } from "react"
import { Link, useNavigate, useParams } from "react-router-dom"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { formatUtcTime } from "../../results/metrics"
import { useGatewayClient } from "../../session/SessionContext"
import type { JobResource, ReplayModeJson } from "./jobsApi"
import {
  fetchJob,
  isActiveJob,
  jobError,
  jobExperimentId,
  jobExperimentSummary,
  jobKindLabel,
  jobPagePath,
  jobRunId,
  jobScenarioId,
  jobStatusLabel,
  runPagePath,
  submitReproduction,
} from "./jobsApi"
import { useIntervalRefresh } from "./useIntervalRefresh"
import "./jobs.css"

/** How often the page asks again while its job is pending or running. */
export const JOB_REFRESH_INTERVAL_MS = 2000

/** The 作业 page's one-job view, at /jobs/{job_id}. */
export function JobDetailPage(): ReactElement {
  const client = useGatewayClient()
  const { jobId = "" } = useParams()
  const [job, setJob] = useState<JobResource | null>(null)
  const [error, setError] = useState<unknown>(null)

  const load = useCallback(async (): Promise<void> => {
    try {
      setJob(await fetchJob(client, jobId))
      setError(null)
    } catch (caught) {
      setError(caught)
    }
  }, [client, jobId])

  useEffect(() => {
    void load()
  }, [load])

  const refresh = useCallback(async (): Promise<void> => {
    try {
      setJob(await fetchJob(client, jobId))
    } catch {
      // the next tick asks again; a dead gateway is the session's notice to give
    }
  }, [client, jobId])

  useIntervalRefresh(
    () => void refresh(),
    job !== null && isActiveJob(job) ? JOB_REFRESH_INTERVAL_MS : null,
  )

  if (error !== null) {
    return (
      <section className="job-detail">
        <h1>作业</h1>
        <ErrorNotice
          error={error}
          onRetry={() => void load()}
          notFoundMessage="未找到该作业：它可能不存在，或不属于当前用户。"
        />
        <p>
          <Link to="/jobs">返回作业列表</Link>
        </p>
      </section>
    )
  }
  if (job === null) {
    return (
      <section className="job-detail">
        <h1>作业</h1>
        <LoadingNotice label="正在加载作业…" />
      </section>
    )
  }

  return (
    <section className="job-detail">
      <h1>作业 {job.job_id}</h1>
      <JobSummary job={job} />
      <JobProduct job={job} />
      <ReproduceForm runId={jobRunId(job)} />
      <p>
        <Link to="/jobs">返回作业列表</Link>
      </p>
    </section>
  )
}

/** The job's own facts: its kind, its status, its scenario, and its error when it failed. */
function JobSummary({ job }: { job: JobResource }): ReactElement {
  const error = job.status === "failed" ? jobError(job) : null
  return (
    <section aria-label="作业信息" className="result-section">
      <h2>作业信息</h2>
      <dl className="stat-grid">
        <dt>类型</dt>
        <dd>{jobKindLabel(job.job_kind)}</dd>
        <dt>状态</dt>
        <dd>{jobStatusLabel(job.status)}</dd>
        <dt>场景</dt>
        <dd>{jobScenarioId(job) ?? "—"}</dd>
        <dt>提交时间</dt>
        <dd>{job.created_at === undefined ? "—" : formatUtcTime(job.created_at)}</dd>
        <dt>目标</dt>
        <dd>{job.target_ref_id === "" ? "—" : job.target_ref_id}</dd>
      </dl>
      {error !== null && (
        <p role="alert">
          作业运行失败：<code>{error.error_code}</code>
          <span className="error-detail">网关返回：{error.message}</span>
        </p>
      )}
    </section>
  )
}

/** What a succeeded job produced: the run's page, or the experiment's page. */
function JobProduct({ job }: { job: JobResource }): ReactElement {
  if (job.status !== "succeeded") {
    return <></>
  }
  const runId = jobRunId(job)
  const experimentId = jobExperimentId(job)
  const summary = jobExperimentSummary(job)
  if (runId !== null) {
    return (
      <section aria-label="运行产物" className="result-section">
        <h2>运行产物</h2>
        <p>
          这次作业完成了一次运行。<Link to={runPagePath(runId)}>查看运行结果</Link>
        </p>
      </section>
    )
  }
  if (experimentId !== null) {
    return (
      <section aria-label="试验产物" className="result-section">
        <h2>试验产物</h2>
        <p>
          这次作业完成了一个试验。
          <Link to={`/experiments/${experimentId}`}>查看试验结果</Link>
          {summary !== null && (
            <span>
              （{summary.run_count} 次运行，成功 {summary.succeeded} 次。）
            </span>
          )}
        </p>
      </section>
    )
  }
  return <></>
}

/** The way to reproduce the run the job produced, when there is one. */
function ReproduceForm({ runId }: { runId: string | null }): ReactElement {
  const client = useGatewayClient()
  const navigate = useNavigate()
  const [replayMode, setReplayMode] = useState<ReplayModeJson>("action_log_replay")
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<unknown>(null)

  if (runId === null) {
    return <></>
  }

  async function submit(): Promise<void> {
    if (sending || runId === null) {
      return
    }
    setSending(true)
    setError(null)
    try {
      const newJob = await submitReproduction(client, runId, replayMode)
      navigate(jobPagePath(newJob.job_id))
    } catch (caught) {
      setError(caught)
    } finally {
      setSending(false)
    }
  }

  return (
    <section aria-label="复现此运行" className="result-section">
      <h2>复现此运行</h2>
      <fieldset className="reproduce-form">
        <legend>复现方式</legend>
        <label>
          <input
            type="radio"
            name="replay-mode"
            value="action_log_replay"
            checked={replayMode === "action_log_replay"}
            onChange={() => setReplayMode("action_log_replay")}
            disabled={sending}
          />{" "}
          按记录回放控制决策
        </label>
        <label>
          <input
            type="radio"
            name="replay-mode"
            value="live_reexec"
            checked={replayMode === "live_reexec"}
            onChange={() => setReplayMode("live_reexec")}
            disabled={sending}
          />{" "}
          重新执行仿真
        </label>
        <p className="replay-mode-hint">
          按记录回放直接重放运行记录下的控制决策，不重新运行插件；重新执行则完整重跑一次仿真。
        </p>
        <button type="button" onClick={() => void submit()} disabled={sending}>
          {sending ? "正在提交…" : "提交复现作业"}
        </button>
        {error !== null && (
          <ErrorNotice
            error={error}
            headline="无法提交复现作业："
            notFoundMessage="未找到要复现的运行：它可能不存在，或不属于当前用户。"
          />
        )}
      </fieldset>
    </section>
  )
}
