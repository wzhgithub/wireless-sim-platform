import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { configure } from "@testing-library/react"
import { SessionProvider } from "../../session/SessionContext"
import { motionPreferred } from "../../twin/playback/playbackFixtures"
import { FakeGateway } from "../../testing/fakeGateway"
import type { FakeRequest } from "../../testing/fakeGateway"
import { playbackFramesPageFixture, playbackMetaFixture, twinRunManifestFixture } from "../../twin/api/twinFixtures"
import type { TwinSceneBundleResponseJson } from "../../twin/api/types"
import { FakeSocket, forgetSockets } from "../../twin/realtime/fakeSocket"
import { eventRecordFixture, streamListFixture, streamSnapshotFixture } from "../../twin/realtime/realtimeFixtures"
import { HighSpeedHeteroPage } from "./HighSpeedHeteroPage"
import {
  PRESET_VENUE_ID,
  enginesWithLenaFixture,
  enginesWithoutLenaFixture,
  highSpeedJobFixture,
  highSpeedPresetFixture,
  highSpeedRunFixture,
  highSpeedSessionFixture,
  highSpeedVenueResponse,
} from "../../twin/highspeed/highspeedFixtures"

/**
 * The High-Speed Heterogeneous Network corridor (features 71 and 74), as a part of the Twin
 * Workspace: the corridor's twenty base stations and thousand heterogeneous terminals drawn in the
 * scene that fills the window, with a run launched on either engine from the panel at the right and
 * followed to the run it makes, two runs of the two engines set side by side in a drawer, and live
 * data bound to its nodes.
 *
 * The two engines are never confused. A run asked of the containerized `ns-3 + 5G-LENA` engine on a
 * host that cannot run it is refused by the gateway, and the workspace says so: it shows no run, and
 * never stands the Python engine's result in for one.
 */

vi.setConfig({ testTimeout: 30000 })
// The page draws the corridor's thousand nodes; while it is drawn, a lookup may have to wait
// longer than a lookup on a light page does, all the more when other tests share the machine.
configure({ asyncUtilTimeout: 8000 })

const PRESET_PATH = "/api/v1/twin/presets/high-speed-heterogeneous"
const SESSIONS_PATH = "/api/v1/twin/sessions"
const COMPARE_PATH = "/api/v1/twin/compare"
const VENUE_PATH = `/api/v1/twin/venues/${PRESET_VENUE_ID}/versions/1.0.0`
const RUN_PATH = "/api/v1/twin/runs/run-hs"

interface Answers {
  readonly preset?: TwinSceneBundleResponseJson
  readonly presetStatus?: number
  readonly engines?: ReturnType<typeof enginesWithoutLenaFixture>
  readonly sessionStatus?: number
  readonly runs?: readonly ReturnType<typeof highSpeedRunFixture>[]
  readonly manifests?: Readonly<Record<string, unknown>>
  readonly jobs?: readonly ReturnType<typeof highSpeedJobFixture>[]
}

