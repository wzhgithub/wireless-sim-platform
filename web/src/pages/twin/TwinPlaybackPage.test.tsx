import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { SessionProvider } from "../../session/SessionContext"
import { motionPreferred } from "../../twin/playback/playbackFixtures"
import { FakeGateway } from "../../testing/fakeGateway"
import {
  DIGESTS,
  playbackDetailFixture,
  playbackFramesPageFixture,
  playbackMetaFixture,
  stationId,
  twinRunManifestFixture,
  venueFixture,
} from "../../twin/api/twinFixtures"
import { TwinPlaybackPage } from "./TwinPlaybackPage"

/**
 * Most of what the page does is the same for a run of any size, and the simulated browser draws
 * a thousand terminals slowly: so the page is opened on a small run, and on a run of the
 * standard size only where the test is about that size.
 */
const shape: Shape = { stationCount: 3, terminalCount: 60 }
/** The high-speed heterogeneous preset's scale: a thousand terminals. */
const LARGE_RUN: Shape = { stationCount: 3, terminalCount: 1100 }
const PLAYBACK = "/twin/playback?run_id=run-1"

// The tests that draw a thousand terminals take seconds while other work shares the machine.
vi.setConfig({ testTimeout: 30000 })

type Shape = { readonly stationCount: number; readonly terminalCount: number }

/**
 * Each page of frames as the gateway answers it, made once for the whole file: a page of a
 * thousand terminals holds fifty thousand readings, and the stand-in would otherwise build it
 * and write it out as text again for every test that reads it.
 */
const pageTexts = new Map<string, string>()
const metaOfCast = new Map<string, ReturnType<typeof playbackMetaFixture>>()

function metaOf(shapeOfCast: Shape): ReturnType<typeof playbackMetaFixture> {
  const key = `${shapeOfCast.stationCount}/${shapeOfCast.terminalCount}`
  let meta = metaOfCast.get(key)
  if (meta === undefined) {
    meta = playbackMetaFixture(shapeOfCast)
    metaOfCast.set(key, meta)
  }
  return meta
}

/** The page of frames read from `fromIdx`, as text: the stand-in answers a string as it is. */
function pageText(fromIdx: number, limit: number, shapeOfCast: Shape): string {
  const key = `${shapeOfCast.stationCount}/${shapeOfCast.terminalCount}/${fromIdx}/${limit}`
  let text = pageTexts.get(key)
  if (text === undefined) {
    text = JSON.stringify(playbackFramesPageFixture(fromIdx, limit, shapeOfCast))
    pageTexts.set(key, text)
  }
  return text
}

/** Where the gateway keeps one version of a venue, as its route names it. */
const VENUE_DOCUMENT = "/api/v1/twin/venues/lab-studio/versions/1.0.0"

interface Answers {
  /** A smaller cast, for a test that plays the run on for a while. */
  readonly shape?: Shape
  /** The station of the cast that its scenario types as the core gateway, as the park's scenario does its core. */
  readonly core?: string
  readonly manifest?: ReturnType<typeof twinRunManifestFixture>
  readonly playbackStatus?: number
  readonly playbackCode?: string
  readonly venueStatus?: number
  /** The first window of each page of frames the gateway refuses the first time it is asked. */
  readonly refusedPages?: readonly number[]
}

