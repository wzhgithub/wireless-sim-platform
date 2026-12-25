import { fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { afterEach, describe, expect, it } from "vitest"
import { SessionProvider } from "../../session/SessionContext"
import { FakeGateway } from "../../testing/fakeGateway"
import { fakeAdmin, fakeUser } from "../../testing/fakeGateway"
import type { FakeRequest } from "../../testing/fakeGateway"
import type { AlgorithmBenchmarkResultJson, AlgorithmSummaryJson } from "../api/types"
import { runManifestFixture } from "../../testing/jobFixtures"
import { letRejectionsSurface, watchUnhandledRejections } from "../datacenter/testRejections"
import { TwinPageProviders } from "../shared/TwinPageProviders"
import { AlgorithmsPage } from "./AlgorithmsPage"
import {
  CUSTOM_ID,
  MC_FM_ID,
  RA_CTC_ID,
  VI_RT_ID,
  archiveAssetFixture,
  benchmarkInputFixture,
  builtinAlgorithmsFixture,
  customAlgorithmFixture,
  customManifestFixture,
  lenaRunManifestFixture,
  mcFmResultFixture,
  raCtcResultFixture,
  virtRtResultFixture,
} from "./algorithmsFixtures"

/**
 * The comparison of the algorithm engines (feature 53, checklist A). The page asks nothing of an
 * algorithm beyond what the registry lists: every tab, every parameter control and every row of
 * the comparison is drawn from the answer of `GET /api/v1/twin/algorithms`, so an algorithm
 * registered while the platform runs is offered without the console changing.
 */

const ALGORITHMS_PATH = "/api/v1/twin/algorithms"
const RUN_PATH = "/api/v1/twin/algorithms/run"
const COMPARE_PATH = "/api/v1/twin/algorithms/compare"
const REGISTER_PATH = "/api/v1/twin/algorithms/register"

interface Answers {
  readonly algorithms?: readonly AlgorithmSummaryJson[]
  readonly algorithmsStatus?: number
  readonly assets?: readonly unknown[]
  readonly runs?: readonly unknown[]
  /** The manifests of the runs listed, by run id. */
  readonly manifests?: Readonly<Record<string, unknown>>
  readonly runResults?: readonly ((body: Record<string, unknown>) => AlgorithmBenchmarkResultJson)[]
  readonly compareResults?: readonly AlgorithmBenchmarkResultJson[]
  readonly runStatus?: number
  readonly registerStatus?: number
}

function serve(gateway: FakeGateway, answers: Answers = {}): void {
  gateway.answer("GET", ALGORITHMS_PATH, () =>
    answers.algorithmsStatus === undefined
      ? { status: 200, body: { algorithms: [...(answers.algorithms ?? builtinAlgorithmsFixture())] } }
      : { status: answers.algorithmsStatus, body: { error_code: "SERVICE_UNAVAILABLE", message: "the registry is not ready", details: {} } },
  )
  gateway.answer("GET", "/api/v1/assets", () => ({ status: 200, body: [...(answers.assets ?? [])] }))
  gateway.answer("GET", "/api/v1/runs", () => ({ status: 200, body: [...(answers.runs ?? [])] }))
  gateway.answer("POST", RUN_PATH, (request) => {
    if (answers.runStatus !== undefined) {
      return { status: answers.runStatus, body: { error_code: "RESOURCE_NOT_FOUND", message: "no algorithm is registered as nobody", details: {} } }
    }
    const makers = answers.runResults ?? [() => virtRtResultFixture()]
    const body = request.body as Record<string, unknown>
    const input = body["input"] as { readonly run_id: string | null } | undefined
    // A comparison on a run of the containerized engine is the request that names the run.
    const maker = input?.run_id === null ? makers[0] : (makers[1] ?? makers[0])
    return { status: 200, body: { result: maker?.(body) ?? virtRtResultFixture() } }
  })
  gateway.answer("POST", COMPARE_PATH, (request) => ({
    status: 200,
    body: {
      results: [...(answers.compareResults ?? ((request.body as { algorithm_ids: readonly string[] }).algorithm_ids.map(resultOfAlgorithm)))],
    },
  }))
  gateway.answer("POST", REGISTER_PATH, () =>
    answers.registerStatus === undefined
      ? { status: 201, body: customAlgorithmFixture() }
      : { status: answers.registerStatus, body: { error_code: "FORBIDDEN", message: "an Administrator alone may register", details: {} } },
  )
  for (const [runId, manifest] of Object.entries(answers.manifests ?? {})) {
    gateway.answer("GET", `/api/v1/runs/${runId}`, () => ({ status: 200, body: { manifest } }))
  }
}

/** What each algorithm the platform ships answers on its default input. */
function resultOfAlgorithm(algorithmId: string): AlgorithmBenchmarkResultJson {
  if (algorithmId === MC_FM_ID) {
    return mcFmResultFixture()
  }
  return algorithmId === RA_CTC_ID ? raCtcResultFixture("demo_script_reference") : virtRtResultFixture()
}

function renderAlgorithms(gateway: FakeGateway): void {
  render(
    <MemoryRouter>
      <SessionProvider fetch={gateway.fetch}>
        <TwinPageProviders>
          <AlgorithmsPage />
        </TwinPageProviders>
      </SessionProvider>
    </MemoryRouter>,
  )
}

const postsTo = (gateway: FakeGateway, path: string): FakeRequest[] =>
  gateway.requests.filter((request) => request.method === "POST" && request.path === path)

const bodyOf = (request: FakeRequest): Record<string, unknown> => request.body as Record<string, unknown>

afterEach(() => {
  window.localStorage.clear()
})

describe("the algorithms the comparison page offers", () => {
  it("opens a tab for every algorithm the platform has registered: the three it ships and a fourth a research group registered", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { algorithms: [...builtinAlgorithmsFixture(), customAlgorithmFixture()] })
    renderAlgorithms(gateway)

    const tabs = await screen.findByRole("tablist", { name: "算法" })
    await waitFor(() => expect(within(tabs).getAllByRole("tab")).toHaveLength(4))
    expect(within(tabs).getByRole("tab", { name: /VI-RT/ })).toBeDefined()
    expect(within(tabs).getByRole("tab", { name: /MC-FM/ })).toBeDefined()
    expect(within(tabs).getByRole("tab", { name: /RA-CTC/ })).toBeDefined()
    const fourth = within(tabs).getByRole("tab", { name: /Flow-Matching/ })
    // The algorithm is named as its plugin names itself, and its plugin and version are said beside it.
    expect(fourth.textContent).toContain("Flow-Matching: a field reconstructed by a learned sampler")

    fireEvent.click(fourth)
    expect(screen.getByRole("tab", { name: /Flow-Matching/ }).getAttribute("aria-selected")).toBe("true")
    // Nothing of the fourth algorithm is written in the console: its controls come from its schema.
    expect(screen.getByRole("slider", { name: "steps" })).toBeDefined()
    expect(screen.getByRole("slider", { name: "guidance" })).toBeDefined()
    expect(screen.getByRole("combobox", { name: "sampler" })).toBeDefined()
    expect(screen.getByRole("checkbox", { name: "use_ema" })).toBeDefined()
    expect(screen.queryByRole("slider", { name: "frames" })).toBeNull()
  })

  it("draws a slider for each parameter an algorithm declares, between the bounds its schema gives", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderAlgorithms(gateway)

    await screen.findByRole("slider", { name: "frames" })
    const frames = screen.getByRole("slider", { name: "frames" }) as HTMLInputElement
    expect([frames.min, frames.max, frames.step, frames.value]).toEqual(["1", "200", "1", "12"])
    const move = screen.getByRole("slider", { name: "move_m" }) as HTMLInputElement
    expect([move.min, move.max, move.step, move.value]).toEqual(["0.5", "100", "0.5", "1"])
    expect(screen.getByText("12", { selector: "output" })).toBeDefined()
  })

  it("sends the values on the sliders, exactly as the algorithm's parameters, when it is run", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { algorithms: [...builtinAlgorithmsFixture(), customAlgorithmFixture()] })
    renderAlgorithms(gateway)

    fireEvent.click(await screen.findByRole("tab", { name: /Flow-Matching/ }))
    fireEvent.change(screen.getByRole("slider", { name: "steps" }), { target: { value: "80" } })
    fireEvent.change(screen.getByRole("slider", { name: "guidance" }), { target: { value: "2.5" } })
    fireEvent.change(screen.getByRole("combobox", { name: "sampler" }), { target: { value: "dopri5" } })
    fireEvent.click(screen.getByRole("checkbox", { name: "use_ema" }))
    fireEvent.click(screen.getByRole("button", { name: "运行" }))

    await waitFor(() => expect(postsTo(gateway, RUN_PATH)).toHaveLength(1))
    expect(bodyOf(postsTo(gateway, RUN_PATH)[0]!)).toEqual({
      algorithm_id: CUSTOM_ID,
      input: benchmarkInputFixture(),
      params: { steps: 80, guidance: 2.5, sampler: "dopri5", use_ema: true },
    })
  })

  it("keeps each algorithm's values to itself when another tab is opened", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderAlgorithms(gateway)

    fireEvent.change(await screen.findByRole("slider", { name: "frames" }), { target: { value: "30" } })
    fireEvent.click(screen.getByRole("tab", { name: /MC-FM/ }))
    fireEvent.change(screen.getByRole("slider", { name: "samples" }), { target: { value: "60" } })
    fireEvent.click(screen.getByRole("tab", { name: /VI-RT/ }))

    expect((screen.getByRole("slider", { name: "frames" }) as HTMLInputElement).value).toBe("30")
    fireEvent.click(screen.getByRole("button", { name: "运行" }))
    await waitFor(() => expect(postsTo(gateway, RUN_PATH)).toHaveLength(1))
    expect(bodyOf(postsTo(gateway, RUN_PATH)[0]!)["params"]).toEqual({ frames: 30, rays: 120, move_m: 1, reuse_tolerance_m: 0.5 })
    expect(bodyOf(postsTo(gateway, RUN_PATH)[0]!)["algorithm_id"]).toBe(VI_RT_ID)
  })
})