function serve(gateway: FakeGateway, answers: Answers = {}): void {
  gateway.answer("GET", PRESET_PATH, () =>
    answers.presetStatus === undefined
      ? { status: 200, body: answers.preset ?? highSpeedPresetFixture() }
      : { status: answers.presetStatus, body: { error_code: "RESOURCE_NOT_FOUND", message: "the preset is not installed on this host", details: {} } },
  )
  gateway.answer("GET", VENUE_PATH, () => ({ status: 200, body: highSpeedVenueResponse() }))
  gateway.answer("GET", "/api/v1/twin/engines", () => ({ status: 200, body: answers.engines ?? enginesWithoutLenaFixture() }))
  gateway.answer("GET", "/api/v1/runs", () => ({ status: 200, body: [...(answers.runs ?? [])] }))
  gateway.answer("POST", SESSIONS_PATH, (request) => {
    if (answers.sessionStatus !== undefined) {
      const engine = (request.body as { engine_backend: string }).engine_backend
      return {
        status: answers.sessionStatus,
        body: {
          error_code: "ENGINE_UNAVAILABLE",
          message: `the '${engine}' engine cannot be run on this host: docker_image_not_found`,
          details: { engine_backend: engine, reason: "docker_image_not_found" },
        },
      }
    }
    return { status: 201, body: highSpeedSessionFixture() }
  })
  gateway.answer("POST", `${SESSIONS_PATH}/session-hs/run`, () => ({ status: 202, body: highSpeedJobFixture("pending") }))
  // Each reading of the job answers with the next state the gateway went through.
  const jobStates = [...(answers.jobs ?? [highSpeedJobFixture("succeeded")])]
  gateway.answer("GET", "/api/v1/jobs/job-hs", () => ({ status: 200, body: jobStates.shift() ?? highSpeedJobFixture("succeeded") }))
  // The run's manifest is the console's own route of a run; its playback is the twin's.
  gateway.answer("GET", "/api/v1/runs/run-hs", () => ({ status: 200, body: { manifest: twinRunManifestFixture({ run_id: "run-hs", venue_ref: `${PRESET_VENUE_ID}@1.0.0` }) } }))
  gateway.answer("GET", `${RUN_PATH}/playback/meta`, () => ({ status: 200, body: playbackMetaFixture({ stationCount: 3, terminalCount: 12 }) }))
  gateway.answer("GET", `${RUN_PATH}/playback/frames`, (request) => {
    const query = new URL(request.path, "https://console.local").searchParams
    return { status: 200, body: playbackFramesPageFixture(Number(query.get("from_idx")), Number(query.get("limit")), { stationCount: 3, terminalCount: 12 }) }
  })
  gateway.answer("GET", `${RUN_PATH}/playback/detail`, () => ({ status: 200, body: { run_id: "run-hs", window_idx: 0, node_id: "ue-001", prb_allocations: [], packets: [] } }))
  gateway.answer("POST", COMPARE_PATH, () => ({
    status: 200,
    body: {
      baseline_run_id: "run-py",
      comparable: false,
      runs: [
        { run_id: "run-py", scenario_id: "high-speed-hetero", engine_backend: "python_ref", confidence_level: "model_assumption", metrics: { packet_delivery_ratio: 0.973, mean_sinr_db: 12.3456, effective_throughput_mbps: 41.5 }, unit: { packet_delivery_ratio: "ratio", mean_sinr_db: "dB", effective_throughput_mbps: "Mbit/s" } },
        { run_id: "run-lena", scenario_id: "high-speed-hetero", engine_backend: "ns3_5g_lena", confidence_level: "hybrid_calibrated", metrics: { packet_delivery_ratio: 0.991, mean_sinr_db: 14.8, effective_throughput_mbps: null }, unit: { packet_delivery_ratio: "ratio", mean_sinr_db: "dB", effective_throughput_mbps: "Mbit/s" } },
      ],
      deltas: {
        "run-lena": [
          { metric: "packet_delivery_ratio", baseline: 0.973, value: 0.991, delta: 0.018, unit: "ratio" },
          { metric: "mean_sinr_db", baseline: 12.3456, value: 14.8, delta: 2.4544, unit: "dB" },
          { metric: "effective_throughput_mbps", baseline: 41.5, value: null, delta: null, unit: "Mbit/s" },
        ],
      },
    },
  }))
  gateway.answer("GET", "/api/v1/realtime/streams", () => ({ status: 200, body: streamListFixture() }))
  gateway.answer("GET", "/api/v1/realtime/streams/site-lab-01/snapshot", () => ({ status: 200, body: streamSnapshotFixture([]) }))
  for (const [runId, manifest] of Object.entries(answers.manifests ?? {})) {
    gateway.answer("GET", `/api/v1/runs/${runId}`, () => ({ status: 200, body: { manifest } }))
  }
}

/** A page of the panel docked at the right of the workspace; its pages are tabs. */
type Page = "概览" | "基站" | "终端" | "实验" | "数据"

function openPage(page: Page): void {
  fireEvent.click(screen.getByRole("tab", { name: new RegExp(`^${page}`) }))
}