function serveRun(gateway: FakeGateway, answers: Answers = {}): void {
  const cast: Shape = answers.shape ?? shape
  const refused = new Set(answers.refusedPages ?? [])
  // A run's cast names each node's type as its scenario does: the park's core gateway is typed so.
  const metaOfRun = (): ReturnType<typeof playbackMetaFixture> => {
    const meta = metaOf(cast)
    const core = answers.core
    return core === undefined ? meta : { ...meta, nodes: meta.nodes.map((node) => (node.node_id === core ? { ...node, terminal_type: "core_gateway" } : node)) }
  }
  gateway.answer("GET", "/api/v1/runs/run-1", () => ({ status: 200, body: { manifest: answers.manifest ?? twinRunManifestFixture() } }))
  gateway.answer("GET", VENUE_DOCUMENT, () =>
    answers.venueStatus === undefined
      ? { status: 200, body: { venue: venueFixture(), sha256: "e".repeat(64), owner_user_id: null, created_at: "2026-12-25T08:00:00Z" } }
      : { status: answers.venueStatus, body: { error_code: "RESOURCE_NOT_FOUND", message: "no venue", details: {} } },
  )
  const refuse = (): { readonly status: number; readonly body: unknown } => ({
    status: answers.playbackStatus ?? 200,
    body: answers.playbackStatus === undefined ? undefined : { error_code: answers.playbackCode ?? "X", message: "the run cannot be played", details: {} },
  })
  gateway.answer("GET", "/api/v1/twin/runs/run-1/playback/meta", () => {
    if (answers.playbackStatus !== undefined) {
      return refuse()
    }
    return { status: 200, body: metaOfRun() }
  })
  gateway.answer("GET", "/api/v1/twin/runs/run-1/playback/frames", (request) => {
    if (answers.playbackStatus !== undefined) {
      return refuse()
    }
    const url = new URL(request.path, "https://console.local")
    const fromIdx = Number(url.searchParams.get("from_idx"))
    if (refused.delete(fromIdx)) {
      return {
        status: 503,
        body: { error_code: "ENGINE_UNAVAILABLE", message: "the gateway cannot serve this page of the run now", details: {} },
      }
    }
    return { status: 200, body: pageText(fromIdx, Number(url.searchParams.get("limit")), cast) }
  })
  gateway.answer("GET", "/api/v1/twin/runs/run-1/playback/detail", (request) => {
    const url = new URL(request.path, "https://console.local")
    return {
      status: 200,
      body: playbackDetailFixture(Number(url.searchParams.get("window_idx")), url.searchParams.get("node_id") ?? ""),
    }
  })
}

function renderPlayback(gateway: FakeGateway, path = PLAYBACK): void {
  render(
    <MemoryRouter initialEntries={[path]}>
      <SessionProvider fetch={gateway.fetch}>
        <TwinPlaybackPage />
      </SessionProvider>
    </MemoryRouter>,
  )
}

const playbackRequests = (gateway: FakeGateway, part: string): string[] =>
  gateway.requests.map((request) => request.path).filter((path) => path.includes(`/playback/${part}`))

const clock = (): string => screen.getByRole("status", { name: "虚拟时钟" }).textContent ?? ""

/** The run's own time on the clock, in tenths of a second. */
function tenthsOf(reading: string): number {
  const match = /(\d+):(\d+)\.(\d)/.exec(reading)
  if (match === null) {
    throw new Error(`the clock does not read as a time: ${reading}`)
  }
  return Number(match[1]) * 600 + Number(match[2]) * 10 + Number(match[3])
}

/** Lets the page run on for `ms` of wall-clock time. */
async function passes(ms: number): Promise<void> {
  await act(async () => {
    vi.advanceTimersByTime(ms)
  })
}

/** A page of the panel docked at the right of the workspace; its pages are tabs. */
type Page = "概览" | "基站" | "终端" | "实验" | "数据"

function openPage(page: Page): void {
  fireEvent.click(screen.getByRole("tab", { name: new RegExp(`^${page}`) }))
}

/** The run is open once its length is known to the bar above the scene; what is read beside it is in the pages of the dock. */
async function opened(page: Page = "基站"): Promise<void> {
  await waitFor(() => expect(document.querySelector(".twin-workspace-status time")?.textContent ?? "").toMatch(/\d/), { timeout: 20000 })
  openPage(page)
}

