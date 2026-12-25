import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { SessionProvider } from "../../session/SessionContext"
import { FakeGateway, fakeAdmin, fakeUser } from "../../testing/fakeGateway"
import type { FakeRequest } from "../../testing/fakeGateway"
import type { SignedInUser } from "../../api/gatewayClient"
import type { JobStageEventJson } from "../api/types"
import { captureSavedFiles } from "../datacenter/testDownloads"
import type { SavedFiles } from "../datacenter/testDownloads"
import { TwinPageProviders } from "../shared/TwinPageProviders"
import { diagnosticJobFixture, jobEventsFixture, lockedRunManifestFixture, pipelineEventsFixture, schedulerStatusFixture } from "./pipelineFixtures"
import { PipelinePage } from "./PipelinePage"

/**
 * The orchestration of the real job pipeline (feature 54, checklist B). The six stages are the
 * platform's own, and what is lit, how long a call took and what it was given and answered are read
 * from the call records the gateway wrote while the work was really done — never from a timer in
 * the console.
 */

const EVENTS_PATH = "/api/v1/twin/pipeline/events"
const EXPORT_PATH = "/api/v1/twin/pipeline/events/export"
const SCHEDULER_PATH = "/api/v1/admin/scheduler"
const DIAGNOSTIC_PATH = "/api/v1/admin/scheduler/diagnostic-step"

/** The word a stage is shown in, by the state the call records give it. */
const DONE = "已完成"
const RUNNING = "进行中"
const WAITING = "未开始"

interface Answers {
  /** The records of every call, by the filter they were read under. */
  readonly events?: readonly JobStageEventJson[]
  readonly eventsStatus?: number
  readonly scheduler?: Record<string, number | boolean | null>
  readonly schedulerStatus?: number
  readonly patchStatus?: number
  readonly diagnosticStatus?: number
  readonly manifests?: Readonly<Record<string, unknown>>
  readonly exportStatus?: number
}

function serve(gateway: FakeGateway, answers: Answers = {}): void {
  // As the gateway does: each of the three narrows the records to those that name it.
  gateway.answer("GET", EVENTS_PATH, (request) => {
    if (answers.eventsStatus !== undefined) {
      return { status: answers.eventsStatus, body: { error_code: "SERVICE_UNAVAILABLE", message: "the records cannot be read now", details: {} } }
    }
    const query = new URL(request.path, "https://console.local").searchParams
    const names = ["job_id", "run_id", "trace_id"] as const
    const records = (answers.events ?? pipelineEventsFixture()).filter((event) =>
      names.every((name) => query.get(name) === null || event[name] === query.get(name)),
    )
    return { status: 200, body: records }
  })
  gateway.answer("GET", SCHEDULER_PATH, () =>
    answers.schedulerStatus === undefined
      ? { status: 200, body: answers.scheduler ?? schedulerStatusFixture() }
      : { status: answers.schedulerStatus, body: { error_code: "FORBIDDEN", message: "this route is an administrator's alone", details: {} } },
  )
  gateway.answer("PATCH", SCHEDULER_PATH, (request) => {
    if (answers.patchStatus !== undefined) {
      return { status: answers.patchStatus, body: { error_code: "SCHEMA_VALIDATION_ERROR", message: "max_job_workers is from 1 to 32, not 33", details: { reason: "limit_out_of_range" } } }
    }
    const patch = request.body as Record<string, number | boolean | null>
    return { status: 200, body: schedulerStatusFixture({ ...(answers.scheduler ?? {}), ...patch }) }
  })
  gateway.answer("POST", DIAGNOSTIC_PATH, () =>
    answers.diagnosticStatus === undefined
      ? { status: 202, body: diagnosticJobFixture() }
      : { status: answers.diagnosticStatus, body: { error_code: "FORBIDDEN", message: "this route is an administrator's alone", details: {} } },
  )
  gateway.answer("GET", EXPORT_PATH, () =>
    answers.exportStatus === undefined
      ? { status: 200, body: 'event_id,job_id,run_id,trace_id,stage,status,api_path,started_at,finished_at,elapsed_ms,request_summary,response_summary\n' }
      : { status: answers.exportStatus, body: { error_code: "RESOURCE_NOT_FOUND", message: "no such trace", details: {} } },
  )
  for (const [runId, manifest] of Object.entries(answers.manifests ?? {})) {
    gateway.answer("GET", `/api/v1/runs/${runId}`, () => ({ status: 200, body: { manifest } }))
  }
}

