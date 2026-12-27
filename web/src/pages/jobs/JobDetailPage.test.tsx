import { act, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { FakeGateway, fakeUser } from "../../testing/fakeGateway"
import { experimentResultFixture, jobFixture, runResultFixture } from "../../testing/jobFixtures"
import type { JobResource } from "./jobsApi"
import { renderPageAt } from "./testRoutes"

// The page tests render into the simulated browser while this machine serves
// other work: five seconds is not always enough for one test.
vi.setConfig({ testTimeout: 15000 })

/** Registers GET /api/v1/jobs/{job_id} to answer the given job. */
function serveJob(gateway: FakeGateway, job: JobResource): void {
  gateway.answer("GET", "/api/v1/jobs/job-1", () => ({ status: 200, body: job }))
}

describe("the page of one job", () => {
  it("shows the job's kind, status and scenario, and links to the run it produced", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveJob(
      gateway,
      jobFixture({
        job_kind: "single_run",
        status: "succeeded",
        result: runResultFixture({ run_id: "run-9", scenario_id: "scenario-p2p" }),
      }),
    )
    renderPageAt(gateway, "/jobs/job-1")

    const summary = await screen.findByRole("region", { name: "作业信息" })
    expect(within(summary).getByText("单次运行")).toBeDefined()
    expect(within(summary).getByText("已完成")).toBeDefined()
    expect(within(summary).getByText("scenario-p2p")).toBeDefined()

    const product = screen.getByRole("region", { name: "运行产物" })
    const link = within(product).getByRole("link", { name: "查看运行结果" })
    expect(link.getAttribute("href")).toBe("/runs/run-9")
  })

  it("links a succeeded experiment job to the experiment's page, with its run counts", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveJob(
      gateway,
      jobFixture({
        job_kind: "experiment",
        status: "succeeded",
        target_ref_id: "exp-1",
        result: experimentResultFixture({ run_count: 4, succeeded: 3, failed: 1 }),
      }),
    )
    renderPageAt(gateway, "/jobs/job-1")

    const product = await screen.findByRole("region", { name: "试验产物" })
    expect(within(product).getByRole("link", { name: "查看试验结果" }).getAttribute("href")).toBe(
      "/experiments/exp-1",
    )
    expect(within(product).getByText(/4 次运行/)).toBeDefined()
    expect(within(product).getByText(/成功 3 次/)).toBeDefined()
  })

  it("shows a failed job's error, with the gateway's message as detail", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveJob(
      gateway,
      jobFixture({
        status: "failed",
        error_code: "VALIDATION_FAILED",
        result: {
          error: {
            error_code: "VALIDATION_FAILED",
            message: "the scenario is not valid: duration_s",
            details: {},
          },
        },
      }),
    )
    renderPageAt(gateway, "/jobs/job-1")

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("作业运行失败")
    expect(alert.textContent).toContain("VALIDATION_FAILED")
    expect(alert.textContent).toContain("网关返回：the scenario is not valid: duration_s")
  })

  it("reproducing a run submits the job with the chosen replay mode and follows the new job", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    serveJob(
      gateway,
      jobFixture({
        job_kind: "single_run",
        status: "succeeded",
        result: runResultFixture({ run_id: "run-9" }),
      }),
    )
    const reproduceRequests: unknown[][] = []
    gateway.answer("POST", "/api/v1/runs/run-9/reproduce", (request) => {
      reproduceRequests.push([request.path, request.body])
      return { status: 201, body: jobFixture({ job_id: "job-2", job_kind: "reproduce", status: "running", target_ref_id: "run-9", result: { replay_mode: "live_reexec" } }) }
    })
    gateway.answer("GET", "/api/v1/jobs/job-2", () => ({
      status: 200,
      body: jobFixture({
        job_id: "job-2",
        job_kind: "reproduce",
        status: "running",
        target_ref_id: "run-9",
        result: { replay_mode: "live_reexec" },
      }),
    }))
    renderPageAt(gateway, "/jobs/job-1")

    // The reproduce form is on the page; the user picks 重新执行仿真 and submits.
    const form = await screen.findByRole("region", { name: "复现此运行" })
    await user.click(within(form).getByRole("radio", { name: "重新执行仿真" }))
    await user.click(within(form).getByRole("button", { name: "提交复现作业" }))

    // The page follows the new job: it navigates to the new job's own page.
    await screen.findByRole("heading", { name: "作业 job-2" })
    expect(reproduceRequests).toEqual([["/api/v1/runs/run-9/reproduce", { replay_mode: "live_reexec" }]])
    expect(screen.getByText("复现运行")).toBeDefined()
    expect(screen.getByText("运行中")).toBeDefined()
    const followUps = gateway.requests.filter(
      (request) => request.method === "GET" && request.path === "/api/v1/jobs/job-2",
    )
    expect(followUps.length).toBeGreaterThanOrEqual(1)
  })

  it("reproducing by default replays the recorded decisions", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    serveJob(
      gateway,
      jobFixture({
        status: "succeeded",
        result: runResultFixture({ run_id: "run-9" }),
      }),
    )
    const bodies: unknown[] = []
    gateway.answer("POST", "/api/v1/runs/run-9/reproduce", (request) => {
      bodies.push(request.body)
      return { status: 201, body: jobFixture({ job_id: "job-2", job_kind: "reproduce", status: "pending" }) }
    })
    gateway.answer("GET", "/api/v1/jobs/job-2", () => ({
      status: 200,
      body: jobFixture({ job_id: "job-2", job_kind: "reproduce", status: "pending" }),
    }))
    renderPageAt(gateway, "/jobs/job-1")

    const form = await screen.findByRole("region", { name: "复现此运行" })
    await user.click(within(form).getByRole("button", { name: "提交复现作业" }))

    await screen.findByRole("heading", { name: "作业 job-2" })
    expect(bodies).toEqual([{ replay_mode: "action_log_replay" }])
  })

  it("reports a refused reproduction and stays on the job's page", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    serveJob(
      gateway,
      jobFixture({ status: "succeeded", result: runResultFixture({ run_id: "run-9" }) }),
    )
    gateway.answer("POST", "/api/v1/runs/run-9/reproduce", () => ({
      status: 422,
      body: {
        error_code: "SEMANTIC_VALIDATION_ERROR",
        message: "run ended in timeout and has no complete results to reproduce",
        details: {},
      },
    }))
    renderPageAt(gateway, "/jobs/job-1")

    const form = await screen.findByRole("region", { name: "复现此运行" })
    await user.click(within(form).getByRole("button", { name: "提交复现作业" }))

    const notice = await screen.findByRole("status")
    expect(notice.textContent).toContain("无法提交复现作业")
    // The gateway's own message travels along as detail.
    expect(within(form).getByText(/no complete results to reproduce/)).toBeDefined()
    // Still the same job's page: the job information is still here.
    expect(screen.getByRole("region", { name: "作业信息" })).toBeDefined()
  })

  it("offers no reproduction for a job that produced no run", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveJob(
      gateway,
      jobFixture({
        job_kind: "experiment",
        status: "succeeded",
        target_ref_id: "exp-1",
        result: experimentResultFixture(),
      }),
    )
    renderPageAt(gateway, "/jobs/job-1")

    await screen.findByRole("region", { name: "试验产物" })
    expect(screen.queryByRole("region", { name: "复现此运行" })).toBeNull()
  })

  it("refreshes itself while the job is running, and shows it finish", async () => {
    vi.useFakeTimers()
    try {
      const gateway = new FakeGateway(fakeUser())
      let current = jobFixture({ job_kind: "reproduce", status: "running", target_ref_id: "run-9", result: { replay_mode: "action_log_replay" } })
      gateway.answer("GET", "/api/v1/jobs/job-1", () => ({ status: 200, body: current }))
      renderPageAt(gateway, "/jobs/job-1")

      await act(async () => {})
      expect(screen.getByText("运行中")).toBeDefined()
      const reads = () =>
        gateway.requests.filter(
          (request) => request.method === "GET" && request.path === "/api/v1/jobs/job-1",
        ).length
      expect(reads()).toBe(1)

      current = jobFixture({ job_kind: "reproduce", status: "succeeded", target_ref_id: "run-9", result: runResultFixture({ run_id: "run-9" }) })
      await act(async () => {
        vi.advanceTimersByTime(2000)
      })
      await act(async () => {})

      expect(screen.getByText("已完成")).toBeDefined()
      expect(reads()).toBe(2)
      await act(async () => {
        vi.advanceTimersByTime(10000)
      })
      await act(async () => {})
      expect(reads()).toBe(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it("shows a job of another user as not found, with a way back to the list", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.answer("GET", "/api/v1/jobs/job-1", () => ({
      status: 404,
      body: { error_code: "RESOURCE_NOT_FOUND", message: "job is not registered", details: {} },
    }))
    renderPageAt(gateway, "/jobs/job-1")

    const notice = await screen.findByText("未找到该作业：它可能不存在，或不属于当前用户。")
    expect(notice.getAttribute("role")).toBe("status")
    expect(screen.getByRole("link", { name: "返回作业列表" }).getAttribute("href")).toBe("/jobs")
  })

  it("renders nothing of its own when the gateway cannot be reached", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.goDown()
    renderPageAt(gateway, "/jobs/job-1")

    // The layout swaps the page for its unreachable notice and its 重试 while
    // the network is dead — the page itself renders no alert, no unreachable
    // sentence and no retry of its own. Trying again with the gateway back is
    // the committed layout test's subject.
    await act(async () => {})
    expect(screen.queryByRole("alert")).toBeNull()
    expect(screen.queryByRole("status")).toBeNull()
    expect(screen.queryByText("无法连接网关，请检查网络后重试。")).toBeNull()
    expect(screen.queryByRole("button", { name: "重试" })).toBeNull()
    expect(screen.queryByRole("region", { name: "作业信息" })).toBeNull()
  })
})