beforeEach(() => {
  // A playback plays by itself once its run is there, unless the person asks the browser for
  // less motion. These cases are about what a person does with a playback standing still, and
  // play it by hand, so the simulated browser is told that the person asks for less motion.
  motionPreferred(true)
  // The playback is told the time by animation frames. They, and the clock they read, are the
  // test's: the playhead moves exactly as far as a test advances them, however long the test
  // itself takes on a busy machine. Every other timer stays the browser's own.
  vi.useFakeTimers({ toFake: ["performance", "requestAnimationFrame", "cancelAnimationFrame"] })
})

afterEach(() => {
  vi.useRealTimers()
  window.localStorage.clear()
  vi.restoreAllMocks()
  URL.createObjectURL = browserCreateObjectUrl
  URL.revokeObjectURL = browserRevokeObjectUrl
  HTMLAnchorElement.prototype.click = browserAnchorClick
})

const browserCreateObjectUrl = URL.createObjectURL
const browserRevokeObjectUrl = URL.revokeObjectURL
const browserAnchorClick = HTMLAnchorElement.prototype.click

describe("the playback of a run", () => {
  it("names the run, its scenario, its seed and its venue, and says how far its numbers may be trusted", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    renderPlayback(gateway)

    const identity = screen.getByRole("region", { name: "运行标识" })
    await within(identity).findByText("run-1")
    expect(identity.textContent).toContain("run-1")
    expect(identity.textContent).toContain("lab-studio")
    expect(within(identity).getByText("场景")).toBeDefined()
    expect(within(identity).getByText("scenario-p2p")).toBeDefined()
    expect(identity.textContent).toContain("42")
    const confidence = within(identity).getByRole("note", { name: "数据来源与置信级别" })
    expect(confidence.textContent).toContain("模型假定")
    expect(confidence.textContent).toContain("未经实测校准")
    expect(confidence.textContent).toContain("引擎计算")
    expect(identity.textContent).toContain("已完成")
  })

  it("reads the run a page at a time as it plays, and never whole", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway, { shape: { stationCount: 3, terminalCount: 20 } })
    renderPlayback(gateway)
    await opened()

    expect(playbackRequests(gateway, "frames")).toEqual(["/api/v1/twin/runs/run-1/playback/frames?from_idx=0&limit=50"])

    fireEvent.change(screen.getByRole("combobox", { name: "仿真速度" }), { target: { value: "15" } })
    fireEvent.keyDown(document.body, { key: " " })
    // Two seconds go by, a tenth at a time, so that each page can arrive before the playhead needs it.
    for (let tenth = 0; tenth < 20; tenth += 1) {
      await passes(100)
    }
    fireEvent.keyDown(document.body, { key: " " })

    // Thirty seconds of the run were played: the six pages the playhead went through, and the one
    // it was reading next — of the run's twelve, and no more.
    expect(tenthsOf(clock())).toBeGreaterThanOrEqual(290)
    expect(tenthsOf(clock())).toBeLessThanOrEqual(300)
    expect(playbackRequests(gateway, "frames")).toEqual([
      "/api/v1/twin/runs/run-1/playback/frames?from_idx=0&limit=50",
      "/api/v1/twin/runs/run-1/playback/frames?from_idx=50&limit=50",
      "/api/v1/twin/runs/run-1/playback/frames?from_idx=100&limit=50",
      "/api/v1/twin/runs/run-1/playback/frames?from_idx=150&limit=50",
      "/api/v1/twin/runs/run-1/playback/frames?from_idx=200&limit=50",
      "/api/v1/twin/runs/run-1/playback/frames?from_idx=250&limit=50",
      "/api/v1/twin/runs/run-1/playback/frames?from_idx=300&limit=50",
    ])
    // The detail of a node is not read until a person drills into one.
    expect(playbackRequests(gateway, "detail")).toEqual([])
  })

  it("plays and pauses with the space bar, steps with the arrow keys, and reads its clock", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    renderPlayback(gateway)
    await opened()
    expect(clock()).toContain("00:00.0")

    fireEvent.keyDown(document.body, { key: " " })
    expect(screen.getByRole("button", { name: "暂停" })).toBeDefined()
    await passes(1000)
    // A second of wall-clock time has gone by on the run's own clock: a little short of ten
    // tenths, since the frames that carry it come sixteen milliseconds apart.
    expect(tenthsOf(clock())).toBe(9)

    fireEvent.keyDown(document.body, { key: " " })
    expect(screen.getByRole("button", { name: "播放" })).toBeDefined()
    const pausedAt = tenthsOf(clock())

    fireEvent.keyDown(document.body, { key: "ArrowRight" })
    fireEvent.keyDown(document.body, { key: "ArrowRight" })
    fireEvent.keyDown(document.body, { key: "ArrowLeft" })
    // Two windows on and one back: a tenth of a second further into the run.
    expect(tenthsOf(clock())).toBe(pausedAt + 1)
  })

  it("stills the dots on the access lines while the playback is paused, and runs them while it plays", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    renderPlayback(gateway)
    await opened()
    const dots = (): number => document.querySelectorAll("[data-traffic-dot]").length
    await waitFor(() => expect(document.querySelectorAll("[data-access-line]").length).toBeGreaterThan(0))
    // The window says the terminals carried traffic: the lines are drawn for it, but nothing runs while the playback stands still.
    expect(document.querySelector('[data-access-line][stroke-opacity="0.55"]')).not.toBeNull()
    expect(dots()).toBe(0)

    fireEvent.keyDown(document.body, { key: " " })
    await waitFor(() => expect(dots()).toBeGreaterThan(0))

    fireEvent.keyDown(document.body, { key: " " })
    await waitFor(() => expect(dots()).toBe(0))
  })

  it("keeps its keys from the playback while the person is typing in the search", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    renderPlayback(gateway)
    await opened("终端")

    const search = screen.getByRole("searchbox", { name: "搜索终端" })
    fireEvent.change(search, { target: { value: "ue-11" } })
    fireEvent.keyDown(search, { key: " " })
    fireEvent.keyDown(search, { key: "ArrowRight" })

    expect(screen.getByRole("button", { name: "播放" })).toBeDefined()
    expect(clock()).toContain("00:00.0")
    // The space bar and the arrow reached the field: the search still holds what was typed.
    expect((search as HTMLInputElement).value).toBe("ue-11")
  })

  it("follows a chosen terminal when asked, and comes back to the whole place on Escape", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    renderPlayback(gateway)
    await opened("终端")

    fireEvent.change(screen.getByRole("searchbox", { name: "搜索终端" }), { target: { value: "ue-060" } })
    fireEvent.click(screen.getByRole("button", { name: "选择 ue-060" }))
    const mainView = (): string =>
      document.querySelector('[data-viewport-role="main"] [data-layer="viewport"]')?.getAttribute("transform") ?? ""
    // Once the venue of the run has been read, the whole view shows the whole place: its centre.
    await waitFor(() => expect(mainView()).toContain("translate(-20 -12)"))
    const whole = mainView()

    fireEvent.keyDown(document.body, { key: "3" })
    await waitFor(() => expect(mainView()).not.toBe(whole))
    const followed = mainView()
    // Four times nearer than the whole place (the plan here is given 640 by 360 pixels).
    expect(followed).toContain("scale(54 -54)")

    fireEvent.keyDown(document.body, { key: "Escape" })
    await waitFor(() => expect(mainView()).toBe(whole))
    expect(screen.queryByRole("region", { name: "终端详情" })).toBeNull()
  })

  it("gives the Escape key to a drawer that is open alone: the drawer closes, and the node chosen and the view stay", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    renderPlayback(gateway)
    await opened("终端")

    fireEvent.change(screen.getByRole("searchbox", { name: "搜索终端" }), { target: { value: "ue-060" } })
    fireEvent.click(screen.getByRole("button", { name: "选择 ue-060" }))
    expect(screen.getByRole("region", { name: "终端详情" })).toBeDefined()
    openPage("数据")
    fireEvent.click(screen.getByRole("button", { name: "随时间的曲线" }))
    const drawer = screen.getByRole("dialog", { name: "随时间的曲线" })

    // One press: the drawer's alone. The terminal chosen is still chosen, and the view is not sent back to the whole place.
    fireEvent.keyDown(drawer, { key: "Escape" })
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "随时间的曲线" })).toBeNull())
    openPage("终端")
    expect(screen.getByRole("region", { name: "终端详情" })).toBeDefined()

    // With no drawer open, the key is the playback's again: it lets the chosen node go.
    fireEvent.keyDown(document.body, { key: "Escape" })
    await waitFor(() => expect(screen.queryByRole("region", { name: "终端详情" })).toBeNull())
  })

  it("goes back to the first window, starts over at its end until the person says otherwise, and scrubs to any moment", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    renderPlayback(gateway)
    await opened()

    fireEvent.change(screen.getByRole("slider", { name: "时间轴" }), { target: { value: "23.4" } })
    expect(clock()).toContain("00:23.4")

    fireEvent.click(screen.getByRole("button", { name: /遮挡 00:15\.0/ }))
    expect(clock()).toContain("00:15.0")

    fireEvent.click(screen.getByRole("button", { name: "回到开头" }))
    expect(clock()).toContain("00:00.0")

    // A playback starts over by itself at its end unless the person says otherwise: the box
    // starts ticked, and a press takes that back.
    const loop = screen.getByRole("checkbox", { name: "循环播放" }) as HTMLInputElement
    expect(loop.checked).toBe(true)
    fireEvent.click(loop)
    expect(loop.checked).toBe(false)
  })

  it("steps one slot of a millisecond through a node's detail once it is opened", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    renderPlayback(gateway)
    await opened("终端")

    fireEvent.change(screen.getByRole("searchbox", { name: "搜索终端" }), { target: { value: "ue-004" } })
    fireEvent.click(screen.getByRole("button", { name: "选择 ue-004" }))
    fireEvent.click(screen.getByRole("button", { name: "查看逐时隙明细" }))

    const nextSlot = (): HTMLButtonElement => screen.getByRole("button", { name: "下一时隙（1 ms）" }) as HTMLButtonElement
    await waitFor(() => expect(nextSlot().disabled).toBe(false), { timeout: 10000 })
    expect(playbackRequests(gateway, "detail")).toEqual(["/api/v1/twin/runs/run-1/playback/detail?window_idx=0&node_id=ue-004"])

    fireEvent.click(nextSlot())
    fireEvent.click(nextSlot())
    expect(screen.getByRole("status", { name: "时隙" }).textContent).toContain("00:00.002")
    expect(screen.getByRole("table", { name: "逐包记录" })).toBeDefined()
  })

  it("lists eleven hundred terminals in a window of rows, and finds any one of them", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway, { shape: LARGE_RUN })
    renderPlayback(gateway)
    await opened("终端")

    const list = screen.getByRole("list", { name: "终端" })
    expect(within(list).getAllByRole("listitem").length).toBeLessThan(60)
    expect(screen.getByText(/共 1,100 个终端/)).toBeDefined()

    fireEvent.change(screen.getByRole("searchbox", { name: "搜索终端" }), { target: { value: "ue-1100" } })
    expect(within(list).getAllByRole("listitem").map((row) => row.textContent)).toEqual([expect.stringContaining("ue-1100")])
  })

  it("shows each station's load as a meter, and the station chosen in detail", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    renderPlayback(gateway)
    await opened()
    const table = await screen.findByRole("table", { name: "基站列表" }, { timeout: 20000 })

    expect(within(table).getAllByRole("meter", { name: /的 PRB 负载/ })).toHaveLength(3)

    fireEvent.click(screen.getByRole("button", { name: "选择 gnb-02" }))
    const detail = screen.getByRole("region", { name: "基站详情" })
    expect(detail.textContent).toContain("gnb-02")
    expect(within(detail).getByRole("meter", { name: "PRB 负载" })).toBeDefined()
  })

  it("draws the curves of a chosen terminal with the run's events marked and the playhead in step", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    renderPlayback(gateway)
    await opened("终端")

    fireEvent.change(screen.getByRole("searchbox", { name: "搜索终端" }), { target: { value: "ue-002" } })
    fireEvent.click(screen.getByRole("button", { name: "选择 ue-002" }))
    // Put at 23.3 s, the run is read from 20 s to 25 s, so the charts span 0 s to 25 s.
    fireEvent.change(screen.getByRole("slider", { name: "时间轴" }), { target: { value: "23.3" } })

    // The curves are a drawer over the scene, opened from the data page of the dock.
    openPage("数据")
    fireEvent.click(screen.getByRole("button", { name: "随时间的曲线" }))
    await waitFor(() => expect(document.querySelector("[data-playhead]")).not.toBeNull())
    const curves = screen.getByRole("region", { name: "随时间的曲线" })
    const charts = within(curves).getAllByRole("img")
    expect(charts.map((chart) => chart.getAttribute("aria-label"))).toEqual(["全网平均 SINR", "RSRP", "SINR", "有效吞吐", "队列深度"])
    await waitFor(() => {
      for (const chart of charts) {
        expect(chart.querySelector("[data-playhead]")).not.toBeNull()
        expect(chart.querySelector("[data-series]")).not.toBeNull()
      }
    })
    // Every event inside the charts' time is marked where it happens; the fifth, at 30 s, is beyond it.
    await waitFor(() =>
      expect(within(charts[0] as HTMLElement).getAllByRole("button").map((mark) => mark.getAttribute("data-event-kind"))).toEqual([
        "handover",
        "occlusion",
        "interference",
        "fault",
      ]),
    )
    expect(within(curves).getByRole("group", { name: "置信级别" })).toBeDefined()
  })

  it("shows no comment of its own as text on the page", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    renderPlayback(gateway)
    await opened()

    // A remark written in the page's markup without the braces around it would be shown to a
    // person as an English sentence on every playback page.
    const text = document.body.textContent ?? ""
    expect(text).not.toContain("// A page of the run")
    expect(text).not.toContain("// ")
  })

  it("lists the run's handovers and takes the playhead to one when it is chosen", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    renderPlayback(gateway)
    await opened("数据")

    fireEvent.click(screen.getByRole("button", { name: /跳到 00:10\.0/ }))

    expect(clock()).toContain("00:10.0")
    openPage("终端")
    expect(screen.getByRole("region", { name: "终端详情" }).textContent).toContain("ue-001")
  })
})