function renderPipeline(gateway: FakeGateway, _user?: SignedInUser, path = "/twin/pipeline"): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <SessionProvider fetch={gateway.fetch}>
        <TwinPageProviders>
          <PipelinePage />
        </TwinPageProviders>
      </SessionProvider>
    </MemoryRouter>,
  )
}

const requestsTo = (gateway: FakeGateway, method: string, path: string): FakeRequest[] =>
  gateway.requests.filter((request) => request.method === method && request.path.startsWith(path))

const stageItem = (stage: string): HTMLElement => {
  const item = document.querySelector(`[data-stage="${stage}"]`)
  if (item === null) {
    throw new Error(`no stage ${stage} is drawn`)
  }
  return item as HTMLElement
}

/** The state words of the six stages, in the order a job passes through them. */
const stageWords = (): string[] =>
  ["gateway_ingest", "compile_validate", "materialize", "engine_run", "analyze_verify", "archive"].map((stage) => {
    const words = [DONE, RUNNING, "失败", WAITING]
    return words.find((word) => stageItem(stage).textContent?.includes(word) === true) ?? "none"
  })

const bodyOf = (request: FakeRequest): Record<string, unknown> => request.body as Record<string, unknown>

beforeEach(() => {
  // Only the interval that asks for the records again is the test's; everything else stays real.
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] })
})

let capture: SavedFiles | null = null

afterEach(() => {
  vi.useRealTimers()
  capture?.restore()
  capture = null
  window.localStorage.clear()
})

describe("the six stages of the job pipeline", () => {
  it("draws the stages the platform really passes a job through, by the names its contract gives them", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderPipeline(gateway)

    const chain = await screen.findByRole("list", { name: "作业链路的六个阶段" })
    const items = within(chain).getAllByRole("listitem")
    expect(items).toHaveLength(6)
    expect(items.map((item) => item.getAttribute("data-stage"))).toEqual([
      "gateway_ingest",
      "compile_validate",
      "materialize",
      "engine_run",
      "analyze_verify",
      "archive",
    ])
    expect(chain.textContent).toContain("远程作业网关受理")
    expect(chain.textContent).toContain("场景与场所编译校验")
    expect(chain.textContent).toContain("物化与射线计算")
    expect(chain.textContent).toContain("引擎仿真执行")
    expect(chain.textContent).toContain("分析聚合与结果验证")
    expect(chain.textContent).toContain("归档与清单落库")
  })

  it("lights the stages from the real call records: a finished job has all six done, with the duration each took", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderPipeline(gateway)

    await screen.findByRole("list", { name: "作业链路的六个阶段" })
    const jobs = await screen.findByRole("combobox", { name: "追踪的作业" })
    await waitFor(() => expect(within(jobs).getAllByRole("option").map((option) => option.getAttribute("value"))).toEqual(["job-2", "job-1"]))
    // The page follows the newest job until a person names another.
    fireEvent.change(jobs, { target: { value: "job-1" } })

    expect(stageWords()).toEqual([DONE, DONE, DONE, DONE, DONE, DONE])
    // The engine run of job-1 is the fourth stage: 500 ms and three steps of 137.25 ms.
    expect(stageItem("engine_run").textContent).toContain("911.75 ms")
    expect(stageItem("gateway_ingest").textContent).toContain("500 ms")
    expect(stageItem("archive").textContent).toContain("run-1")
  })

  it("stops where a running job's records stop, and leaves the rest unlit", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderPipeline(gateway)

    await screen.findByRole("list", { name: "作业链路的六个阶段" })
    await screen.findByRole("combobox", { name: "追踪的作业" })

    expect(stageWords()).toEqual([DONE, DONE, DONE, RUNNING, WAITING, WAITING])
    // A stage still running has taken no time the platform has measured yet.
    expect(stageItem("engine_run").textContent).not.toContain(" ms")
  })

  it("follows a job by its id, by the id of its run, or by its trace id, and asks the gateway for that chain alone", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderPipeline(gateway)

    await screen.findByRole("table", { name: "调用记录表" })

    fireEvent.change(screen.getByRole("textbox", { name: "作业 ID" }), { target: { value: "job-2" } })
    fireEvent.click(screen.getByRole("button", { name: "追踪" }))
    await waitFor(() => expect(requestsTo(gateway, "GET", EVENTS_PATH).at(-1)?.path).toBe(`${EVENTS_PATH}?job_id=job-2`))
    expect(screen.getByRole("textbox", { name: "运行 ID" }).getAttribute("value")).toBe("")
    // job-2 has left four records so far: three that ended and one still running.
    await waitFor(() => expect(within(screen.getByRole("table", { name: "调用记录表" })).getAllByRole("row")).toHaveLength(5))

    fireEvent.change(screen.getByRole("textbox", { name: "作业 ID" }), { target: { value: "" } })
    fireEvent.change(screen.getByRole("textbox", { name: "追踪编号" }), { target: { value: "trace-1" } })
    fireEvent.click(screen.getByRole("button", { name: "追踪" }))
    await waitFor(() => expect(requestsTo(gateway, "GET", EVENTS_PATH).at(-1)?.path).toBe(`${EVENTS_PATH}?trace_id=trace-1`))
  })

  it("says what a refusal of the records means, and keeps the rest of the page", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { eventsStatus: 503 })
    renderPipeline(gateway)

    await screen.findByText(/无法读取调用记录/)
    expect(screen.getByRole("list", { name: "作业链路的六个阶段" })).toBeDefined()
    expect(stageWords()).toEqual([WAITING, WAITING, WAITING, WAITING, WAITING, WAITING])
  })
})

