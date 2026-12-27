import { act, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { FakeGateway, fakeUser } from "../../testing/fakeGateway"
import type { FakeRequest } from "../../testing/fakeGateway"
import { experimentDetailFixture, experimentVariantFixture } from "../../testing/experimentFixtures"
import { renderPageAt } from "./testRoutes"
import { localTextOf } from "../../testing/timeZone"
import { stylesheetRule } from "../../testing/stylesheet"
import { comparisonAxisOf } from "./experimentsApi"

const EXPERIMENT_ID = "exp-1"

/** Registers the detail route; answers whatever the mutable holder points at now. */
function serveExperiment(
  gateway: FakeGateway,
): FakeRequest[] & { answerWith(next: { status: number; body: unknown }): void } {
  const requests: FakeRequest[] = []
  let answer: { status: number; body: unknown } | null = null
  gateway.answer("GET", `/api/v1/experiments/${EXPERIMENT_ID}`, (request) => {
    requests.push(request)
    return answer ?? { status: 200, body: experimentDetailFixture({ experiment_id: EXPERIMENT_ID }) }
  })
  return Object.assign(requests, {
    answerWith(next: { status: number; body: unknown }): void {
      answer = next
    },
  })
}

describe("the page of one experiment", () => {
  it("shows the experiment's summary: its status, its counts, its scenario and its times", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveExperiment(gateway)
    renderPageAt(gateway, `/experiments/${EXPERIMENT_ID}`)

    expect(await screen.findByRole("heading", { name: `试验 ${EXPERIMENT_ID}` })).toBeDefined()
    const summary = screen.getByRole("region", { name: "试验概要" })
    expect(within(summary).getByText("scenario-p2p")).toBeDefined()
    expect(within(summary).getByText("已完成")).toBeDefined()
    expect(within(summary).getByText(localTextOf("2026-12-20T08:00:00Z"))).toBeDefined()
    expect(within(summary).getByText(localTextOf("2026-12-20T08:05:00Z"))).toBeDefined()
  })

  it("has one row per run: the swept values, the seed, the status, the metrics and a link to the run", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveExperiment(gateway)
    renderPageAt(gateway, `/experiments/${EXPERIMENT_ID}`)

    const table = await screen.findByRole("table", { name: "运行对比" })
    const rows = within(table).getAllByRole("row")
    expect(rows).toHaveLength(3) // the header row, then the two variants

    const first = within(rows[1]!)
    expect(first.getByText("environment.propagation.params.exponent=2.5")).toBeDefined()
    expect(first.getByText("42")).toBeDefined()
    expect(first.getByText("已完成")).toBeDefined()
    // The run's main metrics, in the shared formatting.
    expect(first.getByText("973")).toBeDefined() // delivered packets
    expect(first.getByText("97.3%")).toBeDefined() // delivery ratio
    expect(first.getByText("12.35 dB")).toBeDefined() // mean SINR
    expect(first.getByText("4.2 ms")).toBeDefined() // mean delay
    const link = first.getByRole("link", { name: "查看运行 run-1 详情" })
    expect(link.getAttribute("href")).toBe("/runs/run-1")

    const second = within(rows[2]!)
    expect(second.getByText("environment.propagation.params.exponent=3.5")).toBeDefined()
    expect(second.getByText("91%")).toBeDefined()
    expect(second.getByText("8.25 dB")).toBeDefined()
    expect(second.getByText("5.75 ms")).toBeDefined()
  })

  it("shows a failed variant's error beside its status, with dashes for the metrics it has none of", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.answer("GET", `/api/v1/experiments/${EXPERIMENT_ID}`, () => ({
      status: 200,
      body: experimentDetailFixture({
        experiment_id: EXPERIMENT_ID,
        variants: [
          experimentVariantFixture({
            status: "failed",
            run_id: null,
            metrics: null,
            error: {
              error_code: "SIMULATION_FAILED",
              message: "the runner stopped: no route to the gateway node",
              details: {},
            },
          }),
        ],
      }),
    }))
    renderPageAt(gateway, `/experiments/${EXPERIMENT_ID}`)

    const table = await screen.findByRole("table", { name: "运行对比" })
    const row = within(table).getAllByRole("row")[1]!
    expect(within(row).getByText("失败")).toBeDefined()
    expect(within(row).getByText("这次运行失败了")).toBeDefined()
    expect(within(row).getByText("SIMULATION_FAILED")).toBeDefined()
    expect(within(row).getByText("网关返回：the runner stopped: no route to the gateway node")).toBeDefined()
    // No metrics: every metric cell is a dash, and there is no run to visit.
    expect(within(row).getAllByText("—").length).toBeGreaterThanOrEqual(4)
    expect(within(row).queryByRole("link")).toBeNull()
  })

  it("draws the line chart of the chosen metric against the chosen sweep parameter, with the same values as a table", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    serveExperiment(gateway)
    renderPageAt(gateway, `/experiments/${EXPERIMENT_ID}`)

    await screen.findByRole("table", { name: "运行对比" })

    // The chart is one labelled region the drawing library takes over.
    expect(screen.getByRole("img", { name: "对比折线图" })).toBeDefined()

    // The values the chart draws are readable as a table beside it.
    const chartTable = screen.getByRole("table", { name: "端到端送达率随 environment.propagation.params.exponent 变化" })
    const values = within(chartTable).getAllByRole("row").slice(1).map((row) => row.textContent)
    expect(values).toEqual([
      expect.stringContaining("2.5"),
      expect.stringContaining("3.5"),
    ])
    expect(values[0]).toContain("97.3%")
    expect(values[1]).toContain("91%")

    // The metric follows the user's choice: the same parameter, another metric.
    await user.selectOptions(screen.getByLabelText("指标"), "mean_sinr_db")
    const sinrTable = screen.getByRole("table", { name: "平均 SINR随 environment.propagation.params.exponent 变化" })
    const sinrValues = within(sinrTable).getAllByRole("row").slice(1).map((row) => row.textContent)
    expect(sinrValues[0]).toContain("12.35 dB")
    expect(sinrValues[1]).toContain("8.25 dB")
  })

  it("offers every swept parameter the variants carry, and follows the user's choice of parameter", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    gateway.answer("GET", `/api/v1/experiments/${EXPERIMENT_ID}`, () => ({
      status: 200,
      body: experimentDetailFixture({
        experiment_id: EXPERIMENT_ID,
        variants: [
          experimentVariantFixture({
            variant_id: "exp-1#v0001",
            sweep_values: {
              "environment.propagation.params.exponent": 2.5,
              "traffic.flows.flow-1.packet_size_bytes": 512,
            },
          }),
          experimentVariantFixture({
            variant_id: "exp-1#v0002",
            index: 1,
            run_id: "run-2",
            sweep_values: {
              "environment.propagation.params.exponent": 3.5,
              "traffic.flows.flow-1.packet_size_bytes": 1024,
            },
            metrics: {
              total_e2e_packets_sent: 1000,
              total_e2e_packets_delivered: 910,
              e2e_delivery_ratio: 0.91,
              total_hop_transmissions: 1100,
              total_hop_successes: 1050,
              mean_e2e_delay_ms: 5.75,
              mean_sinr_db: 8.25,
              failure_reason_counts: {},
              interference_edges_evaluated: 300,
              control_decisions_count: 0,
              control_fallback_count: 0,
            },
          }),
        ],
      }),
    }))
    renderPageAt(gateway, `/experiments/${EXPERIMENT_ID}`)

    await screen.findByRole("table", { name: "运行对比" })
    const parameter = screen.getByLabelText("扫描参数") as HTMLSelectElement
    const options = Array.from(parameter.options).map((option) => option.value)
    expect(options).toEqual([
      "environment.propagation.params.exponent",
      "traffic.flows.flow-1.packet_size_bytes",
    ])

    await user.selectOptions(parameter, "traffic.flows.flow-1.packet_size_bytes")
    const chartTable = screen.getByRole("table", {
      name: "端到端送达率随 traffic.flows.flow-1.packet_size_bytes 变化",
    })
    const values = within(chartTable).getAllByRole("row").slice(1).map((row) => row.textContent)
    expect(values[0]).toContain("512")
    expect(values[0]).toContain("97.3%")
    expect(values[1]).toContain("1024")
    expect(values[1]).toContain("91%")
  })

  it("says an experiment the gateway knows no variants of has no comparison, instead of an empty view", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.answer("GET", `/api/v1/experiments/${EXPERIMENT_ID}`, () => ({
      status: 200,
      body: experimentDetailFixture({ experiment_id: EXPERIMENT_ID, variants: [] }),
    }))
    renderPageAt(gateway, `/experiments/${EXPERIMENT_ID}`)

    expect(await screen.findByRole("heading", { name: `试验 ${EXPERIMENT_ID}` })).toBeDefined()
    // The summary is still there; the comparison is said to be absent, not shown empty.
    expect(screen.getByText("网关不知道这次试验各次运行的扫描参数，因此没有可对比的运行记录。")).toBeDefined()
    expect(screen.queryByRole("table", { name: "运行对比" })).toBeNull()
    expect(screen.queryByRole("img", { name: "对比折线图" })).toBeNull()
  })

  it("says it is loading while the experiment is on its way", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.latencyMs = 200
    serveExperiment(gateway)
    renderPageAt(gateway, `/experiments/${EXPERIMENT_ID}`)

    expect(screen.getByRole("status").textContent).toBe("正在加载试验…")
    await screen.findByRole("table", { name: "运行对比" })
    expect(screen.queryByRole("status")).toBeNull()
  })

  it("reports that an experiment is not there (or not the user's) with a way back to trying", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    const requests = serveExperiment(gateway)
    requests.answerWith({
      status: 404,
      body: { error_code: "RESOURCE_NOT_FOUND", message: "experiment not registered", details: {} },
    })
    renderPageAt(gateway, `/experiments/${EXPERIMENT_ID}`)

    const notice = await screen.findByText("没有这个试验，或者它不属于当前用户。")
    expect(notice.getAttribute("role")).toBe("status")

    requests.answerWith({ status: 200, body: experimentDetailFixture({ experiment_id: EXPERIMENT_ID }) })
    await user.click(screen.getByRole("button", { name: "重试" }))

    expect(await screen.findByRole("table", { name: "运行对比" })).toBeDefined()
  })

  it("renders nothing of its own when the gateway cannot be reached", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.goDown()
    renderPageAt(gateway, `/experiments/${EXPERIMENT_ID}`)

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

describe("the page of one experiment's layout", () => {
  it("leads with its results: the numbers stand on the page under the heading, the experiment's identity is one strip under them, and the comparison comes next", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveExperiment(gateway)
    renderPageAt(gateway, `/experiments/${EXPERIMENT_ID}`)

    const summary = await screen.findByRole("region", { name: "试验概要" })
    const header = screen.getByRole("heading", { level: 1 }).closest("header")!
    expect(header.nextElementSibling).toBe(summary)
    // The summary is not a titled panel of its own: its numbers are the first thing in it, and the
    // page's heading stands directly above them.
    expect(within(summary).queryByRole("heading")).toBeNull()
    expect(summary.firstElementChild?.textContent).toContain("运行数")
    // The experiment's identity is a strip — each value under its name — not a two-column list.
    expect(within(summary).getByText("状态").closest("dl")?.className.split(" ")).toContain("is-stacked")
    expect(summary.nextElementSibling).toBe(screen.getByRole("region", { name: "运行对比" }))
  })

  it("keeps its comparison as wide as its panel: the swept values break inside their column, and every other column is only as wide as its value", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveExperiment(gateway)
    renderPageAt(gateway, `/experiments/${EXPERIMENT_ID}`)

    const table = await screen.findByRole("table", { name: "运行对比" })
    // The swept values are a parameter's path and its value — a name a machine gave, the longest
    // word of the row: their cell breaks where it must, instead of making the table wider than its
    // panel with the row's way to the run out of view.
    const values = within(table).getByText("environment.propagation.params.exponent=2.5")
    expect(values.closest("td")!.className.split(" ")).toContain("cell-code")
    const sheet = await stylesheetRule("src/pages/experiments/experiments.css", ".experiments-page .comparison-table td:first-child")
    expect(sheet).toMatch(/white-space:\s*normal/)
    expect(sheet).toMatch(/overflow-wrap:\s*anywhere/)
    // The seed, the four metrics and the action hold one value each, kept on one line; the status
    // holds a tag or a failed run's reason, and takes the width of whichever it holds.
    const names = within(table).getAllByRole("columnheader").map((header) => [header.textContent ?? "", header.className.split(" ").includes("w-px")] as const)
    expect(names).toEqual([
      ["扫描参数取值", false],
      ["种子", true],
      ["状态", false],
      ["送达包数", true],
      ["送达率", true],
      ["平均 SINR", true],
      ["平均时延", true],
      ["操作", true],
    ])
  })

  it("draws a share's axis from none of it to the whole of it, and another metric's from where its numbers are", () => {
    // A delivery ratio of 100% is the whole: an axis that ran on to 160% read as if more could be delivered.
    expect(comparisonAxisOf("e2e_delivery_ratio")).toEqual({ min: 0, max: 1 })
    // A count, a level or a delay has no whole to be a share of.
    for (const key of ["total_e2e_packets_delivered", "total_e2e_packets_sent", "mean_sinr_db", "mean_e2e_delay_ms"]) {
      expect(comparisonAxisOf(key), key).toBeNull()
    }
  })
})