describe("the core gateway of a run", () => {
  it("is drawn and named apart from the stations: by the type its cast gives it, since the playback knows no links", async () => {
    const gateway = new FakeGateway()
    // A run shaped like the park: five stations and the core they hand on to, which its scenario types as the core gateway.
    const core = stationId(6)
    serveRun(gateway, { shape: { stationCount: 6, terminalCount: 20 }, core })
    renderPlayback(gateway)

    // On the plan, the stations are named by their own names and the core as what it is.
    const plan = await screen.findByRole("application", { name: "场所平面图" })
    await waitFor(() => expect(plan.querySelector(`[data-node-label="${core}"]`)?.textContent).toBe("核心网关"))
    expect(plan.querySelector(`[data-node-label="${stationId(1)}"]`)?.textContent).toBe(stationId(1))

    // The core is a cabinet and not a mast with antenna panels, and it takes none of the stations' colours.
    const glyphOf = (nodeId: string): HTMLElement => {
      const glyph = plan.querySelector<HTMLElement>(`[data-layer="nodes"] [data-node-id="${nodeId}"]`)
      if (glyph === null) {
        throw new Error(`no node ${nodeId} is drawn`)
      }
      return glyph
    }
    expect(glyphOf(core).getAttribute("data-kind")).toBe("core")
    expect(glyphOf(core).querySelector("path")).toBeNull()
    expect(glyphOf(core).querySelector("rect")).not.toBeNull()
    expect(glyphOf(stationId(1)).querySelector("path")).not.toBeNull()
    const stationsColour = [1, 2, 3, 4, 5].map((index) => glyphOf(stationId(index)).firstElementChild?.getAttribute("fill") ?? "")
    expect(new Set(stationsColour).size).toBe(5)
    expect(stationsColour).not.toContain(glyphOf(core).firstElementChild?.getAttribute("fill"))
  })
})

