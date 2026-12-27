import { act, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { FakeGateway, fakeUser } from "../../testing/fakeGateway"
import type { FakeRequest } from "../../testing/fakeGateway"
import { experimentResultFixture, jobFixture, runResultFixture } from "../../testing/jobFixtures"
import type { JobResource } from "./jobsApi"
import { JOBS_PAGE_SIZE } from "./JobsPage"
import { renderPageAt } from "./testRoutes"
import { stylesheetRule } from "../../testing/stylesheet"

// The page tests render into the simulated browser while this machine serves
// other work: five seconds is not always enough for one test.
vi.setConfig({ testTimeout: 15000 })

/** The listing's requests, with the way a test changes what the route answers next. */
interface JobsRequests extends Array<FakeRequest> {
  answerWith(next: JobResource[]): void
}

/** Registers the listing route; answers whatever the mutable array holds now. */
function serveJobs(gateway: FakeGateway): JobsRequests {
  let jobs: JobResource[] = []
  const requests: FakeRequest[] = []
  gateway.answer("GET", "/api/v1/jobs", (request) => {
    requests.push(request)
    return { status: 200, body: [...jobs] }
  })
  return Object.assign(requests, {
    answerWith(next: JobResource[]): void {
      jobs = next
    },
  })
}

function aFinishedSingleRun(jobId: string, runId: string, scenarioId: string): JobResource {
  return jobFixture({
    job_id: jobId,
    job_kind: "single_run",
    status: "succeeded",
    result: runResultFixture({ run_id: runId, scenario_id: scenarioId }),
  })
}

describe("the 作业 page's list", () => {
  it("lists the user's jobs newest first, with kind, status, scenario and a link to each job", async () => {
    const gateway = new FakeGateway(fakeUser())
    const requests = serveJobs(gateway)
    requests.answerWith([
      aFinishedSingleRun("job-a", "run-9", "scenario-p2p"),
      jobFixture({
        job_id: "job-b",
        job_kind: "experiment",
        status: "running",
        target_ref_id: "exp-1",
        result: experimentResultFixture({ run_count: 4 }),
      }),
    ])
    renderPageAt(gateway, "/jobs")

    const table = await screen.findByRole("table", { name: "作业" })
    const rows = within(table).getAllByRole("row")
    expect(rows).toHaveLength(3) // the header row, then the two jobs, newest first

    const first = within(rows[1]!)
    expect(first.getByText("单次运行")).toBeDefined()
    expect(first.getByText("已完成")).toBeDefined()
    expect(first.getByText("scenario-p2p")).toBeDefined()
    const firstLink = first.getByRole("link", { name: "查看作业 job-a 详情" })
    expect(firstLink.getAttribute("href")).toBe("/jobs/job-a")

    const second = within(rows[2]!)
    expect(second.getByText("试验")).toBeDefined()
    expect(second.getByText("运行中")).toBeDefined()
    expect(second.getByText("—")).toBeDefined() // the experiment's scenario is not in the listing
    expect(second.getByRole("link", { name: "查看作业 job-b 详情" }).getAttribute("href")).toBe(
      "/jobs/job-b",
    )

    // The page asks for a full page, newest first.
    expect(requests[0]?.path).toBe("/api/v1/jobs?limit=50")
  })

  it("keeps a 提交时间 column even while the gateway answers no creation time yet", async () => {
    const gateway = new FakeGateway(fakeUser())
    const requests = serveJobs(gateway)
    requests.answerWith([aFinishedSingleRun("job-a", "run-9", "scenario-p2p")])
    renderPageAt(gateway, "/jobs")

    const table = await screen.findByRole("table", { name: "作业" })
    expect(table.textContent).toContain("提交时间")
    // The gateway's listing does not carry the creation time (yet), so the cell is a dash.
    const row = within(table).getAllByRole("row")[1]!
    expect(within(row).getAllByText("—").length).toBeGreaterThanOrEqual(1)
  })

  it("shows a failed job's error beside its status", async () => {
    const gateway = new FakeGateway(fakeUser())
    const requests = serveJobs(gateway)
    requests.answerWith([
      jobFixture({
        job_id: "job-c",
        job_kind: "single_run",
        status: "failed",
        error_code: "VALIDATION_FAILED",
        result: {
          error: {
            error_code: "VALIDATION_FAILED",
            message: "the scenario is not valid: duration_s must be positive",
            details: {},
          },
        },
      }),
    ])
    renderPageAt(gateway, "/jobs")

    const table = await screen.findByRole("table", { name: "作业" })
    const row = within(table).getAllByRole("row")[1]!
    expect(within(row).getByText("失败")).toBeDefined()
    expect(within(row).getByText("作业运行失败")).toBeDefined()
    expect(within(row).getByText("VALIDATION_FAILED")).toBeDefined()
    // The gateway's own message travels along as detail.
    expect(within(row).getByText("网关返回：the scenario is not valid: duration_s must be positive"))
      .toBeDefined()
  })
})

describe("the 作业 page's pagination", () => {
  it("loads older pages with the last job as the cursor, and stops at the end", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    const firstPage: JobResource[] = Array.from({ length: JOBS_PAGE_SIZE }, (_, index) =>
      aFinishedSingleRun(`job-${index}`, `run-${index}`, "scenario-p2p"),
    )
    const olderPage: JobResource[] = Array.from({ length: 5 }, (_, index) =>
      aFinishedSingleRun(`job-${JOBS_PAGE_SIZE + index}`, `run-${JOBS_PAGE_SIZE + index}`, "scenario-p2p"),
    )
    const requests: FakeRequest[] = []
    gateway.answer("GET", "/api/v1/jobs", (request) => {
      requests.push(request)
      const before = new URL(request.path, "https://console.local").searchParams.get("before")
      return { status: 200, body: before === null ? firstPage : olderPage }
    })
    renderPageAt(gateway, "/jobs")

    const table = await screen.findByRole("table", { name: "作业" })
    expect(
      within(table).queryByRole("link", { name: "查看作业 job-54 详情" }),
    ).toBeNull()
    expect(within(table).getByRole("link", { name: "查看作业 job-49 详情" })).toBeDefined()

    await user.click(screen.getByRole("button", { name: "加载更多" }))

    expect(within(table).getByRole("link", { name: "查看作业 job-54 详情" })).toBeDefined()
    expect(
      requests.some((request) => request.path === "/api/v1/jobs?limit=50&before=job-49"),
    ).toBe(true)
    // The last page was short: there is nothing older, so the way to load more is gone.
    expect(screen.queryByRole("button", { name: "加载更多" })).toBeNull()
  })
})