describe("the log of calls", () => {
  it("lists every call record with the time it began, its stage and the duration the platform measured", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { events: jobEventsFixture({ jobId: "job-1", runId: "run-1", traceId: "trace-1", through: 6, minute: "00" }) })
    renderPipeline(gateway)

    const table = await screen.findByRole("table", { name: "调用记录表" })
    const rows = within(table).getAllByRole("row")
    // One row of column names, then one for each of the six stages.
    expect(rows).toHaveLength(7)
    expect(table.textContent).toContain("gateway_ingest")
    expect(table.textContent).toContain("compile_validate")
    expect(table.textContent).toContain("archive")
    expect(table.textContent).toContain("911.75 ms")
    expect(table.textContent).toContain("2026-12-26T02:00:04.000000Z")
  })

  it("shows the request and the response of a record as the gateway redacted them", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { events: jobEventsFixture({ jobId: "job-1", runId: "run-1", traceId: "trace-1", through: 6, minute: "00" }) })
    renderPipeline(gateway)

    await screen.findByRole("table", { name: "调用记录表" })
    fireEvent.click(screen.getByRole("button", { name: "查看第 5 条记录的载荷" }))

    const detail = await screen.findByRole("region", { name: "载荷详情" })
    expect(detail.textContent).toContain("analyze_verify")
    // A credential's value is never kept in a call record: its mark is shown as the gateway wrote it.
    expect(within(detail).getByRole("region", { name: "脱敏后的响应" }).textContent).toContain('"authorization": "[redacted]"')
    expect(within(detail).getByRole("region", { name: "脱敏后的请求" }).textContent).toContain('"phase": "traces"')
    expect(detail.textContent).not.toContain("Bearer")
  })

  it("exports the records as the gateway's own JSON document", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    capture = captureSavedFiles()
    renderPipeline(gateway)

    await screen.findByRole("table", { name: "调用记录表" })
    gateway.answer("GET", EXPORT_PATH, () => ({ status: 200, body: { format: "json", record_count: 10, records_sha256: "a".repeat(64), records: pipelineEventsFixture().map((event) => event.event_id) } }))
    fireEvent.click(screen.getByRole("button", { name: "导出 JSON" }))

    await waitFor(() => expect(capture?.names).toEqual(["pipeline-events.json"]))
    const text = await capture?.textOf("pipeline-events.json")
    expect(text).toContain('"records_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"')
    expect(requestsTo(gateway, "GET", EXPORT_PATH)[0]?.path).toBe(`${EXPORT_PATH}?format=json`)
  })

  it("exports the records as CSV written safe for a spreadsheet when the gateway's CSV cannot be carried", async () => {
    const gateway = new FakeGateway()
    const events = jobEventsFixture({ jobId: "job-1", runId: "run-1", traceId: "=HYPERLINK(\"http://x\")", through: 2, minute: "00" })
    serve(gateway, { events })
    capture = captureSavedFiles()
    renderPipeline(gateway)

    await screen.findByRole("table", { name: "调用记录表" })
    fireEvent.click(screen.getByRole("button", { name: "导出 CSV" }))

    await waitFor(() => expect(capture?.names).toEqual(["pipeline-events.csv"]))
    const text = await capture?.textOf("pipeline-events.csv")
    expect(text).toContain("event_id,job_id,run_id,trace_id,stage,status,api_path,started_at,finished_at,elapsed_ms,request_summary,response_summary")
    // A cell a spreadsheet would read as a formula is written as text.
    expect(text).toContain("'=HYPERLINK(")
    expect(text).toContain("gateway_ingest,succeeded,/api/v1/jobs")
    expect(capture?.mimes).toEqual(["text/csv;charset=utf-8"])
  })

  it("says when the gateway refused an export, and writes no file", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { exportStatus: 403 })
    capture = captureSavedFiles()
    renderPipeline(gateway)

    await screen.findByRole("table", { name: "调用记录表" })
    fireEvent.click(screen.getByRole("button", { name: "导出 JSON" }))

    await screen.findByText(/无法导出调用记录/)
    expect(capture?.names).toEqual([])
  })

  it("asks for the records again while the followed job is still running, and stops when the page goes away", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    const view = renderPipeline(gateway)

    const jobs = await screen.findByRole("combobox", { name: "追踪的作业" })
    await waitFor(() => expect(within(jobs).getAllByRole("option")).toHaveLength(2))
    expect(requestsTo(gateway, "GET", EVENTS_PATH)).toHaveLength(1)
    expect(vi.getTimerCount()).toBe(1)

    await act(async () => {
      vi.advanceTimersByTime(3000)
    })
    await waitFor(() => expect(requestsTo(gateway, "GET", EVENTS_PATH)).toHaveLength(2))

    // A job that has finished is not asked about again.
    fireEvent.change(screen.getByRole("combobox", { name: "追踪的作业" }), { target: { value: "job-1" } })
    expect(vi.getTimerCount()).toBe(0)

    fireEvent.change(screen.getByRole("combobox", { name: "追踪的作业" }), { target: { value: "job-2" } })
    expect(vi.getTimerCount()).toBe(1)
    view.unmount()
    expect(vi.getTimerCount()).toBe(0)
  })
})