describe("what a run of an algorithm shows", () => {
  it("shows the four steps of the pipeline as they ran: their names, their real durations and their digests", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderAlgorithms(gateway)

    fireEvent.click(await screen.findByRole("button", { name: "运行" }))

    const pipeline = await screen.findByRole("region", { name: "执行流水线" })
    await within(pipeline).findByText("Trace every frame, in full and incrementally")
    const steps = within(pipeline).getAllByRole("listitem")
    expect(steps).toHaveLength(4)
    expect(steps[0]?.textContent).toContain("Load the venue and lay out the rays")
    expect(steps[0]?.textContent).toContain("1.5 ms")
    expect(steps[1]?.textContent).toContain("0.25 ms")
    expect(steps[2]?.textContent).toContain("161.1 ms")
    expect(steps[2]?.textContent).toContain("33333333")
    expect(steps[3]?.textContent).toContain("Assemble the field of every frame and compare the two")
    expect(pipeline.textContent).toContain("已完成")
    // Every duration is the plugin's own measure, the whole run's among them.
    expect(pipeline.textContent).toContain("166.2 ms")
  })

  it("shows a step there was nothing to do for as skipped, and does not draw it as one that ran", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { runResults: [() => raCtcResultFixture("demo_script_reference")] })
    renderAlgorithms(gateway)

    fireEvent.click(await screen.findByRole("tab", { name: /RA-CTC/ }))
    fireEvent.click(screen.getByRole("button", { name: "运行" }))

    const pipeline = await screen.findByRole("region", { name: "执行流水线" })
    await within(pipeline).findByText("Set the model beside an archived curve")
    const skipped = within(pipeline).getByText("Set the model beside an archived curve").closest("li")
    expect(skipped?.textContent).toContain("已跳过")
    expect(skipped?.textContent).not.toContain("0.0 ms")
  })

  it("leads with four numbers of the result, each with its unit and where it comes from", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderAlgorithms(gateway)

    fireEvent.click(await screen.findByRole("button", { name: "运行" }))

    const numbers = await screen.findByRole("region", { name: "核心指标" })
    await within(numbers).findByText("incremental_ms")
    // Four numbers, as the checklist asks: the first four the algorithm names.
    expect(within(numbers).getAllByRole("listitem")).toHaveLength(4)
    expect(within(numbers).getByText("incremental_ms")).toBeDefined()
    expect(within(numbers).getByText("full_ms")).toBeDefined()
    expect(within(numbers).getByText("speedup")).toBeDefined()
    expect(within(numbers).getByText("rays_reused")).toBeDefined()
    expect(within(numbers).queryByText("rays_traced")).toBeNull()
    expect(within(numbers).getByText("18.4 ms")).toBeDefined()
    expect(within(numbers).getByText("142.7 ms")).toBeDefined()
    expect(within(numbers).getByText("7.76")).toBeDefined()
    expect(within(numbers).getByText("660 rays")).toBeDefined()
    // A timing was measured on this host; nothing of these four is the algorithm's own model.
    expect(within(numbers).getAllByText("本机实测")).toHaveLength(4)
    expect(within(numbers).queryByText("脚本模型估算")).toBeNull()
  })

  it("names where the result comes from, in a word: the reference implementation of a demonstration script", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderAlgorithms(gateway)

    fireEvent.click(await screen.findByRole("button", { name: "运行" }))

    const badges = await screen.findByRole("note", { name: "算法结果来源" })
    expect(badges.textContent).toContain("演示脚本参考实现")
    expect(badges.textContent).toContain("不是训练好的模型")
    expect(badges.textContent).toContain("模型假定")
  })

  it("draws each curve of the result on a chart of its own, with the same values in a table beside it", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderAlgorithms(gateway)

    fireEvent.click(await screen.findByRole("button", { name: "运行" }))

    const curves = await screen.findByRole("region", { name: "曲线" })
    await within(curves).findByRole("img", { name: "VI-RT per frame" })
    expect(within(curves).getByRole("img", { name: "full trace per frame" })).toBeDefined()
    // Two measures with two scales are never put on one chart.
    expect(within(curves).getAllByRole("img")).toHaveLength(2)
    const table = within(curves).getByRole("table", { name: "VI-RT per frame" })
    expect(within(table).getByText("1.9")).toBeDefined()
    const fullTrace = within(curves).getByRole("table", { name: "full trace per frame" })
    expect(within(fullTrace).getByText("11.2")).toBeDefined()
    expect(curves.textContent).toContain("本机实测")
  })

  it("says what a refusal of a run means, and keeps the page", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { runStatus: 404 })
    renderAlgorithms(gateway)

    fireEvent.click(await screen.findByRole("button", { name: "运行" }))

    await screen.findByText(/无法运行这个算法/)
    expect(screen.getByRole("tablist", { name: "算法" })).toBeDefined()
    expect(screen.queryByRole("region", { name: "核心指标" })).toBeNull()
  })

  it("says when the registry itself cannot be read, without an empty page", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { algorithmsStatus: 503 })
    renderAlgorithms(gateway)

    await screen.findByText(/无法读取算法列表/)
    expect(screen.queryByRole("tablist", { name: "算法" })).toBeNull()
  })
})

