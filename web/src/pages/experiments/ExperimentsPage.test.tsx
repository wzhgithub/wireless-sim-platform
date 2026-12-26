import { act, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { FakeGateway, fakeUser } from "../../testing/fakeGateway"
import type { FakeRequest } from "../../testing/fakeGateway"
import { experimentSummaryFixture } from "../../testing/experimentFixtures"
import type { ExperimentSummaryJson } from "./experimentsApi"
import { EXPERIMENTS_PAGE_SIZE } from "./ExperimentsPage"
import { renderPageAt } from "./testRoutes"
import { localTextOf } from "../../testing/timeZone"

/** The listing's requests, with the way a test changes what the route answers next. */
interface ExperimentsRequests extends Array<FakeRequest> {
  answerWith(next: ExperimentSummaryJson[]): void
}

/** Registers the listing route; answers whatever the mutable array holds now. */
function serveExperiments(gateway: FakeGateway): ExperimentsRequests {
  let experiments: ExperimentSummaryJson[] = []
  const requests: FakeRequest[] = []
  gateway.answer("GET", "/api/v1/experiments", (request) => {
    requests.push(request)
    return { status: 200, body: [...experiments] }
  })
  return Object.assign(requests, {
    answerWith(next: ExperimentSummaryJson[]): void {
      experiments = next
    },
  })
}

describe("the 试验 page's list", () => {
  it("lists the user's experiments newest first, with status, counts, times and a link to each", async () => {
    const gateway = new FakeGateway(fakeUser())
    const requests = serveExperiments(gateway)
    requests.answerWith([
      experimentSummaryFixture({
        experiment_id: "exp-a",
        status: "running",
        run_count: 4,
        succeeded_run_count: 1,
        finished_at: null,
      }),
      experimentSummaryFixture({ experiment_id: "exp-b", status: "failed", run_count: 2, succeeded_run_count: 0 }),
    ])
    renderPageAt(gateway, "/experiments")

    const table = await screen.findByRole("table", { name: "试验" })
    const rows = within(table).getAllByRole("row")
    expect(rows).toHaveLength(3) // the header row, then the two experiments, newest first

    const first = within(rows[1]!)
    expect(first.getByText("exp-a")).toBeDefined()
    expect(first.getByText("运行中")).toBeDefined()
    expect(first.getByText("4")).toBeDefined()
    expect(first.getByText("1")).toBeDefined()
    expect(first.getByText(localTextOf("2026-12-20T08:00:00Z"))).toBeDefined()
    expect(first.getByText("—")).toBeDefined() // still running: no finish time yet
    const link = first.getByRole("link", { name: "查看试验 exp-a 详情" })
    expect(link.getAttribute("href")).toBe("/experiments/exp-a")

    const second = within(rows[2]!)
    expect(second.getByText("exp-b")).toBeDefined()
    expect(second.getByText("失败")).toBeDefined()
    expect(second.getByText(localTextOf("2026-12-20T08:05:00Z"))).toBeDefined()

    // The page asks for a full page, newest first.
    expect(requests[0]?.path).toBe("/api/v1/experiments?limit=50")
  })

  it("says so when the user has no experiments yet", async () => {
    const gateway = new FakeGateway(fakeUser())
    const requests = serveExperiments(gateway)
    requests.answerWith([])
    renderPageAt(gateway, "/experiments")

    expect(await screen.findByRole("heading", { name: "还没有试验" })).toBeDefined()
    expect(screen.getByText("提交一个试验后，它会出现在这里。")).toBeDefined()
    expect(screen.queryByRole("table")).toBeNull()
  })

  it("says it is loading while the first page is on its way", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.latencyMs = 200
    const requests = serveExperiments(gateway)
    requests.answerWith([experimentSummaryFixture()])
    renderPageAt(gateway, "/experiments")

    expect(screen.getByRole("status").textContent).toBe("正在加载试验…")
    await screen.findByRole("table", { name: "试验" })
    expect(screen.queryByRole("status")).toBeNull()
  })

  it("reports a refusal with a way to try again, and trying again loads the list", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    const requests = serveExperiments(gateway)
    requests.answerWith([])
    gateway.answer("GET", "/api/v1/experiments", () => ({
      status: 500,
      body: { error_code: "INTERNAL", message: "the gateway broke", details: {} },
    }))
    renderPageAt(gateway, "/experiments")

    const notice = await screen.findByText("网关拒绝了这次请求。")
    expect(notice.getAttribute("role")).toBe("status")
    expect(notice.closest("section")?.textContent).toContain("the gateway broke")

    gateway.answer("GET", "/api/v1/experiments", () => ({
      status: 200,
      body: [experimentSummaryFixture()],
    }))
    await user.click(screen.getByRole("button", { name: "重试" }))

    expect(await screen.findByRole("table", { name: "试验" })).toBeDefined()
    expect(screen.queryByRole("status")).toBeNull()
  })

  it("reports a refusal that needs an administrator", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.answer("GET", "/api/v1/experiments", () => ({
      status: 403,
      body: { error_code: "FORBIDDEN", message: "administrator only", details: {} },
    }))
    renderPageAt(gateway, "/experiments")

    const notice = await screen.findByText("此操作需要管理员权限。")
    expect(notice.getAttribute("role")).toBe("status")
  })

  it("renders nothing of its own when the gateway cannot be reached", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.goDown()
    renderPageAt(gateway, "/experiments")

    // The layout swaps the page for its unreachable notice and its 重试 while
    // the network is dead — the page itself renders no alert, no unreachable
    // sentence and no retry of its own.
    await act(async () => {})
    expect(screen.queryByRole("alert")).toBeNull()
    expect(screen.queryByRole("status")).toBeNull()
    expect(screen.queryByText("无法连接网关，请检查网络后重试。")).toBeNull()
    expect(screen.queryByRole("button", { name: "重试" })).toBeNull()
  })
})