describe("the 作业 page's refresh", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it("refreshes itself while a job is running, shows it finish, and then stops", async () => {
    vi.useFakeTimers()
    const gateway = new FakeGateway(fakeUser())
    const requests = serveJobs(gateway)
    requests.answerWith([jobFixture({ job_id: "job-a", job_kind: "single_run", status: "running", result: {} })])
    renderPageAt(gateway, "/jobs")

    await act(async () => {})
    const table = screen.getByRole("table", { name: "作业" })
    expect(within(table).getByText("运行中")).toBeDefined()
    expect(requests).toHaveLength(1)

    requests.answerWith([aFinishedSingleRun("job-a", "run-9", "scenario-p2p")])
    await act(async () => {
      vi.advanceTimersByTime(2000)
    })
    await act(async () => {})

    expect(requests).toHaveLength(2)
    expect(within(table).getByText("已完成")).toBeDefined()

    // Nothing is running any more: the page stops asking.
    await act(async () => {
      vi.advanceTimersByTime(10000)
    })
    await act(async () => {})
    expect(requests).toHaveLength(2)
  })
})

describe("the 作业 page's states", () => {
  it("says so when the user has no jobs yet", async () => {
    const gateway = new FakeGateway(fakeUser())
    const requests = serveJobs(gateway)
    requests.answerWith([])
    renderPageAt(gateway, "/jobs")

    expect(await screen.findByRole("heading", { name: "还没有作业" })).toBeDefined()
    expect(screen.getByText("提交一个场景后，作业会出现在这里。")).toBeDefined()
    expect(screen.queryByRole("table")).toBeNull()
  })

  it("says it is loading while the first page is on its way", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.latencyMs = 200
    const requests = serveJobs(gateway)
    requests.answerWith([aFinishedSingleRun("job-a", "run-9", "scenario-p2p")])
    renderPageAt(gateway, "/jobs")

    expect(screen.getByRole("status").textContent).toBe("正在加载作业…")
    await screen.findByRole("table", { name: "作业" })
    expect(screen.queryByRole("status")).toBeNull()
  })

  it("reports a refusal with a way to try again, and trying again loads the list", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    const requests = serveJobs(gateway)
    requests.answerWith([])
    gateway.answer("GET", "/api/v1/jobs", () => ({
      status: 500,
      body: { error_code: "INTERNAL", message: "the gateway broke", details: {} },
    }))
    renderPageAt(gateway, "/jobs")

    const notice = await screen.findByText("网关拒绝了这次请求。")
    expect(notice.getAttribute("role")).toBe("status")
    // The gateway's own message travels along as detail, beside the headline.
    expect(notice.closest("section")?.textContent).toContain("the gateway broke")

    gateway.answer("GET", "/api/v1/jobs", () => ({ status: 200, body: [aFinishedSingleRun("job-a", "run-9", "scenario-p2p")] }))
    await user.click(screen.getByRole("button", { name: "重试" }))

    expect(await screen.findByRole("table", { name: "作业" })).toBeDefined()
    expect(screen.queryByRole("status")).toBeNull()
  })

  it("reports a refusal that needs an administrator", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.answer("GET", "/api/v1/jobs", () => ({
      status: 403,
      body: { error_code: "FORBIDDEN", message: "administrator only", details: {} },
    }))
    renderPageAt(gateway, "/jobs")

    const notice = await screen.findByText("此操作需要管理员权限。")
    expect(notice.getAttribute("role")).toBe("status")
  })

  it("renders nothing of its own when the gateway cannot be reached", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.goDown()
    renderPageAt(gateway, "/jobs")

    // The layout swaps the page for its unreachable notice and its 重试 while
    // the network is dead — the page itself renders no alert, no unreachable
    // sentence and no retry of its own. Trying again with the gateway back is
    // the committed layout test's subject.
    await act(async () => {})
    expect(screen.queryByRole("alert")).toBeNull()
    expect(screen.queryByRole("status")).toBeNull()
    expect(screen.queryByText("无法连接网关，请检查网络后重试。")).toBeNull()
    expect(screen.queryByRole("button", { name: "重试" })).toBeNull()
  })
})