describe("taking a page's numbers away", () => {
  let handed: { readonly filename: string; readonly text: string }[] = []

  beforeEach(() => {
    handed = []
    URL.createObjectURL = (object: Blob | MediaSource) => {
      const reader = new FileReader()
      reader.onload = () => {
        const last = handed[handed.length - 1]
        if (last !== undefined) {
          handed[handed.length - 1] = { ...last, text: String(reader.result ?? "") }
        }
      }
      reader.readAsText(object as Blob)
      return "blob:console.local/export"
    }
    URL.revokeObjectURL = () => undefined
    HTMLAnchorElement.prototype.click = function click(this: HTMLAnchorElement) {
      handed.push({ filename: this.download, text: "" })
    }
  })

  it("exports a window as CSV, with the run's confidence level and digests in every row", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway, { shape: LARGE_RUN })
    renderPlayback(gateway)
    await opened("概览")

    fireEvent.click(screen.getByRole("button", { name: "导出本窗口 CSV" }))
    await waitFor(() => expect(handed[0]?.text).not.toBe(""), { timeout: 10000 })

    const file = handed[0]
    expect(file?.filename).toContain("run-1")
    const lines = file?.text.trimEnd().split("\n") ?? []
    expect(lines[0]).toContain("confidence_level")
    expect(lines[0]).toContain("scenario_canonical_digest")
    expect(lines[1]).toContain(`run-1,model_assumption,false,${DIGESTS.scenario},${DIGESTS.buildPlan}`)
    // One row for each terminal of the window.
    expect(lines).toHaveLength(1101)
  })

  it("exports a window as a JSON document carrying the same provenance", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    renderPlayback(gateway)
    await opened("概览")

    fireEvent.click(screen.getByRole("button", { name: "导出本窗口 JSON" }))
    await waitFor(() => expect(handed[0]?.text).not.toBe(""), { timeout: 10000 })

    const parsed = JSON.parse(handed[0]?.text ?? "{}") as { provenance: Record<string, unknown>; rows: unknown[] }
    expect(parsed.provenance).toMatchObject({ run_id: "run-1", confidence_level: "model_assumption" })
    expect(parsed.provenance["run_manifest"]).toMatchObject({ scenario_canonical_digest: DIGESTS.scenario })
    expect(parsed.rows).toHaveLength(60)
  })
})

