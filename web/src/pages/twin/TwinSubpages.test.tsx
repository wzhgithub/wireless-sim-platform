import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { TWIN_ALGORITHMS_PATH, TWIN_DATACENTER_PATH, TWIN_PIPELINE_PATH, TWIN_REALTIME_PATH } from "../../twin/architecture/twinRoutes"
import type { ReactElement } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { SessionProvider } from "../../session/SessionContext"
import { FakeGateway } from "../../testing/fakeGateway"
import type { FakeRequest } from "../../testing/fakeGateway"
import { factoryDemoBundleFixture, factoryScenesFixture } from "../../twin/highspeed/highspeedFixtures"
import { enginesWithoutLenaFixture, highSpeedJobFixture } from "../../twin/highspeed/highspeedFixtures"
import { letRejectionsSurface, watchUnhandledRejections } from "../../twin/datacenter/testRejections"
import {
  SubpageShell,
  TwinAlgorithmsPage,
  TwinDataCenterPage,
  TwinDemosPage,
  TwinPipelinePage,
  TwinRealtimePage,
} from "./TwinSubpages"

/**
 * The twin subpages (features 74 and 76): what they share — a heading, the way back to the
 * workbench with its context kept, full screen, and a printed report — and the library of the
 * factory's five demonstrations with its automatic carousel (features 48 and 71).
 */

const SCENES_PATH = "/api/v1/twin/scenes"
const SESSIONS_PATH = "/api/v1/twin/sessions"

/**
 * The stylesheet of the subpages, as a build reads it. The test runner hands a stylesheet to a test
 * as an empty module, so its text is read from its file instead.
 */
async function stylesheetText(): Promise<string> {
  const specifier = ["node", "fs"].join(":")
  const fs = (await import(specifier)) as { readFileSync(path: string, encoding: string): string }
  // The runner's working directory is the console's own, where the test command is run from.
  return fs.readFileSync("src/pages/twin/subpages.css", "utf8")
}

/** The address of each page the workspace gathered, which opens its sheet. */
const SHEET_PATHS: Readonly<Record<string, string>> = {
  算法引擎对比: TWIN_ALGORITHMS_PATH,
  作业链路编排: TWIN_PIPELINE_PATH,
  运行数据中心: TWIN_DATACENTER_PATH,
  实时数据接入: TWIN_REALTIME_PATH,
  演示实验库: "/twin/demos",
}

/** The answers every subpage needs to open without a refusal. */
function serveQuietly(gateway: FakeGateway): void {
  gateway.answer("GET", "/api/v1/twin/algorithms", () => ({ status: 200, body: { algorithms: [] } }))
  gateway.answer("GET", "/api/v1/assets", () => ({ status: 200, body: [] }))
  gateway.answer("GET", "/api/v1/twin/pipeline/events", () => ({ status: 200, body: [] }))
  gateway.answer("GET", "/api/v1/twin/data-dictionary", () => ({ status: 200, body: { sources: [], fields: [], engine_capability_api: null } }))
  gateway.answer("GET", "/api/v1/realtime/streams", () => ({ status: 200, body: { streams: [] } }))
  gateway.answer("GET", "/api/v1/runs", () => ({ status: 200, body: [] }))
}

/** Renders a subpage as the console would mount it: inside a router and a session. */
function renderInside(element: ReactElement, path = "/twin/algorithms", client = gateway): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <SessionProvider fetch={client.fetch}>{element}</SessionProvider>
    </MemoryRouter>,
  )
}

let gateway: FakeGateway

beforeEach(() => {
  gateway = new FakeGateway()
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
  window.localStorage.clear()
})