describe("which ControlPolicyPlugin versions the traced runs locked", () => {
  it("lists the versions from the runs' own manifests, and narrows the log to the runs that locked one", async () => {
    const gateway = new FakeGateway()
    serve(gateway, {
      // Two finished jobs: a run is named in a job's records once its manifest is archived.
      events: [
        ...jobEventsFixture({ jobId: "job-1", runId: "run-1", traceId: "trace-1", through: 6, minute: "00" }),
        ...jobEventsFixture({ jobId: "job-2", runId: "run-2", traceId: "trace-2", through: 6, minute: "01" }),
      ],
      manifests: {
        "run-1": lockedRunManifestFixture("run-1", { pluginId: "plugins_examples.handover_a3", version: "1.0.0" }),
        "run-2": lockedRunManifestFixture("run-2", { pluginId: "plugins_examples.handover_a3", version: "1.1.0" }),
      },
    })
    renderPipeline(gateway)

    const policies = await screen.findByRole("combobox", { name: "策略版本" })
    await waitFor(() =>
      expect(within(policies).getAllByRole("option").map((option) => option.textContent)).toEqual([
        "全部运行",
        "plugins_examples.handover_a3@1.0.0 · 1 次运行",
        "plugins_examples.handover_a3@1.1.0 · 1 次运行",
      ]),
    )
    // An analyzer is not a control policy, and is not offered as one.
    expect(within(policies).queryByRole("option", { name: /twin_window_analyzer/ })).toBeNull()

    fireEvent.change(policies, { target: { value: "plugins_examples.handover_a3@1.1.0" } })
    // The whole chain of job-2 — six records — and none of job-1.
    await waitFor(() => expect(within(screen.getByRole("table", { name: "调用记录表" })).getAllByRole("row")).toHaveLength(7))
    const table = screen.getByRole("table", { name: "调用记录表" })
    expect(table.textContent).toContain("job-2")
    expect(table.textContent).not.toContain("job-1")
  })

  it("says so when the traced runs locked no control policy, rather than offering a version there is none of", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { manifests: { "run-1": lockedRunManifestFixture("run-1"), "run-2": lockedRunManifestFixture("run-2") } })
    renderPipeline(gateway)

    await screen.findByText(/没有锁定控制策略插件/)
    expect(screen.queryByRole("combobox", { name: "策略版本" })).toBeNull()
  })
})

