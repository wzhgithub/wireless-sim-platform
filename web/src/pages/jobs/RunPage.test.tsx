import { screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { FakeGateway, fakeUser } from "../../testing/fakeGateway"
import {
  controlDecisionsFixture,
  metricsSummaryFixture,
  runChartsFixture,
  runManifestFixture,
  runMetricsFixture,
} from "../../testing/jobFixtures"
import { runArtifactDownloadPath } from "../../results/runData"
import { renderPageAt } from "./testRoutes"

// The page tests render into the simulated browser (the charts load ECharts)
// while this machine serves other work: five seconds is not always enough.
vi.setConfig({ testTimeout: 15000 })

const RUN_ID = "run-1"

interface RunAnswers {
  manifest?: ReturnType<typeof runManifestFixture>
  metrics?: ReturnType<typeof runMetricsFixture>
  charts?: ReturnType<typeof runChartsFixture> | "absent"
  decisions?: ReturnType<typeof controlDecisionsFixture> | "absent"
  checksums?: Partial<Record<"run-manifest" | "archive", string>>
}

/** Registers every route the run page sends, answering what the test gave. */
function serveRun(gateway: FakeGateway, answers: RunAnswers = {}): void {
  const manifest = answers.manifest ?? runManifestFixture()
  gateway.answer("GET", `/api/v1/runs/${RUN_ID}`, () => ({ status: 200, body: { manifest } }))
  gateway.answer("GET", `/api/v1/runs/${RUN_ID}/metrics`, () => ({
    status: 200,
    body: answers.metrics ?? runMetricsFixture(),
  }))
  gateway.answer("GET", `/api/v1/runs/${RUN_ID}/charts`, () => {
    if (answers.charts === "absent") {
      return {
        status: 404,
        body: { error_code: "RESOURCE_NOT_FOUND", message: "run has no packet trace", details: {} },
      }
    }
    return { status: 200, body: answers.charts ?? runChartsFixture() }
  })
  gateway.answer("GET", `/api/v1/runs/${RUN_ID}/control-decisions`, (request) => {
    if (answers.decisions === "absent") {
      return {
        status: 404,
        body: { error_code: "RESOURCE_NOT_FOUND", message: "run has no control log", details: {} },
      }
    }
    const page = answers.decisions ?? controlDecisionsFixture()
    const offset = Number(new URL(request.path, "https://console.local").searchParams.get("offset") ?? 0)
    return {
      status: 200,
      body: {
        ...page,
        offset,
        entries: offset === 0 ? page.entries.slice(0, 20) : page.entries,
      },
    }
  })
  for (const artifact of ["run-manifest", "archive"] as const) {
    const checksum = answers.checksums?.[artifact]
    gateway.answer("HEAD", `/api/v1/runs/${RUN_ID}/files/${artifact}`, () =>
      checksum === undefined
        ? { status: 404, body: "" }
        : { status: 200, body: "", headers: { ETag: `"${checksum}"` } },
    )
  }
}

describe("the page of one run", () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it("shows the summary's numbers", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveRun(gateway, {
      manifest: runManifestFixture({
        run_id: RUN_ID,
        scenario_id: "scenario-p2p",
        replay_mode: "live_reexec",
        termination_reason: "completed",
      }),
      metrics: runMetricsFixture({ metrics: metricsSummaryFixture({ mean_sinr_db: 12.3456 }) }),
    })
    renderPageAt(gateway, `/runs/${RUN_ID}`)

    const summary = await screen.findByRole("region", { name: "运行概要" })
    expect(within(summary).getByText("1,000")).toBeDefined() // the packets sent
    expect(within(summary).getByText("973")).toBeDefined() // the packets delivered
    expect(within(summary).getByText("97.3%")).toBeDefined() // the delivery ratio
    expect(within(summary).getByText("12.35 dB")).toBeDefined() // the mean SINR
    expect(within(summary).getByText("实测回放")).toBeDefined() // the confidence level
    expect(within(summary).getByText("completed")).toBeDefined() // the termination reason
    expect(within(summary).getByText("scenario-p2p")).toBeDefined()
    expect(within(summary).getByText("重新执行仿真")).toBeDefined()
  })

  it("links back to the job list and to the run's parent when it is a reproduction", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveRun(gateway, {
      manifest: runManifestFixture({ parent_run_id: "run-0" }),
    })
    renderPageAt(gateway, `/runs/${RUN_ID}`)

    await screen.findByRole("region", { name: "运行概要" })
    expect(screen.getByRole("link", { name: "返回作业列表" }).getAttribute("href")).toBe("/jobs")
    expect(screen.getByRole("link", { name: "查看父运行 run-0" }).getAttribute("href")).toBe("/runs/run-0")
  })

  it("leads from the run's page into the twin workspace, playing that run", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveRun(gateway)
    renderPageAt(gateway, `/runs/${RUN_ID}`)

    // Every run's page has a way into its playback in the workspace (ADR-0014).
    const way = await screen.findByRole("link", { name: "在孪生工作区回放" })
    expect(way.getAttribute("href")).toBe(`/twin/playback?run_id=${RUN_ID}`)
  })

  it("draws the two charts from the gateway's chart data and shows tables of the same values", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveRun(gateway)
    renderPageAt(gateway, `/runs/${RUN_ID}`)

    await screen.findByRole("region", { name: "结果图表" })
    expect(screen.getByRole("img", { name: "失败原因分布柱状图" })).toBeDefined()
    expect(screen.getByRole("img", { name: "SINR 随时间变化折线图" })).toBeDefined()
    const failures = screen.getByRole("table", { name: "失败原因分布" })
    expect(failures.textContent).toContain("SINR 过低")
    expect(failures.textContent).toContain("12")
    const sinr = screen.getByRole("table", { name: "SINR 随时间变化" })
    expect(sinr.textContent).toContain("已送达")
    expect(sinr.textContent).toContain("丢失")
  })

  it("says so when the run has no chart data", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveRun(gateway, { charts: "absent" })
    renderPageAt(gateway, `/runs/${RUN_ID}`)

    await screen.findByRole("region", { name: "结果图表" })
    expect(screen.getByText("本次运行没有图表数据。")).toBeDefined()
    expect(screen.queryByRole("img")).toBeNull()
  })

  it("lists the control decisions with the knobs written and whether the batch fell back", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveRun(gateway, { decisions: controlDecisionsFixture() })
    renderPageAt(gateway, `/runs/${RUN_ID}`)

    const table = await screen.findByRole("table", { name: "控制策略决定" })
    const rows = within(table).getAllByRole("row")
    expect(rows).toHaveLength(3) // header, then the two decisions

    const first = within(rows[1]!)
    expect(first.getByText("tx_power_control")).toBeDefined()
    expect(first.getByText("policy-1")).toBeDefined()
    expect(first.getByText("node-1")).toBeDefined()
    expect(first.getByText("tx_power_dbm = 23；fixed_channel = 3")).toBeDefined()
    expect(first.getByText("否")).toBeDefined()

    const second = within(rows[2]!)
    expect(second.getByText("channel_selection")).toBeDefined()
    expect(second.getByText("node-2, node-3")).toBeDefined()
    expect(second.getByText("是")).toBeDefined()
    expect(second.getByText("回退原因：apply window missed")).toBeDefined()
  })

  it("says so when the run has no control decisions, instead of an empty table", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveRun(gateway, { decisions: "absent" })
    renderPageAt(gateway, `/runs/${RUN_ID}`)

    await screen.findByRole("region", { name: "控制策略决定" })
    expect(screen.getByText("本次运行没有控制策略决定。")).toBeDefined()
    expect(screen.queryByRole("table", { name: "控制策略决定" })).toBeNull()
  })

  it("loads the decisions a page at a time", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    const base = controlDecisionsFixture()
    const pageOne = controlDecisionsFixture({ total: 3, entries: base.entries.slice(0, 2) })
    const pageTwo = controlDecisionsFixture({
      total: 3,
      entries: [
        {
          sim_time_s: 30,
          stage_name: "tx_power_control",
          instance_id: "policy-1",
          target_ids: ["node-4"],
          actions: [{ target_id: "node-4", knob_writes: { tx_power_dbm: 10 }, reason: "cool down" }],
          fallback_triggered: false,
          fallback_reason: "",
        },
      ],
    })
    gateway.answer("GET", `/api/v1/runs/${RUN_ID}`, () => ({
      status: 200,
      body: { manifest: runManifestFixture() },
    }))
    gateway.answer("GET", `/api/v1/runs/${RUN_ID}/metrics`, () => ({
      status: 200,
      body: runMetricsFixture(),
    }))
    gateway.answer("GET", `/api/v1/runs/${RUN_ID}/charts`, () => ({
      status: 200,
      body: runChartsFixture(),
    }))
    gateway.answer("GET", `/api/v1/runs/${RUN_ID}/control-decisions`, (request) => {
      const offset = Number(new URL(request.path, "https://console.local").searchParams.get("offset") ?? 0)
      const page = offset === 0 ? pageOne : pageTwo
      return { status: 200, body: { ...page, offset } }
    })
    for (const artifact of ["run-manifest", "archive"] as const) {
      gateway.answer("HEAD", `/api/v1/runs/${RUN_ID}/files/${artifact}`, () => ({
        status: 200,
        body: "",
        headers: { ETag: '"abc"' },
      }))
    }
    renderPageAt(gateway, `/runs/${RUN_ID}`)

    const table = await screen.findByRole("table", { name: "控制策略决定" })
    expect(within(table).getAllByRole("row")).toHaveLength(3)
    expect(within(table).queryByText("node-4")).toBeNull()

    await user.click(screen.getByRole("button", { name: "加载更多决定" }))

    expect(within(table).getAllByRole("row")).toHaveLength(4)
    expect(within(table).getByText("node-4")).toBeDefined()
    expect(screen.queryByRole("button", { name: "加载更多决定" })).toBeNull()
  })

  it("offers each raw file with its checksum, to download on the same origin", async () => {
    const gateway = new FakeGateway(fakeUser())
    // The page reads the two checksums the manifest does not carry with HEAD
    // requests of its own; the stand-in answers them like the gateway does.
    vi.stubGlobal("fetch", gateway.fetch)
    serveRun(gateway, {
      manifest: runManifestFixture({
        artifact_checksums: {
          packet_trace: "aa".repeat(32),
          event_trace: "bb".repeat(32),
          control_replay_log: "cc".repeat(32),
        },
      }),
      checksums: { "run-manifest": "dd".repeat(32), archive: "ee".repeat(32) },
    })
    renderPageAt(gateway, `/runs/${RUN_ID}`)

    const section = await screen.findByRole("region", { name: "下载原始文件" })
    // The two probed checksums arrive after the summary; wait for the last one.
    await screen.findByText("ee".repeat(32))

    for (const [artifact, name, checksum] of [
      ["packet-trace", "下载数据包记录", "aa".repeat(32)],
      ["event-trace", "下载事件记录", "bb".repeat(32)],
      ["control-log", "下载控制日志", "cc".repeat(32)],
      ["run-manifest", "下载运行清单", "dd".repeat(32)],
      ["archive", "下载全部文件", "ee".repeat(32)],
    ] as const) {
      const link = within(section).getByRole("link", { name })
      expect(link.getAttribute("href")).toBe(runArtifactDownloadPath(RUN_ID, artifact))
      // A download the browser follows on the same origin, with the session cookie.
      expect(link.getAttribute("download")).not.toBeNull()
      expect(link.getAttribute("target")).toBeNull()
      // The file's checksum travels with the offer, in text.
      expect(link.closest("tr")?.textContent).toContain(checksum)
    }
  })

  it("offers only the raw files the run has", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveRun(gateway, {
      manifest: runManifestFixture({ artifact_checksums: { packet_trace: "aa".repeat(32) } }),
      checksums: { "run-manifest": "dd".repeat(32), archive: "ee".repeat(32) },
    })
    renderPageAt(gateway, `/runs/${RUN_ID}`)

    await screen.findByRole("region", { name: "下载原始文件" })
    expect(screen.getByRole("link", { name: "下载数据包记录" })).toBeDefined()
    expect(screen.queryByRole("link", { name: "下载控制日志" })).toBeNull()
    expect(screen.queryByRole("link", { name: "下载事件记录" })).toBeNull()
  })

  it("asks the gateway for the checksums it does not state in the manifest", async () => {
    const gateway = new FakeGateway(fakeUser())
    vi.stubGlobal("fetch", gateway.fetch)
    serveRun(gateway, {
      manifest: runManifestFixture({ artifact_checksums: {} }),
      checksums: { "run-manifest": "dd".repeat(32), archive: "ee".repeat(32) },
    })
    renderPageAt(gateway, `/runs/${RUN_ID}`)

    await screen.findByRole("region", { name: "下载原始文件" })
    await screen.findByText("ee".repeat(32))
    const heads = gateway.requests.filter(
      (request) => request.method === "HEAD" && request.path.startsWith(`/api/v1/runs/${RUN_ID}/files/`),
    )
    expect(heads.map((request) => request.path)).toEqual([
      "/api/v1/runs/run-1/files/run-manifest",
      "/api/v1/runs/run-1/files/archive",
    ])
    expect(screen.getByRole("link", { name: "下载运行清单" }).closest("tr")?.textContent).toContain(
      "dd".repeat(32),
    )
  })

  it("shows a run of another user as not found, with a way back", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.answer("GET", `/api/v1/runs/${RUN_ID}`, () => ({
      status: 404,
      body: { error_code: "RESOURCE_NOT_FOUND", message: "run is not registered", details: {} },
    }))
    renderPageAt(gateway, `/runs/${RUN_ID}`)

    const notice = await screen.findByText("未找到该运行：它可能不存在，或不属于当前用户。")
    expect(notice.getAttribute("role")).toBe("status")
    expect(screen.getByRole("link", { name: "返回作业列表" }).getAttribute("href")).toBe("/jobs")
    expect(screen.queryByRole("region", { name: "运行概要" })).toBeNull()
  })

  it("renders nothing of its own when the gateway cannot be reached", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.goDown()
    renderPageAt(gateway, `/runs/${RUN_ID}`)

    // The layout swaps the page for its unreachable notice and its 重试 while
    // the network is dead — the page itself renders no alert, no unreachable
    // sentence and no retry of its own. Trying again with the gateway back is
    // the committed layout test's subject.
    await screen.findByRole("link", { name: "返回作业列表" })
    expect(screen.queryByRole("alert")).toBeNull()
    expect(screen.queryByRole("status")).toBeNull()
    expect(screen.queryByText("无法连接网关，请检查网络后重试。")).toBeNull()
    expect(screen.queryByRole("button", { name: "重试" })).toBeNull()
    expect(screen.queryByRole("region", { name: "运行概要" })).toBeNull()
  })

  it("says it is loading while the run's data is on its way", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.latencyMs = 200
    serveRun(gateway)
    renderPageAt(gateway, `/runs/${RUN_ID}`)

    expect(screen.getByRole("status").textContent).toBe("正在加载运行结果…")
    await screen.findByRole("region", { name: "运行概要" })
    expect(screen.queryByRole("status")).toBeNull()
  })
})

describe("the page of one run's layout", () => {
  it("leads with its results: the numbers stand on the page under the heading, the run's identity is one strip under them, and the charts come next", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveRun(gateway)
    renderPageAt(gateway, `/runs/${RUN_ID}`)

    const summary = await screen.findByRole("region", { name: "运行概要" })
    const header = screen.getByRole("heading", { level: 1 }).closest("header")!
    expect(header.nextElementSibling).toBe(summary)
    // The summary is not a titled panel of its own: its numbers are the first thing in it, and the
    // page's heading stands directly above them.
    expect(within(summary).queryByRole("heading")).toBeNull()
    expect(summary.firstElementChild?.textContent).toContain("发送的数据包")
    // The run's identity is a strip — each value under its name — not a two-column list.
    expect(within(summary).getByText("置信级别").closest("dl")?.className.split(" ")).toContain("is-stacked")
    expect(summary.nextElementSibling).toBe(screen.getByRole("region", { name: "结果图表" }))
  })
})