describe("the page of one job's layout", () => {
  it("sets the job's facts in one strip, makes the way to the results the page's main action, and sets it beside the way to reproduce the run", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveJob(
      gateway,
      jobFixture({
        job_kind: "single_run",
        status: "succeeded",
        result: runResultFixture({ run_id: "run-9", scenario_id: "scenario-p2p" }),
      }),
    )
    renderPageAt(gateway, "/jobs/job-1")

    const summary = await screen.findByRole("region", { name: "作业信息" })
    // Each fact is a value under its name, in one strip.
    expect(within(summary).getByText("类型").closest("dl")?.className.split(" ")).toContain("is-stacked")

    const product = screen.getByRole("region", { name: "运行产物" })
    const link = within(product).getByRole("link", { name: "查看运行结果" })
    // Still a link, drawn as the action the page mainly offers.
    expect(link.className.split(" ")).toEqual(expect.arrayContaining(["bg-primary", "text-primary-foreground"]))

    // What the job produced and the way to reproduce it are two short blocks, side by side.
    const reproduce = screen.getByRole("region", { name: "复现此运行" })
    expect(product.parentElement).toBe(reproduce.parentElement)
    expect(product.parentElement!.className).toContain("xl:grid-cols-2")
  })

  it("gives the facts that carry a name a machine gave — the scenario and the target — the room the short facts leave on a wide window", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveJob(
      gateway,
      jobFixture({
        job_kind: "single_run",
        status: "succeeded",
        target_ref_id: "run-0123456789abcdef0123456789abcdef",
        result: runResultFixture({ run_id: "run-0123456789abcdef0123456789abcdef", scenario_id: "binjiang-park-evening-rush-hour" }),
      }),
    )
    renderPageAt(gateway, "/jobs/job-1")

    const summary = await screen.findByRole("region", { name: "作业信息" })
    const strip = within(summary).getByText("类型").closest("dl")!
    // Five facts in the order the page lists them; on a wide window the strip names five tracks,
    // and the two a long name stands in are the ones that stretch — a short fact keeps the width
    // of its own value, so no name is folded into a narrow column beside them.
    const template = /(?:^|\s)xl:grid-cols-\[([^\]]+)\]/.exec(strip.className)?.[1] ?? ""
    const tracks = template.split("_")
    expect(tracks).toHaveLength(5)
    expect(tracks.map((track) => track.endsWith("fr)"))).toEqual([false, false, true, false, true])
  })
})