/** The line under the bar above the scene that says what the scene on screen simplifies. */
const simplificationLine = (): string => document.querySelector(".twin-workspace-simplification")?.textContent ?? ""

function renderWorkbench(gateway: FakeGateway): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={["/twin/high-speed"]}>
      <SessionProvider fetch={gateway.fetch}>
        <HighSpeedHeteroPage />
      </SessionProvider>
    </MemoryRouter>,
  )
}

const requestsTo = (gateway: FakeGateway, method: string, path: string): FakeRequest[] =>
  gateway.requests.filter((request) => request.method === method && request.path.startsWith(path))

const bodyOf = (request: FakeRequest): Record<string, unknown> => request.body as Record<string, unknown>

beforeEach(() => {
  // A playback plays by itself once its run is there, unless the person asks the browser for
  // less motion. These cases are about what a person does with a playback standing still, and
  // play it by hand, so the simulated browser is told that the person asks for less motion.
  motionPreferred(true)
  forgetSockets()
  vi.stubGlobal("WebSocket", FakeSocket)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
  window.localStorage.clear()
})

describe("the high-speed heterogeneous preset", () => {
  it("opens the workspace on the corridor: the corridor fills the scene, its controls stand in the panel beside it, and no sheet covers the scene", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderWorkbench(gateway)

    // The bar above the scene names the part of the workspace that is open and the place on screen.
    const bar = screen.getByRole("heading", { level: 1, name: "数字孪生工作区" }).closest(".twin-workspace-status") as HTMLElement
    expect(within(bar).getByText("高速异构仿真")).toBeDefined()
    expect(within(bar).getByRole("combobox", { name: "场所" }).textContent).toContain("高速异构走廊")
    // The corridor is drawn once, in the workspace's own scene: the old page's viewport of its own, in a sheet over the scene, is gone.
    await waitFor(() => expect(document.querySelector(".twin-workspace-stage [data-viewport-role='main']")).not.toBeNull())
    expect(document.querySelectorAll("[data-viewport-role='main']")).toHaveLength(1)
    expect(screen.queryByRole("dialog")).toBeNull()
    // The line under the bar says what the scene simplifies: the preset's script, and nothing computed.
    await waitFor(() => expect(simplificationLine()).toContain("没有引擎计算的结果"))
    expect(simplificationLine()).toContain("20 座基站")
  })

  it("is loaded with its standard scale: twenty base stations, a thousand terminals and eighty nodes in support, for sixty seconds", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderWorkbench(gateway)

    const scale = await screen.findByRole("region", { name: "标配规模" })
    await waitFor(() => expect(within(scale).getByText("1,000")).toBeDefined())
    expect(within(scale).getByText("20")).toBeDefined()
    expect(within(scale).getByText("80")).toBeDefined()
    expect(within(scale).getByText("1,100")).toBeDefined()
    expect(within(scale).getByText("60 s")).toBeDefined()
    expect(requestsTo(gateway, "GET", PRESET_PATH)).toHaveLength(1)

    // The breakdown of the nodes is on the experiments' page of the panel.
    openPage("实验")
    const table = screen.getByRole("table", { name: "节点构成表" })
    // The heterogeneous mix, each kind counted from the preset: stations, four kinds of terminal, and three in support.
    expect(within(table).getAllByRole("row")).toHaveLength(9)
    expect(table.textContent).toContain("步行终端")
    expect(table.textContent).toContain("车载终端")
    expect(table.textContent).toContain("列车 200")
    expect(table.textContent).toContain("无人机")
    expect(table.textContent).toContain("固定摄像头")
    expect(table.textContent).toContain("双接口中继")
    expect(table.textContent).toContain("被动监测节点")
    expect(table.textContent).toContain("干扰机")
  })

  it("says when the host does not have the preset, and leaves the rest of the page standing", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { presetStatus: 404 })
    renderWorkbench(gateway)

    await screen.findByText(/无法读取高速异构预设/)
    expect(screen.getByRole("radio", { name: /^Python 引擎/ })).toBeDefined()
    expect(screen.getByRole("button", { name: "运行这个场景" }).hasAttribute("disabled")).toBe(true)
    // The bar says the same of the scene: nothing could be read, and nothing is drawn as if it had been.
    expect(simplificationLine()).toContain("没有读到")
  })
})