describe("a result set beside other data", () => {
  it("names an archived curve as the platform names it, and sends its digest with the run", async () => {
    const gateway = new FakeGateway()
    serve(gateway, {
      assets: [archiveAssetFixture("arch-ns3"), archiveAssetFixture("arch-trial", "2.0.0"), { ...archiveAssetFixture("walk-1"), kind: "trajectory_attitude" }],
      runResults: [() => raCtcResultFixture("archive_curve")],
    })
    renderAlgorithms(gateway)

    fireEvent.click(await screen.findByRole("tab", { name: /RA-CTC/ }))
    const datasets = screen.getByRole("combobox", { name: "归档曲线数据集" })
    // Only an archived curve is offered: a measured walk is another kind of asset.
    expect(within(datasets).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "不对照归档曲线",
      "arch-ns3@1.0.0",
      "arch-trial@2.0.0",
    ])
    fireEvent.change(datasets, { target: { value: "arch-ns3@1.0.0" } })
    fireEvent.click(screen.getByRole("button", { name: "运行" }))

    await waitFor(() => expect(postsTo(gateway, RUN_PATH)).toHaveLength(1))
    expect(bodyOf(postsTo(gateway, RUN_PATH)[0]!)["input"]).toEqual(
      benchmarkInputFixture({ dataset_uri: "arch-ns3@1.0.0", dataset_sha256: "a".repeat(64) }),
    )
    const badges = await screen.findByRole("note", { name: "算法结果来源" })
    expect(badges.textContent).toContain("归档曲线")
    expect(within(screen.getByRole("region", { name: "曲线" })).getByRole("img", { name: "archived queue_depth" })).toBeDefined()
  })

  it("compares the model with the channel of a run the containerized engine made, when asked to", async () => {
    const gateway = new FakeGateway()
    serve(gateway, {
      runs: [
        { run_id: "run-py", scenario_id: "high-speed-hetero", experiment_id: null, runner_state: "succeeded", termination_reason: "completed", confidence_level: "model_assumption", metrics: runManifestFixture().metrics_summary },
        { run_id: "run-lena", scenario_id: "high-speed-hetero", experiment_id: null, runner_state: "succeeded", termination_reason: "completed", confidence_level: "hybrid_calibrated", metrics: runManifestFixture().metrics_summary },
      ],
      manifests: { "run-py": runManifestFixture({ run_id: "run-py" }), "run-lena": lenaRunManifestFixture() },
      runResults: [() => raCtcResultFixture("demo_script_reference"), () => raCtcResultFixture("ns3_5g_lena")],
    })
    renderAlgorithms(gateway)

    fireEvent.click(await screen.findByRole("tab", { name: /RA-CTC/ }))
    fireEvent.click(screen.getByRole("checkbox", { name: "对照 ns-3 + 5G-LENA 运行" }))

    // Of the runs read, the one the containerized engine made is the one offered.
    const runs = await screen.findByRole("combobox", { name: "5G-LENA 运行" })
    await waitFor(() => expect(within(runs).getAllByRole("option")).toHaveLength(1))
    expect(within(runs).getByRole("option", { name: /run-lena/ })).toBeDefined()
    expect(within(runs).queryByRole("option", { name: /run-py/ })).toBeNull()
    fireEvent.change(runs, { target: { value: "run-lena" } })
    fireEvent.click(screen.getByRole("button", { name: "运行" }))

    await waitFor(() => expect(postsTo(gateway, RUN_PATH)).toHaveLength(2))
    const inputs = postsTo(gateway, RUN_PATH).map((request) => (bodyOf(request)["input"] as { run_id: string | null }).run_id)
    expect(inputs).toEqual([null, "run-lena"])
    // Where the result comes from is what the platform answered, never what the console assumed.
    const badges = await screen.findByRole("note", { name: "算法结果来源" })
    await waitFor(() => expect(badges.textContent).toContain("ns-3 + 5G-LENA"))
    expect(badges.textContent).toContain("混合校准")
    const curves = screen.getByRole("region", { name: "曲线" })
    // The model's channel and the run's are drawn on one chart, each named.
    expect(within(curves).getAllByRole("img", { name: "RA-CTC queue" })).toHaveLength(1)
    expect(curves.textContent).toContain("模型信道")
    expect(curves.textContent).toContain("ns-3 + 5G-LENA 运行的信道")
  })

  it("says plainly when none of the runs it read was made by the containerized engine, and sends nothing in its name", async () => {
    const gateway = new FakeGateway()
    serve(gateway, {
      runs: [{ run_id: "run-py", scenario_id: "lab-studio", experiment_id: null, runner_state: "succeeded", termination_reason: "completed", confidence_level: "model_assumption", metrics: runManifestFixture().metrics_summary }],
      manifests: { "run-py": runManifestFixture({ run_id: "run-py" }) },
    })
    renderAlgorithms(gateway)

    fireEvent.click(await screen.findByRole("checkbox", { name: "对照 ns-3 + 5G-LENA 运行" }))

    await screen.findByText(/没有由 ns-3 \+ 5G-LENA 引擎作出的运行/)
    expect(screen.queryByRole("combobox", { name: "5G-LENA 运行" })).toBeNull()
    expect(screen.getByRole("button", { name: "运行" }).hasAttribute("disabled")).toBe(true)
    expect(postsTo(gateway, RUN_PATH)).toHaveLength(0)
  })

  it("says when the runs cannot be read for the comparison, offers to try again, and lets no refusal go unhandled", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    let refused = true
    gateway.answer("GET", "/api/v1/runs", () =>
      refused
        ? { status: 503, body: { error_code: "SERVICE_UNAVAILABLE", message: "the runs cannot be listed now", details: {} } }
        : { status: 200, body: [] },
    )
    const unhandled = watchUnhandledRejections()
    try {
      renderAlgorithms(gateway)
      fireEvent.click(await screen.findByRole("checkbox", { name: "对照 ns-3 + 5G-LENA 运行" }))

      await screen.findByText(/无法读取运行列表/)
      expect(screen.queryByText("正在读取最近的运行")).toBeNull()
      await letRejectionsSurface()
      expect(unhandled.count()).toBe(0)

      // Asked to try again, the runs are read once more, and answered this time.
      refused = false
      fireEvent.click(screen.getByRole("button", { name: "重试" }))
      await screen.findByText(/没有由 ns-3 \+ 5G-LENA 引擎作出的运行/)
    } finally {
      unhandled.stop()
    }
  })

  it("sets every algorithm beside the others on one input, through the platform's own comparison", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderAlgorithms(gateway)

    fireEvent.click(await screen.findByRole("button", { name: "对比全部算法" }))

    await waitFor(() => expect(postsTo(gateway, COMPARE_PATH)).toHaveLength(1))
    // The three algorithms share no parameter, so each is run with its own defaults.
    expect(bodyOf(postsTo(gateway, COMPARE_PATH)[0]!)).toEqual({
      algorithm_ids: [VI_RT_ID, MC_FM_ID, RA_CTC_ID],
      input: benchmarkInputFixture(),
      params: {},
    })
    const table = await screen.findByRole("table", { name: "算法对比表" })
    expect(table.querySelectorAll("tbody tr")).toHaveLength(3)
    expect(within(table).getByText("18.4 ms")).toBeDefined()
    expect(within(table).getByText("15 packets")).toBeDefined()
    expect(table.textContent).toContain("演示脚本参考实现")
    expect(table.textContent).toContain("RA-CTC: the channel coupled with the traffic")
  })
})