describe("the shell of a subpage", () => {
  it("names the page, and offers the way back to the workbench exactly as it was left", () => {
    serveQuietly(gateway)
    renderInside(
      <SubpageShell title="算法引擎对比" description="把各算法引擎放到一起比较。">
        <p>页面内容</p>
      </SubpageShell>,
      "/twin/algorithms?return_to=%2Ftwin%2Fworkbench%3Fvenue%3Dlab-studio%26run_id%3Drun-old&run_id=run-9&sim_time_s=12.3&scroll_y=840",
    )

    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("算法引擎对比")
    expect(screen.getByText("页面内容")).toBeDefined()
    const back = screen.getByRole("link", { name: /返回工作台/ })
    // The workbench's own address, with the run the subpage followed written over the one it had.
    expect(back.getAttribute("href")).toBe("/twin/workbench?venue=lab-studio&run_id=run-9&sim_time_s=12.3&scroll_y=840")
  })

  it("offers no way back where the address names no twin page to return to", () => {
    serveQuietly(gateway)
    renderInside(
      <SubpageShell title="运行数据中心">
        <p>页面内容</p>
      </SubpageShell>,
      "/twin/datacenter?return_to=https%3A%2F%2Felsewhere.example%2Ftwin%2Fworkbench",
    )

    expect(screen.queryByRole("link", { name: /返回工作台/ })).toBeNull()
  })

  it("prints the page when asked, and takes the whole screen when asked", () => {
    serveQuietly(gateway)
    const print = vi.spyOn(window, "print").mockImplementation(() => undefined)
    const requestFullScreen = vi.fn(() => Promise.resolve())
    Object.defineProperty(HTMLElement.prototype, "requestFullscreen", { configurable: true, value: requestFullScreen })
    try {
      renderInside(
        <SubpageShell title="作业链路编排">
          <p>页面内容</p>
        </SubpageShell>,
      )

      fireEvent.click(screen.getByRole("button", { name: "全屏" }))
      expect(requestFullScreen).toHaveBeenCalledTimes(1)
      fireEvent.click(screen.getByRole("button", { name: "打印 / 存为 PDF" }))
      expect(print).toHaveBeenCalledTimes(1)
      expect(requestFullScreen).toHaveBeenCalledTimes(1)
    } finally {
      delete (HTMLElement.prototype as { requestFullscreen?: unknown }).requestFullscreen
    }
  })

  it("carries print rules that leave the controls out of the report and keep each block whole on the page", async () => {
    const css = await stylesheetText()
    expect(css).toMatch(/@media print/)
    // The toolbar, with the way back and the controls, is left out on paper.
    expect(css).toMatch(/@media print[\s\S]*\.subpage-no-print[\s\S]*display:\s*none\s*!important/)
    expect(css).toMatch(/@media print[\s\S]*\.subpage button[\s\S]*display:\s*none\s*!important/)
    // A block is not cut from one sheet to the next, and the tables of a report are drawn with their rules.
    expect(css).toMatch(/break-inside:\s*avoid/)
    expect(css).toMatch(/@media print[\s\S]*\.subpage th,\s*\.subpage td\s*\{[^}]*border:/)
    // Nothing in the stylesheet is loaded from another site.
    expect(css).not.toMatch(/https?:\/\//)
  })
})

describe("the twin subpages", () => {
  it.each([
    ["TwinAlgorithmsPage", TwinAlgorithmsPage, "算法引擎对比"],
    ["TwinPipelinePage", TwinPipelinePage, "作业链路编排"],
    ["TwinDataCenterPage", TwinDataCenterPage, "运行数据中心"],
    ["TwinRealtimePage", TwinRealtimePage, "实时数据接入"],
  ] as const)("%s opens over the workspace under its own heading and shows what it is for", async (_name, Page, title) => {
    serveQuietly(gateway)
    // The address each page had still opens the workspace on the sheet that holds it.
    renderInside(<Page />, SHEET_PATHS[title] ?? "/twin/algorithms")

    // Each page the workspace gathered opens as a sheet over the scene, named by its own heading of
    // the second level; the page's one heading of the first level is the workspace's.
    const sheet = screen.getByRole("dialog", { name: title })
    expect(within(sheet).getAllByRole("heading", { level: 2 })[0]?.textContent).toBe(title)
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("数字孪生工作区")
  })
})

describe("the library of the factory's demonstrations", () => {
  function serveDemos(): void {
    serveQuietly(gateway)
    gateway.answer("GET", SCENES_PATH, () => ({ status: 200, body: factoryScenesFixture() }))
    for (const bundleId of factoryScenesFixture().bundles.map((bundle) => bundle.bundle_id)) {
      gateway.answer("GET", `${SCENES_PATH}/${bundleId}`, () => ({ status: 200, body: factoryDemoBundleFixture(bundleId) }))
    }
    gateway.answer("GET", "/api/v1/twin/engines", () => ({ status: 200, body: enginesWithoutLenaFixture() }))
    gateway.answer("POST", SESSIONS_PATH, () => ({ status: 201, body: { session_id: "session-demo", owner_user_id: "usr-researcher", engine_backend: "python_ref", window_ms: 100, venue: { venue_id: "factory-demo", version: "1.0.0", sha256: "a".repeat(64) }, latest_edit_seq: null, base_run_id: null, created_at: "2026-12-26T03:00:00Z", updated_at: "2026-12-26T03:00:00Z" } }))
    gateway.answer("POST", `${SESSIONS_PATH}/session-demo/run`, () => ({ status: 202, body: highSpeedJobFixture("pending", { job_id: "job-demo" }) }))
    gateway.answer("GET", "/api/v1/jobs/job-demo", () => ({ status: 200, body: highSpeedJobFixture("succeeded", { job_id: "job-demo" }) }))
  }

  const requestsTo = (method: string, path: string): FakeRequest[] => gateway.requests.filter((request) => request.method === method && request.path.startsWith(path))

  beforeEach(() => {
    // Only the carousel's own clock is the test's.
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] })
  })

  it("loads the five demonstrations of the factory hall, each of sixty seconds", async () => {
    serveDemos()
    renderInside(<TwinDemosPage />, "/twin/demos")

    const library = await screen.findByRole("list", { name: "演示实验" })
    await waitFor(() => expect(within(library).getAllByRole("listitem")).toHaveLength(5))
    const names = within(library).getAllByRole("listitem").map((item) => item.textContent ?? "")
    expect(names[0]).toContain("AGV 移动巡检")
    expect(names[1]).toContain("无线场重构")
    expect(names[2]).toContain("多路视频回传")
    expect(names[3]).toContain("机器人协同控制")
    expect(names[4]).toContain("基站协同调控")
    for (const name of names) {
      expect(name).toContain("60 s")
    }
    // The sheet names itself once: the library it holds draws no second heading of that name, and
    // keeps its carousel's controls in a row above the demonstrations.
    const sheet = screen.getByRole("dialog", { name: "演示实验库" })
    expect(within(sheet).getAllByRole("heading", { name: "演示实验库" })).toHaveLength(1)
    expect(within(sheet).getByRole("button", { name: "下一个" })).toBeDefined()
    expect(within(sheet).getByRole("checkbox", { name: "自动轮播" })).toBeDefined()
  })

  it("shows the chosen demonstration's story and its script, and offers to run it", async () => {
    serveDemos()
    renderInside(<TwinDemosPage />, "/twin/demos")

    const stage = await screen.findByRole("region", { name: "当前演示" })
    await within(stage).findByText(/Both AGVs are sent along their routes/)
    const script = within(stage).getByRole("table", { name: "演示时间轴" })
    expect(script.textContent).toContain("移动")
    expect(script.textContent).toContain("agv-patrol-1")
    expect(within(stage).getAllByRole("row")).toHaveLength(3)

    fireEvent.click(screen.getByRole("button", { name: "选择「基站协同调控」" }))
    await within(stage).findByText(/taken off the air for twenty seconds/)
    expect(within(stage).getByRole("table", { name: "演示时间轴" }).textContent).toContain("关闭基站")
  })

  it("adds a disturbance to a copy of a demonstration's script and runs the scene with it", async () => {
    serveDemos()
    renderInside(<TwinDemosPage />, "/twin/demos")

    const stage = await screen.findByRole("region", { name: "当前演示" })
    fireEvent.change(await within(stage).findByRole("combobox", { name: "扰动基站" }), { target: { value: "bs-2" } })
    fireEvent.change(within(stage).getByRole("slider", { name: "扰动发生时刻" }), { target: { value: "20" } })
    fireEvent.change(within(stage).getByRole("slider", { name: "扰动持续时长" }), { target: { value: "10" } })
    fireEvent.click(within(stage).getByRole("button", { name: "加入扰动" }))

    const script = within(stage).getByRole("table", { name: "演示时间轴" })
    await waitFor(() => expect(script.textContent).toContain("关闭基站"))
    expect(script.textContent).toContain("20 s")
    expect(script.textContent).toContain("扰动")

    fireEvent.click(within(stage).getByRole("button", { name: "运行这个演示" }))
    await waitFor(() => expect(requestsTo("POST", SESSIONS_PATH)).toHaveLength(1))
    const opened = requestsTo("POST", SESSIONS_PATH)[0]?.body as { bundle: { timeline_actions: { action_id: string; at_s: number; params: { on: boolean } }[] } }
    // The script is sent in the order it runs, the disturbance among the demonstration's own actions.
    expect(opened.bundle.timeline_actions.map((action) => [action.action_id, action.at_s, action.params.on])).toEqual([
      ["move-agv-01-10", 10, undefined],
      ["disturbance-bs-2-off", 20, false],
      ["move-agv-02-25", 25, undefined],
      ["disturbance-bs-2-on", 30, true],
    ])

    // Taking the disturbance out puts the demonstration's own script back.
    fireEvent.click(within(stage).getByRole("button", { name: "清除扰动" }))
    await waitFor(() => expect(within(stage).getByRole("table", { name: "演示时间轴" }).textContent).not.toContain("关闭基站"))
  })

  it("keeps the carousel on the first demonstration while the library is still being read, whatever is pressed", async () => {
    serveDemos()
    // The listing is held back until the test lets it go, as a slow gateway would hold it.
    let release = (): void => undefined
    const held = new Promise<void>((resolve) => {
      release = resolve
    })
    gateway.answer("GET", SCENES_PATH, async () => {
      await held
      return { status: 200, body: factoryScenesFixture() }
    })
    renderInside(<TwinDemosPage />, "/twin/demos")

    const previous = await screen.findByRole("button", { name: "上一个" })
    const next = screen.getByRole("button", { name: "下一个" })
    expect(previous.hasAttribute("disabled")).toBe(true)
    expect(next.hasAttribute("disabled")).toBe(true)
    // Pressed all the same, they leave nothing behind that could spoil the first demonstration.
    previous.click()
    next.click()
    await act(async () => {
      vi.advanceTimersByTime(16000)
      release()
    })

    const first = await screen.findByRole("button", { name: "选择「AGV 移动巡检」" })
    await waitFor(() => expect(first.getAttribute("aria-current")).toBe("true"))
    expect(within(screen.getByRole("dialog", { name: "演示实验库" })).getByRole("heading", { level: 3 }).textContent).toContain("AGV 移动巡检")
  })

  it("says when a demonstration cannot be read, instead of waiting for it forever, and lets no refusal go unhandled", async () => {
    serveDemos()
    const broken = factoryScenesFixture().bundles[2]?.bundle_id ?? ""
    gateway.answer("GET", `${SCENES_PATH}/${broken}`, () => ({
      status: 503,
      body: { error_code: "SERVICE_UNAVAILABLE", message: "this scene cannot be read now", details: {} },
    }))
    const unhandled = watchUnhandledRejections()
    try {
      renderInside(<TwinDemosPage />, "/twin/demos")

      await screen.findByText(/无法读取演示实验库/)
      await letRejectionsSurface()
      expect(screen.queryByText("正在读取演示实验库…")).toBeNull()
      expect(unhandled.count()).toBe(0)
    } finally {
      unhandled.stop()
    }
  })

  it("cycles through all five demonstrations and back to the first, and stops cleanly when paused or when the page goes away", async () => {
    serveDemos()
    const view = renderInside(<TwinDemosPage />, "/twin/demos")
    const stage = await screen.findByRole("region", { name: "当前演示" })
    await within(stage).findByText(/Both AGVs are sent along their routes/)
    expect(vi.getTimerCount()).toBe(1)

    const shown = async (): Promise<string> => (await within(stage).findByRole("heading", { level: 3 })).textContent ?? ""
    for (const name of ["无线场重构", "多路视频回传", "机器人协同控制", "基站协同调控", "AGV 移动巡检"]) {
      await act(async () => {
        vi.advanceTimersByTime(8000)
      })
      await waitFor(() => expect(stage.textContent).toContain(name))
    }
    expect(await shown()).toContain("AGV 移动巡检")

    // Paused, the carousel keeps the demonstration it is on and keeps no clock.
    fireEvent.click(screen.getByRole("checkbox", { name: "自动轮播" }))
    expect(vi.getTimerCount()).toBe(0)
    await act(async () => {
      vi.advanceTimersByTime(16000)
    })
    expect(await shown()).toContain("AGV 移动巡检")

    // Resumed, it keeps one clock again; a page that goes away lets it go.
    fireEvent.click(screen.getByRole("checkbox", { name: "自动轮播" }))
    expect(vi.getTimerCount()).toBe(1)
    view.unmount()
    expect(vi.getTimerCount()).toBe(0)
  })

  it("renders no nested main landmark inside the console shell", () => {
    const { container } = render(
      <MemoryRouter>
        <SubpageShell title="无嵌套主区域">
          <p>内容</p>
        </SubpageShell>
      </MemoryRouter>,
    )
    expect(container.querySelectorAll("main")).toHaveLength(0)
  })
})