describe("a run of the corridor", () => {
  it("is opened as a session on the scene and the engine chosen, run as a job, and followed to the run the job makes", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderWorkbench(gateway)
    await screen.findByRole("button", { name: "运行这个场景" })

    fireEvent.click(screen.getByRole("button", { name: "运行这个场景" }))

    await waitFor(() => expect(requestsTo(gateway, "POST", SESSIONS_PATH)).toHaveLength(1))
    const opened = bodyOf(requestsTo(gateway, "POST", SESSIONS_PATH)[0]!)
    expect(opened["engine_backend"]).toBe("python_ref")
    expect(opened["window_ms"]).toBe(100)
    expect((opened["bundle"] as { bundle_id: string }).bundle_id).toBe("high-speed-hetero")
    await waitFor(() => expect(requestsTo(gateway, "POST", `${SESSIONS_PATH}/session-hs/run`)).toHaveLength(1))
    expect(requestsTo(gateway, "POST", `${SESSIONS_PATH}/session-hs/run`)[0]?.body).toBeUndefined()

    // The job is read until it ends; the run it made is then opened in the playback.
    await waitFor(() => expect(requestsTo(gateway, "GET", `${RUN_PATH}/playback/meta`)).toHaveLength(1))
    const inspection = screen.getByRole("region", { name: "运行检查" })
    await within(inspection).findByText(/Python 引擎/)
    expect(within(inspection).queryByText(/尚未运行这个场景/)).toBeNull()
    // The run is played in the workspace's own scene: the bar names it, the playback floats over the scene, and the line under the bar says how far its numbers may be trusted.
    const bar = screen.getByRole("heading", { level: 1, name: "数字孪生工作区" }).closest(".twin-workspace-status") as HTMLElement
    await waitFor(() => expect(bar.textContent).toContain("run-hs"))
    expect(screen.getByRole("button", { name: "播放" })).toBeDefined()
    await waitFor(() =>
      expect(document.querySelector('.twin-workspace-simplification [role="note"][aria-label="数据来源与置信级别"]')).not.toBeNull(),
    )
  })

  it("is not asked of the containerized engine while the host cannot run it, and the reason is shown", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderWorkbench(gateway)
    await screen.findByRole("button", { name: "运行这个场景" })

    fireEvent.click(screen.getByRole("radio", { name: /ns-3 \+ 5G-LENA/ }))

    const launch = screen.getByRole("region", { name: "运行" })
    await within(launch).findByText(/docker_image_not_found/)
    // While the job would be computing, the bar would say so; nothing is asked of the engine the host cannot run.
    expect(screen.getByRole("heading", { level: 1, name: "数字孪生工作区" }).closest(".twin-workspace-status")?.textContent).not.toContain("计算中")
    expect(within(launch).getByRole("button", { name: "运行这个场景" }).hasAttribute("disabled")).toBe(true)
    expect(requestsTo(gateway, "POST", SESSIONS_PATH)).toHaveLength(0)
  })

  it("is shown as not having run when the gateway refuses it for the engine, with nothing put in its place", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { engines: enginesWithLenaFixture(), sessionStatus: 503 })
    renderWorkbench(gateway)
    await screen.findByRole("button", { name: "运行这个场景" })

    fireEvent.click(screen.getByRole("radio", { name: /ns-3 \+ 5G-LENA/ }))
    fireEvent.click(screen.getByRole("button", { name: "运行这个场景" }))

    const refusal = await screen.findByRole("alert")
    expect(refusal.textContent).toContain("ENGINE_UNAVAILABLE")
    expect(refusal.textContent).toContain("docker_image_not_found")
    expect(refusal.textContent).toContain("没有回退到 Python 引擎")
    // No run was made: none is asked for, and none is shown.
    expect(requestsTo(gateway, "POST", `${SESSIONS_PATH}/session-hs/run`)).toHaveLength(0)
    expect(requestsTo(gateway, "GET", RUN_PATH)).toHaveLength(0)
    expect(screen.getByText(/尚未运行这个场景/)).toBeDefined()
  })

  it("is said to have failed when the job fails, and no run is opened", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { jobs: [highSpeedJobFixture("pending"), highSpeedJobFixture("failed", { error_code: "ENGINE_EXECUTION_ERROR" })] })
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] })
    renderWorkbench(gateway)
    await screen.findByRole("button", { name: "运行这个场景" })

    fireEvent.click(screen.getByRole("button", { name: "运行这个场景" }))
    await waitFor(() => expect(requestsTo(gateway, "GET", "/api/v1/jobs/job-hs")).toHaveLength(1))
    expect(vi.getTimerCount()).toBe(1)
    await act(async () => {
      vi.advanceTimersByTime(2000)
    })

    await screen.findByText(/ENGINE_EXECUTION_ERROR/)
    expect(requestsTo(gateway, "GET", RUN_PATH)).toHaveLength(0)
    // A job that has ended is not asked about again.
    expect(vi.getTimerCount()).toBe(0)
  })

  it("stops asking about a job that is still going when the page goes away", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    // The job is still running each time it is read.
    gateway.answer("GET", "/api/v1/jobs/job-hs", () => ({ status: 200, body: highSpeedJobFixture("running") }))
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] })
    const view = renderWorkbench(gateway)
    await screen.findByRole("button", { name: "运行这个场景" })

    fireEvent.click(screen.getByRole("button", { name: "运行这个场景" }))
    await waitFor(() => expect(vi.getTimerCount()).toBe(1))
    view.unmount()

    expect(vi.getTimerCount()).toBe(0)
  })
})