describe("registering an algorithm", () => {
  it("offers the registration to an Administrator alone: an ordinary user sees no form and the gateway is asked nothing", async () => {
    const gateway = new FakeGateway(fakeUser())
    serve(gateway)
    renderAlgorithms(gateway)

    await screen.findByRole("tablist", { name: "算法" })
    expect(screen.queryByRole("button", { name: "注册" })).toBeNull()
    expect(screen.queryByRole("textbox", { name: "入口（module:Class）" })).toBeNull()
    expect(screen.getByText(/仅管理员可用/)).toBeDefined()
    expect(postsTo(gateway, REGISTER_PATH)).toHaveLength(0)
  })

  it("registers an algorithm from its manifest, and offers it at once with a tab and controls of its own", async () => {
    const gateway = new FakeGateway(fakeAdmin())
    const algorithms = builtinAlgorithmsFixture()
    gateway.answer("GET", ALGORITHMS_PATH, () => ({ status: 200, body: { algorithms: [...algorithms] } }))
    gateway.answer("GET", "/api/v1/assets", () => ({ status: 200, body: [] }))
    gateway.answer("POST", REGISTER_PATH, () => {
      algorithms.push(customAlgorithmFixture())
      return { status: 201, body: customAlgorithmFixture() }
    })
    renderAlgorithms(gateway)

    const form = await screen.findByRole("region", { name: "注册自定义算法插件" })
    fireEvent.change(within(form).getByRole("textbox", { name: "插件 ID" }), { target: { value: CUSTOM_ID } })
    fireEvent.change(within(form).getByRole("textbox", { name: "版本" }), { target: { value: "0.3.0" } })
    fireEvent.change(within(form).getByRole("textbox", { name: "入口（module:Class）" }), {
      target: { value: "research.flow_matching_benchmark:FlowMatchingBenchmark" },
    })
    fireEvent.change(within(form).getByRole("textbox", { name: "参数 Schema（JSON）" }), {
      target: { value: JSON.stringify(customManifestFixture()["config_schema"]) },
    })
    fireEvent.change(within(form).getByRole("textbox", { name: "依赖锁摘要" }), { target: { value: "d".repeat(64) } })
    fireEvent.click(within(form).getByRole("button", { name: "注册" }))

    await waitFor(() => expect(postsTo(gateway, REGISTER_PATH)).toHaveLength(1))
    const { manifest, entrypoint } = bodyOf(postsTo(gateway, REGISTER_PATH)[0]!) as { manifest: Record<string, unknown>; entrypoint: string }
    expect(manifest).toEqual(customManifestFixture())
    expect(entrypoint).toBe("research.flow_matching_benchmark:FlowMatchingBenchmark")

    // Nothing in the console names the new algorithm: its tab and its controls come from the list.
    const tabs = screen.getByRole("tablist", { name: "算法" })
    await within(tabs).findByRole("tab", { name: /Flow-Matching/ })
    fireEvent.click(within(tabs).getByRole("tab", { name: /Flow-Matching/ }))
    expect(screen.getByRole("slider", { name: "steps" })).toBeDefined()
    expect(screen.getByRole("checkbox", { name: "use_ema" })).toBeDefined()
  })

  it("tells an Administrator what the gateway refused, and offers nothing that was not registered", async () => {
    const gateway = new FakeGateway(fakeAdmin())
    serve(gateway, { registerStatus: 409 })
    renderAlgorithms(gateway)

    const form = await screen.findByRole("region", { name: "注册自定义算法插件" })
    fireEvent.change(within(form).getByRole("textbox", { name: "插件 ID" }), { target: { value: "research.x" } })
    fireEvent.change(within(form).getByRole("textbox", { name: "版本" }), { target: { value: "1.0.0" } })
    fireEvent.change(within(form).getByRole("textbox", { name: "入口（module:Class）" }), { target: { value: "research.x:X" } })
    fireEvent.change(within(form).getByRole("textbox", { name: "依赖锁摘要" }), { target: { value: "d".repeat(64) } })
    fireEvent.click(within(form).getByRole("button", { name: "注册" }))

    await screen.findByText(/网关拒绝了这次注册/)
    const tabs = screen.getByRole("tablist", { name: "算法" })
    expect(within(tabs).getAllByRole("tab")).toHaveLength(3)
    expect(within(tabs).queryByRole("tab", { name: /research\.x/ })).toBeNull()
  })
})