describe("a run the gateway will not give", () => {
  it.each([
    [401, "UNAUTHENTICATED", "登录状态已失效"],
    [403, "FORBIDDEN", "管理员权限"],
    [404, "RESOURCE_NOT_FOUND", "没有这次运行"],
    [503, "ENGINE_UNAVAILABLE", "网关拒绝了这次请求"],
  ])("says what a %s means, and offers to try again, with the rest of the page still there", async (status, code, words) => {
    const gateway = new FakeGateway()
    serveRun(gateway, { playbackStatus: status, playbackCode: code })
    renderPlayback(gateway)

    const notice = await screen.findByText(new RegExp(words), {}, { timeout: 10000 })
    expect(notice).toBeDefined()
    expect(screen.getByRole("heading", { level: 1, name: "数字孪生工作区" })).toBeDefined()
    expect(screen.getByRole("button", { name: "重试" })).toBeDefined()
    // The page says the same of it whoever reads it, and does not throw.
    expect(screen.queryByRole("table", { name: "基站列表" })).toBeNull()
  })

  it("says how to open a run when the address names none", async () => {
    const gateway = new FakeGateway()
    renderPlayback(gateway, "/twin/playback")

    expect(await screen.findByText(/地址中没有给出要回放的运行/)).toBeDefined()
    expect(gateway.requests.map((request) => request.path).filter((path) => path.includes("/playback/"))).toEqual([])
  })

  it("says when a page of the run cannot be read, keeps what it has, and reads it when a person tries once more", async () => {
    const gateway = new FakeGateway()
    // The first page is served; the one after it is refused the first time it is asked for.
    serveRun(gateway, { refusedPages: [50] })
    renderPlayback(gateway)
    await opened("概览")

    fireEvent.change(screen.getByRole("slider", { name: "时间轴" }), { target: { value: "7.3" } })

    const headline = await screen.findByText(/无法读取这一段的窗口/, {}, { timeout: 10000 })
    // The notice says what was refused in the console's words, and what the gateway said beneath them.
    expect(headline.closest("section")?.textContent).toContain("the gateway cannot serve this page of the run now")
    // The playhead is not left waiting: the rest of the page is there, and it rests where the last frame it has ends.
    expect(document.querySelector('[aria-label="加载状态"]')).toBeNull()
    expect(clock()).toContain("00:05.0")
    expect(gateway.requests.filter((request) => request.path.includes("from_idx=50"))).toHaveLength(1)

    fireEvent.click(screen.getByRole("button", { name: "重试" }))

    await waitFor(() => expect(screen.queryByText(/无法读取这一段的窗口/)).toBeNull(), { timeout: 10000 })
    await waitFor(() => expect(clock()).toContain("00:07.3"), { timeout: 10000 })
    expect(gateway.requests.filter((request) => request.path.includes("from_idx=50"))).toHaveLength(2)
  })

  it("shows the blocks of the slot stepped to in a window other than the first, which the engine numbers across the run", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    renderPlayback(gateway)
    await opened("终端")

    fireEvent.change(screen.getByRole("slider", { name: "时间轴" }), { target: { value: "12" } })
    fireEvent.change(screen.getByRole("searchbox", { name: "搜索终端" }), { target: { value: "ue-004" } })
    fireEvent.click(screen.getByRole("button", { name: "选择 ue-004" }))
    fireEvent.click(screen.getByRole("button", { name: "查看逐时隙明细" }))
    const nextSlot = (): HTMLButtonElement => screen.getByRole("button", { name: "下一时隙（1 ms）" }) as HTMLButtonElement
    await waitFor(() => expect(nextSlot().disabled).toBe(false), { timeout: 10000 })
    expect(playbackRequests(gateway, "detail")).toEqual(["/api/v1/twin/runs/run-1/playback/detail?window_idx=120&node_id=ue-004"])

    fireEvent.click(nextSlot())
    fireEvent.click(nextSlot())

    // Slot 12002 of the run is the third slot of window 120, and holds the second grant: four blocks from the third.
    expect(screen.getByRole("status", { name: "时隙" }).textContent).toContain("00:12.002")
    const allocation = screen.getByRole("img", { name: "时隙资源分配" })
    expect(allocation.querySelector('[data-prb-span="3-4"]')).not.toBeNull()
  })

  it("reads the venue of the run where the gateway keeps it, by its version", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    renderPlayback(gateway)
    await waitFor(() => expect(document.querySelector('[data-obstacle-id="bldg-a"]')).not.toBeNull())

    const asked = gateway.requests.map((request) => request.path).filter((path) => path.startsWith("/api/v1/twin/venues/"))
    expect(asked).toEqual([VENUE_DOCUMENT])
  })

  it("keeps playing when the venue of the run cannot be read: the nodes are drawn where they stand", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway, { venueStatus: 404 })
    renderPlayback(gateway)
    await opened()

    // Every node of the run is drawn where it stands, though the place they stand in is not known.
    expect(document.querySelectorAll('[data-layer="nodes"] [data-node-id]').length).toBe(63)
  })
})
