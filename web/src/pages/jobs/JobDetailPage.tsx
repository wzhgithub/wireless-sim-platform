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
import { useNavigate, useParams } from "react-router-dom"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { formatUtcTime } from "../../results/metrics"
import { useGatewayClient } from "../../session/SessionContext"
import {
  AlertNotice,
  Badge,
  Button,
  DescriptionList,
  PageHeader,
  Panel,
  RadioChoice,
  StatusTag,
  TextLink,
} from "../../ui/kit"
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
  TONE_OF_JOB_STATUS,
} from "./jobsApi"
import { useIntervalRefresh } from "./useIntervalRefresh"
import "./jobs.css"

/** How often the page asks again while its job is pending or running. */
export const JOB_REFRESH_INTERVAL_MS = 2000

/** The faint dash a field shows while the gateway answers nothing for it yet. */
function FaintDash(): ReactElement {
  return <span className="text-muted-foreground/60">—</span>
}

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

  return (
    <section className="job-detail flex flex-col gap-6">
      <PageHeader
        title={job === null ? "作业" : `作业 ${job.job_id}`}
        description="这次提交是什么、走到了哪一步，以及它产出的运行和复现它的方式。"
        extra={<TextLink to="/jobs">返回作业列表</TextLink>}
      />
      {error !== null && (
        <ErrorNotice
          error={error}
          onRetry={() => void load()}
          notFoundMessage="未找到该作业：它可能不存在，或不属于当前用户。"
        />
      )}
      {job === null && error === null && <LoadingNotice label="正在加载作业…" />}
      {job !== null && (
        <>
          <JobSummary job={job} />
          <JobProduct job={job} />
          <ReproduceForm runId={jobRunId(job)} />
        </>
      )}
    </section>
  )
}

/** The job's own facts: its kind, its status, its scenario, and its error when it failed. */
function JobSummary({ job }: { job: JobResource }): ReactElement {
  const error = job.status === "failed" ? jobError(job) : null
  const scenario = jobScenarioId(job)
  return (
    <Panel label="作业信息">
      <DescriptionList
        items={[
          { label: "类型", content: <Badge tone="outline">{jobKindLabel(job.job_kind)}</Badge> },
          {
            label: "状态",
            content: (
              <StatusTag tone={TONE_OF_JOB_STATUS[job.status]}>{jobStatusLabel(job.status)}</StatusTag>
            ),
          },
          {
            label: "场景",
            content: scenario === null ? <FaintDash /> : <code>{scenario}</code>,
          },
          {
            label: "提交时间",
            content:
              job.created_at === undefined ? <FaintDash /> : formatUtcTime(job.created_at),
          },
          {
            label: "目标",
            content: job.target_ref_id === "" ? <FaintDash /> : <code>{job.target_ref_id}</code>,
          },
        ]}
      />
      {error !== null && (
        <AlertNotice>
          <p>
            作业运行失败：<code>{error.error_code}</code>
          </p>
          <p className="mt-1 break-words text-xs leading-5 text-muted-foreground">
            网关返回：{error.message}
          </p>
        </AlertNotice>
      )}
    </Panel>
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
      <Panel label="运行产物">
        <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2">
          <p className="text-sm text-muted-foreground">
            这次作业完成了运行 <code className="text-xs">{runId}</code>
            ，结果里有它的数字、两张图和控制策略的决定。
          </p>
          <TextLink to={runPagePath(runId)}>查看运行结果</TextLink>
        </div>
      </Panel>
    )
  }
  if (experimentId !== null) {
    return (
      <Panel label="试验产物">
        <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2">
          <p className="text-sm text-muted-foreground">
            这次作业完成了一个试验。
            {summary !== null && (
              <span>
                （{summary.run_count} 次运行，成功 {summary.succeeded} 次。）
              </span>
            )}
          </p>
          <TextLink to={`/experiments/${experimentId}`}>查看试验结果</TextLink>
        </div>
      </Panel>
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
    <Panel label="复现此运行">
      <RadioChoice<ReplayModeJson>
        legend="复现方式"
        name="replay-mode"
        value={replayMode}
        onChange={setReplayMode}
        options={[
          { value: "action_log_replay", label: "按记录回放控制决策" },
          { value: "live_reexec", label: "重新执行仿真" },
        ]}
        hint="按记录回放直接重放运行记录下的控制决策，不重新运行插件；重新执行则完整重跑一次仿真。"
        disabled={sending}
      />
      {error !== null && (
        <ErrorNotice
          error={error}
          headline="无法提交复现作业："
          notFoundMessage="未找到要复现的运行：它可能不存在，或不属于当前用户。"
        />
      )}
      <div className="flex justify-end">
        <Button onClick={() => void submit()} loading={sending}>
          提交复现作业
        </Button>
      </div>
    </Panel>
  )
}