describe("two runs of the two engines, side by side", () => {
  /** Opens the comparison's drawer over the scene from the experiments' page. */
  function openComparison(): void {
    openPage("实验")
    fireEvent.click(screen.getByRole("button", { name: "双引擎对比" }))
  }

  it("are compared through the platform, each named with the engine that made it", async () => {
    const gateway = new FakeGateway()
    serve(gateway, {
      runs: [highSpeedRunFixture("run-py"), highSpeedRunFixture("run-lena", "hybrid_calibrated"), highSpeedRunFixture("run-other", "model_assumption")],
      manifests: {
        "run-py": twinRunManifestFixture({ run_id: "run-py" }),
        "run-lena": twinRunManifestFixture({ run_id: "run-lena", engine_backend: "ns3_5g_lena" }),
      },
    })
    renderWorkbench(gateway)
    await screen.findByRole("button", { name: "运行这个场景" })

    // The comparison is a drawer over the scene: the corridor stays worked beside it, and the drawer names itself once.
    openComparison()
    const drawer = screen.getByRole("dialog", { name: "双引擎对比" })
    expect(within(drawer).getAllByRole("heading", { name: "双引擎对比" })).toHaveLength(1)
    fireEvent.change(await within(drawer).findByRole("combobox", { name: "基准运行" }), { target: { value: "run-py" } })
    fireEvent.change(screen.getByRole("combobox", { name: "对照运行" }), { target: { value: "run-lena" } })
    fireEvent.click(screen.getByRole("button", { name: "对比两次运行" }))

    await waitFor(() => expect(requestsTo(gateway, "POST", COMPARE_PATH)).toHaveLength(1))
    expect(bodyOf(requestsTo(gateway, "POST", COMPARE_PATH)[0]!)).toEqual({ run_ids: ["run-py", "run-lena"], baseline_run_id: "run-py" })
    const table = await screen.findByRole("table", { name: "运行对比表" })
    expect(table.textContent).toContain("Python 引擎")
    expect(table.textContent).toContain("ns-3 + 5G-LENA 引擎")
    expect(table.textContent).toContain("0.973")
    expect(table.textContent).toContain("0.991")
    expect(table.textContent).toContain("2.45 dB")
    expect(table.textContent).toContain("41.5 Mbit/s")
    // The throughput of the second run was not measured: nothing is written in its place.
    expect(table.textContent).toContain("—")
    // The two runs are not of one confidence, and the page says the deltas are to be read with care.
    await screen.findByText(/引擎或置信级别不同/)
  })

  it("asks for a comparison only once two runs are chosen", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { runs: [highSpeedRunFixture("run-py"), highSpeedRunFixture("run-lena")] })
    renderWorkbench(gateway)
    openComparison()
    const compare = await screen.findByRole("button", { name: "对比两次运行" })
    expect(compare.hasAttribute("disabled")).toBe(true)
    expect(requestsTo(gateway, "POST", COMPARE_PATH)).toHaveLength(0)
    // Nothing is chosen until a person chooses: each list says so, and shows no run as the chosen one.
    const baseline = (await screen.findByRole("combobox", { name: "基准运行" })) as HTMLSelectElement
    const other = (await screen.findByRole("combobox", { name: "对照运行" })) as HTMLSelectElement
    expect([baseline.value, other.value]).toEqual(["", ""])
    expect(baseline.selectedOptions[0]?.textContent).toBe("选择运行")
    expect(other.selectedOptions[0]?.textContent).toBe("选择运行")
  })
})

