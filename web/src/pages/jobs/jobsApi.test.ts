import { describe, expect, it } from "vitest"
import {
  experimentPagePath,
  isActiveJob,
  jobError,
  jobExperimentId,
  jobKindLabel,
  jobPagePath,
  jobResourcePath,
  jobRunId,
  jobScenarioId,
  jobStatusLabel,
  jobsPath,
  replayModeLabel,
  reproducePath,
  runPagePath,
} from "./jobsApi"
import { experimentResultFixture, jobFixture, runResultFixture } from "../../testing/jobFixtures"

describe("the paths the job pages send and link", () => {
  it("builds the jobs listing path with its query in a fixed order", () => {
    expect(jobsPath()).toBe("/api/v1/jobs")
    expect(jobsPath({ limit: 50 })).toBe("/api/v1/jobs?limit=50")
    expect(jobsPath({ status: "running", limit: 50 })).toBe("/api/v1/jobs?status=running&limit=50")
    expect(jobsPath({ limit: 50, before: "job-49" })).toBe("/api/v1/jobs?limit=50&before=job-49")
  })

  it("builds the one-job, reproduce and console page paths", () => {
    expect(jobResourcePath("job-1")).toBe("/api/v1/jobs/job-1")
    expect(reproducePath("run-1")).toBe("/api/v1/runs/run-1/reproduce")
    expect(jobPagePath("job-1")).toBe("/jobs/job-1")
    expect(runPagePath("run-1")).toBe("/runs/run-1")
    expect(experimentPagePath("exp-1")).toBe("/experiments/exp-1")
  })
})

describe("what a job's result carries", () => {
  it("names the run a finished single run or reproduction produced", () => {
    const finished = jobFixture({ result: runResultFixture({ run_id: "run-9" }) })
    expect(jobRunId(finished)).toBe("run-9")
    const submitted = jobFixture({ status: "pending", result: { build_plan_digest: "bp-1" } })
    expect(jobRunId(submitted)).toBeNull()
  })

  it("names the scenario the job ran, once the gateway knows it", () => {
    const finished = jobFixture({ result: runResultFixture({ scenario_id: "scenario-p2p" }) })
    expect(jobScenarioId(finished)).toBe("scenario-p2p")
    expect(jobScenarioId(jobFixture({ result: {} }))).toBeNull()
  })

  it("names the experiment an experiment job belongs to", () => {
    const experiment = jobFixture({ job_kind: "experiment", target_ref_id: "exp-1" })
    expect(jobExperimentId(experiment)).toBe("exp-1")
    expect(jobExperimentId(jobFixture({ target_ref_id: "" }))).toBeNull()
  })

  it("carries the error envelope a failed job stopped on", () => {
    const failed = jobFixture({
      result: {
        error: { error_code: "VALIDATION_FAILED", message: "the scenario is not valid", details: {} },
      },
    })
    const error = jobError(failed)
    expect(error?.error_code).toBe("VALIDATION_FAILED")
    expect(error?.message).toBe("the scenario is not valid")
    expect(jobError(jobFixture({ result: {} }))).toBeNull()
  })
})

describe("the labels a user reads", () => {
  it("names the job kinds", () => {
    expect(jobKindLabel("single_run")).toBe("单次运行")
    expect(jobKindLabel("experiment")).toBe("试验")
    expect(jobKindLabel("reproduce")).toBe("复现运行")
  })

  it("names the job statuses", () => {
    expect(jobStatusLabel("pending")).toBe("排队中")
    expect(jobStatusLabel("running")).toBe("运行中")
    expect(jobStatusLabel("succeeded")).toBe("已完成")
    expect(jobStatusLabel("failed")).toBe("失败")
    expect(jobStatusLabel("cancelled")).toBe("已取消")
  })

  it("names the replay modes", () => {
    expect(replayModeLabel("action_log_replay")).toBe("按记录回放控制决策")
    expect(replayModeLabel("live_reexec")).toBe("重新执行仿真")
  })

  it("tells whether a job still needs watching", () => {
    expect(isActiveJob(jobFixture({ status: "pending" }))).toBe(true)
    expect(isActiveJob(jobFixture({ status: "running" }))).toBe(true)
    expect(isActiveJob(jobFixture({ status: "succeeded" }))).toBe(false)
    expect(isActiveJob(jobFixture({ status: "failed" }))).toBe(false)
    expect(isActiveJob(jobFixture({ status: "cancelled" }))).toBe(false)
  })
})

describe("the experiment summary a job carries", () => {
  it("is read as plain fields for the job page", () => {
    const result = experimentResultFixture({ run_count: 4, succeeded: 3 })
    expect(result["experiment_id"]).toBe("exp-1")
    expect(result["scenario_id"]).toBe("scenario-p2p")
    expect(result["run_count"]).toBe(4)
    expect(result["succeeded"]).toBe(3)
  })
})