describe("the scheduler's controls", () => {
  it("are an Administrator's alone: an ordinary user reads a notice, and the gateway is asked nothing of the scheduler", async () => {
    const gateway = new FakeGateway(fakeUser())
    serve(gateway)
    renderPipeline(gateway)

    await screen.findByRole("table", { name: "调用记录表" })
    expect(screen.queryByRole("button", { name: "暂停队列" })).toBeNull()
    expect(screen.queryByRole("button", { name: "恢复并补算" })).toBeNull()
    expect(screen.queryByRole("button", { name: "单步诊断" })).toBeNull()
    expect(screen.queryByRole("spinbutton", { name: "最大并发 Worker 数" })).toBeNull()
    expect(screen.getByText(/调度器控制仅管理员可用/)).toBeDefined()
    expect(gateway.requests.filter((request) => request.path.startsWith("/api/v1/admin"))).toHaveLength(0)
  })

  it("show an Administrator the scheduler as it stands, read from the gateway", async () => {
    const gateway = new FakeGateway(fakeAdmin())
    serve(gateway, { scheduler: schedulerStatusFixture({ max_job_workers: 4, jobs_pending: 3, jobs_running: 2, active_workers: 2 }) })
    renderPipeline(gateway, fakeAdmin())

    const controls = await screen.findByRole("region", { name: "调度器控制" })
    await within(controls).findByText("4 个作业")
    expect(within(controls).findByText("3")).toBeDefined()
    expect(within(controls).getAllByText("2")).toHaveLength(2)
    expect(controls.textContent).toContain("2")
    expect(controls.textContent).toContain("未暂停")
  })

  it("scale the job workers only by a whole number from 1 to 32, sent as a number", async () => {
    const gateway = new FakeGateway(fakeAdmin())
    serve(gateway)
    renderPipeline(gateway, fakeAdmin())

    const field = await screen.findByRole("spinbutton", { name: "最大并发 Worker 数" })
    for (const wrong of ["3.5", "0", "33"]) {
      fireEvent.change(field, { target: { value: wrong } })
      fireEvent.click(screen.getByRole("button", { name: "应用并发数" }))
      await screen.findByText(/必须是 1 到 32 的整数/)
      expect(requestsTo(gateway, "PATCH", SCHEDULER_PATH)).toHaveLength(0)
    }

    fireEvent.change(field, { target: { value: "8" } })
    fireEvent.click(screen.getByRole("button", { name: "应用并发数" }))

    await waitFor(() => expect(requestsTo(gateway, "PATCH", SCHEDULER_PATH)).toHaveLength(1))
    expect(bodyOf(requestsTo(gateway, "PATCH", SCHEDULER_PATH)[0]!)).toEqual({ max_job_workers: 8 })
    await waitFor(() => expect(within(screen.getByRole("region", { name: "调度器控制" })).getByText("8 个作业")).toBeDefined())
    await screen.findByText(/并发上限已改为 8/)
  })

  it("pause the queue, and resume it so that the jobs waiting are run in the order they were submitted", async () => {
    const gateway = new FakeGateway(fakeAdmin())
    const scheduler = schedulerStatusFixture({ jobs_pending: 3 })
    gateway.answer("GET", SCHEDULER_PATH, () => ({ status: 200, body: { ...scheduler } }))
    gateway.answer("PATCH", SCHEDULER_PATH, (request) => {
      Object.assign(scheduler, request.body as Record<string, number | boolean | null>)
      return { status: 200, body: { ...scheduler } }
    })
    gateway.answer("GET", EVENTS_PATH, () => ({ status: 200, body: [] }))
    renderPipeline(gateway, fakeAdmin())

    fireEvent.click(await screen.findByRole("button", { name: "暂停队列" }))
    await waitFor(() => expect(bodyOf(requestsTo(gateway, "PATCH", SCHEDULER_PATH)[0]!)).toEqual({ paused: true }))
    const controls = screen.getByRole("region", { name: "调度器控制" })
    await within(controls).findByText("已暂停")
    await screen.findByText(/队列已暂停/)

    fireEvent.click(within(controls).getByRole("button", { name: "恢复并补算" }))
    await waitFor(() => expect(requestsTo(gateway, "PATCH", SCHEDULER_PATH)).toHaveLength(2))
    expect(bodyOf(requestsTo(gateway, "PATCH", SCHEDULER_PATH)[1]!)).toEqual({ paused: false })
    await within(controls).findByText("未暂停")
    await screen.findByText(/3 个排队作业将按提交顺序补算/)
  })

  it("tell an Administrator what the gateway refused, and leave the scheduler as it was", async () => {
    const gateway = new FakeGateway(fakeAdmin())
    serve(gateway, { patchStatus: 400 })
    renderPipeline(gateway, fakeAdmin())

    const field = await screen.findByRole("spinbutton", { name: "最大并发 Worker 数" })
    fireEvent.change(field, { target: { value: "4" } })
    fireEvent.click(screen.getByRole("button", { name: "应用并发数" }))

    await screen.findByText(/网关拒绝了这次调整/)
    expect(screen.getByRole("region", { name: "调度器控制" }).textContent).toContain("2")
  })
})