describe("the 作业 page's layout", () => {
  it("leads with the list: its numbers are one compact row under the heading, and the list follows them", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveJobs(gateway).answerWith([aFinishedSingleRun("job-a", "run-9", "scenario-p2p")])
    renderPageAt(gateway, "/jobs")

    const table = await screen.findByRole("table", { name: "作业" })
    // The row of numbers is found by the one name nothing else on the page has: the name's run, its
    // line, then the card; its cards are the row's own children, each with the number's name first.
    const row = screen.getByText("运行中").parentElement!.parentElement!.parentElement!
    const cards = Array.from(row.children) as HTMLElement[]
    expect(cards.map((card) => card.firstElementChild?.textContent)).toEqual(["运行中", "排队中", "已完成", "失败"])
    // Each number stands at the end of its name's line: a tally, not a tall card.
    for (const card of cards) {
      expect(card.className.split(" ")).toEqual(expect.arrayContaining(["items-center", "justify-between"]))
    }
    // The heading comes before the row and the list after it, and nothing else stands between the
    // row and the list.
    const heading = screen.getByRole("heading", { level: 1, name: "作业" })
    expect(heading.compareDocumentPosition(row) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(row.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(row.parentElement!.nextElementSibling?.contains(table) ?? false).toBe(true)
  })

  it("keeps its list as wide as its panel: a long scenario's name breaks inside its column, and every other column is only as wide as its value", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveJobs(gateway).answerWith([
      aFinishedSingleRun("job-a", "run-9", "binjiang-park-evening-rush-hour-with-pedestrians-and-vehicles-and-a-machine-dog"),
    ])
    renderPageAt(gateway, "/jobs")

    const table = await screen.findByRole("table", { name: "作业" })
    const name = within(table).getByText("binjiang-park-evening-rush-hour-with-pedestrians-and-vehicles-and-a-machine-dog")
    // The name is one a machine gave: its cell is the one that gives way — it breaks where it must,
    // instead of making the table wider than its panel, which pushed the row's status and its way
    // to the job out of view on a narrow window.
    expect(name.closest("td")!.className.split(" ")).toContain("cell-name")
    const sheet = await stylesheetRule("src/pages/jobs/jobs.css", ".jobs-table td.cell-name")
    expect(sheet).toMatch(/white-space:\s*normal/)
    expect(sheet).toMatch(/overflow-wrap:\s*anywhere/)
    // The table has no rule of its own — none that could give it a least width wider than a
    // narrow panel.
    await expect(stylesheetRule("src/pages/jobs/jobs.css", ".jobs-table")).rejects.toThrow(/has no rule/)
    // The other four columns hold one value each, kept on one line, and take no more room than it.
    for (const label of ["类型", "状态", "提交时间", "操作"]) {
      expect(within(table).getByRole("columnheader", { name: label }).className.split(" ")).toContain("w-px")
    }
  })
})