describe("the 试验 page's pagination", () => {
  it("loads older pages with the last experiment as the cursor, and stops at the end", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    const firstPage: ExperimentSummaryJson[] = Array.from({ length: EXPERIMENTS_PAGE_SIZE }, (_, index) =>
      experimentSummaryFixture({ experiment_id: `exp-${index}` }),
    )
    const olderPage: ExperimentSummaryJson[] = Array.from({ length: 5 }, (_, index) =>
      experimentSummaryFixture({ experiment_id: `exp-${EXPERIMENTS_PAGE_SIZE + index}` }),
    )
    const requests: FakeRequest[] = []
    gateway.answer("GET", "/api/v1/experiments", (request) => {
      requests.push(request)
      const before = new URL(request.path, "https://console.local").searchParams.get("before")
      return { status: 200, body: before === null ? firstPage : olderPage }
    })
    renderPageAt(gateway, "/experiments")

    const table = await screen.findByRole("table", { name: "试验" })
    expect(within(table).queryByRole("link", { name: "查看试验 exp-54 详情" })).toBeNull()
    expect(within(table).getByRole("link", { name: "查看试验 exp-49 详情" })).toBeDefined()

    await user.click(screen.getByRole("button", { name: "加载更多" }))

    expect(within(table).getByRole("link", { name: "查看试验 exp-54 详情" })).toBeDefined()
    expect(requests.some((request) => request.path === "/api/v1/experiments?limit=50&before=exp-49")).toBe(true)
    // The last page was short: there is nothing older, so the way to load more is gone.
    expect(screen.queryByRole("button", { name: "加载更多" })).toBeNull()
  })
})

describe("the 试验 page's layout", () => {
  it("leads with the list: its numbers are one compact row under the heading, and the list follows them", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveExperiments(gateway).answerWith([experimentSummaryFixture({ experiment_id: "exp-a", status: "succeeded" })])
    renderPageAt(gateway, "/experiments")

    const table = await screen.findByRole("table", { name: "试验" })
    // The row of numbers is found by the one name nothing else on the page has; its cards are its
    // own children, each with the number's name first.
    const row = screen.getByText("运行中").parentElement!.parentElement!
    const cards = Array.from(row.children) as HTMLElement[]
    expect(cards.map((card) => card.firstElementChild?.textContent)).toEqual(["运行中", "已完成", "失败"])
    // Each number stands at the end of its name's line: a tally, not a tall card.
    for (const card of cards) {
      expect(card.className.split(" ")).toEqual(expect.arrayContaining(["items-center", "justify-between"]))
    }
    expect(row.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(row.parentElement!.nextElementSibling?.contains(table) ?? false).toBe(true)
  })
})