describe("a single step of the pipeline", () => {
  it("queues the smallest job there is, and follows it through the six stages as its records arrive", async () => {
    const gateway = new FakeGateway(fakeAdmin())
    let records = jobEventsFixture({ jobId: "job-diag", runId: "run-diag", traceId: "trace-diag", through: 2, running: true, minute: "02" })
    gateway.answer("GET", SCHEDULER_PATH, () => ({ status: 200, body: schedulerStatusFixture() }))
    gateway.answer("GET", EVENTS_PATH, (request) => ({ status: 200, body: request.path.endsWith("job_id=job-diag") ? [...records] : pipelineEventsFixture() }))
    gateway.answer("POST", DIAGNOSTIC_PATH, () => ({ status: 202, body: diagnosticJobFixture() }))
    renderPipeline(gateway, fakeAdmin())

    fireEvent.click(await screen.findByRole("button", { name: "单步诊断" }))

    await waitFor(() => expect(requestsTo(gateway, "POST", DIAGNOSTIC_PATH)).toHaveLength(1))
    await screen.findByText(/已提交诊断作业 job-diag/)
    await waitFor(() => expect(requestsTo(gateway, "GET", EVENTS_PATH).at(-1)?.path).toBe(`${EVENTS_PATH}?job_id=job-diag`))
    expect(stageWords()).toEqual([DONE, DONE, RUNNING, WAITING, WAITING, WAITING])

    // The job goes on in the gateway, not in the console: its stages light as the records say.
    records = jobEventsFixture({ jobId: "job-diag", runId: "run-diag", traceId: "trace-diag", through: 6, minute: "02" })
    fireEvent.click(screen.getByRole("button", { name: "刷新" }))
    await waitFor(() => expect(stageWords()).toEqual([DONE, DONE, DONE, DONE, DONE, DONE]))
  })

  it("says when the gateway would not queue the step", async () => {
    const gateway = new FakeGateway(fakeAdmin())
    serve(gateway, { diagnosticStatus: 403 })
    renderPipeline(gateway, fakeAdmin())

    fireEvent.click(await screen.findByRole("button", { name: "单步诊断" }))
    await screen.findByText(/无法提交诊断作业/)
  })
})