describe("live data on the corridor's nodes", () => {
  it("moves a node of the preset to where a stream reports it, and marks the reading as measured live", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderWorkbench(gateway)

    // Live data is bound on the data page of the panel.
    openPage("数据")
    fireEvent.change(await screen.findByRole("combobox", { name: "实时数据流" }), { target: { value: "site-lab-01" } })
    await waitFor(() => expect(FakeSocket.instances.length).toBeGreaterThan(0))
    const stamp = "2026-12-26T02:00:05.000Z"
    await act(async () => {
      FakeSocket.newest().receive(
        eventRecordFixture({
          index: 5,
          node_id: "ue-veh-000",
          event_time_utc: stamp,
          event: { ...eventRecordFixture().event, event_id: "evt-5", seq: 5, timestamp_utc: stamp, object_id: "TRAIN-E1-01", payload: { position_m: [4200, 0, 3], velocity_mps: [97.222, 0, 0], speed_mps: 97.222 } },
        }),
      )
    })

    const table = screen.getByRole("table", { name: "实时绑定表" })
    await waitFor(() => expect(table.textContent).toContain("ue-veh-000"))
    expect(table.textContent).toContain("4200, 0, 3")
    expect(table.textContent).toContain("live")
    expect(table.textContent).toContain("实测（实时）")
    const curve = await screen.findByRole("img", { name: "ue-veh-000 · speed_mps 迷你曲线" })
    expect(curve.closest("li")?.textContent).toContain("实测（实时）")
  })

  it("closes the live socket when the page goes away", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] })
    const view = renderWorkbench(gateway)

    openPage("数据")
    fireEvent.change(await screen.findByRole("combobox", { name: "实时数据流" }), { target: { value: "site-lab-01" } })
    await waitFor(() => expect(FakeSocket.instances).toHaveLength(1))
    const socket = FakeSocket.newest()
    view.unmount()

    expect(socket.close).toHaveBeenCalledWith(1000)
    expect(vi.getTimerCount()).toBe(0)
  })
})

describe("a thousand terminals in a list", () => {
  it("are listed so that only the rows on screen are drawn, while a search still finds any of them", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderWorkbench(gateway)
    openPage("终端")

    const list = await screen.findByRole("list", { name: "终端" })
    await waitFor(() => expect(within(list).getAllByRole("listitem").length).toBeGreaterThan(0))
    expect(within(list).getAllByRole("listitem").length).toBeLessThan(80)
    expect(screen.getByText(/共 1,000 个终端/)).toBeDefined()

    fireEvent.change(screen.getByRole("searchbox", { name: "搜索终端" }), { target: { value: "ue-uav-099" } })
    await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(1))
    expect(within(list).getByText("ue-uav-099")).toBeDefined()
  })
})
