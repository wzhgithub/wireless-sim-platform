import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { SessionProvider } from "../../session/SessionContext"
import { FakeGateway } from "../../testing/fakeGateway"
import { listFixture, viewFixture } from "./fixtures"
import { CONSTELLATION_VIEW_PATH, ConstellationPage } from "./ConstellationPage"
import { PARK_SCENE_PATH } from "./ConstellationPage"
import { fakeWebGLContext, resetStandIn, standInOutcomes } from "./webglStandIn"

const WIDTH = 1000
const HEIGHT = 700
const VIEW_PATH = "/api/v1/constellations/fixture%401.0.0/view"

const browserGetContext = HTMLCanvasElement.prototype.getContext

let gateway: FakeGateway

/** Renders the page as the console mounts it: inside a router and a session, at its route. */
function renderPage(path = CONSTELLATION_VIEW_PATH): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <SessionProvider fetch={gateway.fetch}>
        <ConstellationPage />
      </SessionProvider>
    </MemoryRouter>,
  )
}

/** Serves the list and the view of the fixture. */
function serveConstellations(): void {
  gateway.answer("GET", "/api/v1/constellations", () => ({ status: 200, body: listFixture() }))
  gateway.answer("GET", VIEW_PATH, () => ({ status: 200, body: viewFixture() }))
}

const timeReadout = (): string => screen.getByRole("status", { name: "仿真时间" }).textContent ?? ""

/** How many frames the canvas has drawn, as the standing-in graphics context counts its clears. */
const framesDrawn = (): number => standInOutcomes().framesCleared

/** How many vertices of the reach of the beams the renderer has asked the card to draw so far. */
const reachDrawn = (): number =>
  standInOutcomes()
    .linesDrawn.filter((draw) => draw.kind === "LINES")
    .reduce((sum, draw) => sum + draw.vertices, 0)

/** Waits until the canvas has stopped drawing — no frame for a quarter of a second. */
async function settled(): Promise<void> {
  let last = -1
  await waitFor(
    () => {
      const now = framesDrawn()
      if (now !== last) {
        last = now
        throw new Error("still drawing")
      }
    },
    { timeout: 3000, interval: 250 },
  )
}

beforeEach(() => {
  resetStandIn()
  gateway = new FakeGateway()
  Element.prototype.getBoundingClientRect = function getBoundingClientRect(this: Element) {
    return { left: 0, top: 0, right: WIDTH, bottom: HEIGHT, width: WIDTH, height: HEIGHT, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
  }
  Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => WIDTH })
  Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, get: () => HEIGHT })
  HTMLCanvasElement.prototype.getContext = function getContext(this: HTMLCanvasElement, kind: string) {
    return kind === "webgl2" || kind === "webgl" ? fakeWebGLContext({ width: WIDTH, height: HEIGHT }) : null
  } as unknown as HTMLCanvasElement["getContext"]
})

afterEach(() => {
  HTMLCanvasElement.prototype.getContext = browserGetContext
})

describe("the Constellation View page", () => {
  it("names the page, lists the constellations the platform ships, and draws the one it opens on", async () => {
    serveConstellations()

    renderPage()

    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("星座视图")
    const chooser = await screen.findByRole("combobox", { name: "星座" })
    expect(within(chooser).getByRole("option", { name: /测试星座/ })).toBeDefined()
    // The view's data was asked for by a span and a step chosen for that constellation.
    await waitFor(() =>
      expect(gateway.requests.map((request) => request.path)).toContain(
        `${VIEW_PATH}?from_s=0&to_s=1200&step_s=1`,
      ),
    )
    expect(await screen.findByRole("region", { name: "星座视图场景" })).toBeDefined()
  })

  it("names the shells of the constellation in its legend, with their altitudes, in the tokens' colours", async () => {
    serveConstellations()

    renderPage()

    const legend = await screen.findByRole("list", { name: "图例" })
    expect(within(legend).getByText("卫星")).toBeDefined()
    expect(within(legend).getByText("信关站")).toBeDefined()
    expect(within(legend).getByText(/园区/)).toBeDefined()
    expect(within(legend).getByText("波束的覆盖范围")).toBeDefined()
    expect(within(legend).getByText(/赤道 2,000 公里，4 颗卫星/)).toBeDefined()
  })

  it("plays the simulation time forward, pauses it, and scrubs it", async () => {
    serveConstellations()
    renderPage()
    await screen.findByRole("button", { name: "播放" })
    expect(timeReadout()).toBe("0:00")

    fireEvent.click(screen.getByRole("button", { name: "播放" }))

    await waitFor(() => expect(timeReadout()).not.toBe("0:00"))
    expect(screen.getByRole("button", { name: "暂停" })).toBeDefined()

    fireEvent.click(screen.getByRole("button", { name: "暂停" }))
    const paused = timeReadout()
    // A moment passes, and the time has not moved.
    await act(() => new Promise((resolve) => setTimeout(resolve, 120)))
    expect(timeReadout()).toBe(paused)

    fireEvent.change(screen.getByRole("slider", { name: "仿真时间" }), { target: { value: "20" } })
    expect(timeReadout()).toBe("0:20")
  })

  it("offers the views the console names: the whole constellation, one shell and the region of the park", async () => {
    serveConstellations()
    renderPage()
    await screen.findByRole("region", { name: "星座视图场景" })

    const views = screen.getByRole("group", { name: "视角" })
    expect(within(views).getByRole("button", { name: "整个星座" })).toBeDefined()
    expect(within(views).getByRole("button", { name: "园区区域" })).toBeDefined()
    const shells = within(views).getByRole("combobox", { name: "轨道壳层" })
    expect(within(shells).getByRole("option", { name: "全部壳层" })).toBeDefined()
    expect(within(shells).getByRole("option", { name: /赤道 2,000 公里/ })).toBeDefined()

    fireEvent.change(shells, { target: { value: "equatorial-2000" } })
    expect(within(views).getByRole("status", { name: "当前视角" }).textContent).toContain("赤道 2,000 公里")
  })

  it("offers the way to the park's scene once the view is near the park, and not before", async () => {
    serveConstellations()
    renderPage()
    await screen.findByRole("region", { name: "星座视图场景" })
    expect(screen.queryByRole("link", { name: /进入园区场景/ })).toBeNull()

    fireEvent.click(screen.getByRole("button", { name: "园区区域" }))

    const way = await screen.findByRole("link", { name: /进入园区场景/ }, { timeout: 5000 })
    expect(way.getAttribute("href")).toBe(PARK_SCENE_PATH)

    fireEvent.click(screen.getByRole("button", { name: "整个星座" }))
    await waitFor(() => expect(screen.queryByRole("link", { name: /进入园区场景/ })).toBeNull(), {
      timeout: 5000,
    })
  })

  it("switches the reach of the beams off and on again from its legend, and the scene follows", async () => {
    serveConstellations()

    renderPage()
    await screen.findByRole("region", { name: "星座视图场景" })
    // A satellite is above the park's horizon at the first instant, so its reach is drawn.
    await waitFor(() => expect(reachDrawn()).toBeGreaterThan(0))
    await settled()
    const shown = { frames: framesDrawn(), reach: reachDrawn() }

    const toggle = screen.getByRole("checkbox", { name: "波束的覆盖范围" }) as HTMLInputElement
    expect(toggle.checked).toBe(true)

    fireEvent.click(toggle)
    expect(toggle.checked).toBe(false)
    // The scene drew again once the switch was off, and none of its frames drew the reach.
    await settled()
    expect(framesDrawn()).toBeGreaterThan(shown.frames)
    expect(reachDrawn()).toBe(shown.reach)

    fireEvent.click(toggle)
    expect(toggle.checked).toBe(true)
    // Switched on again, the reach is drawn again.
    await waitFor(() => expect(reachDrawn()).toBeGreaterThan(shown.reach))
  })

  it("says what is assumed: where the park stands, and how wide a beam is drawn", async () => {
    serveConstellations()

    renderPage()

    const notes = await screen.findByRole("region", { name: "数据来源与假设" })
    expect(within(notes).getByText(/由引擎的轨道模型计算/)).toBeDefined()
    // Where the park stands and how wide a beam is drawn are read from the view, and are written
    // once it has arrived: the notes are there before it is.
    expect(await within(notes).findByText(/园区的位置是假设的：北纬 30°、东经 120°/, {}, { timeout: 5000 })).toBeDefined()
    expect(within(notes).getByText(/波束的宽度暂按轨道高度估算/)).toBeDefined()
    // And what it draws of the beams: every satellite's outline from afar, and near the park only
    // the nearest satellites' beams, which is what the scene does.
    expect(within(notes).getByText(/视角靠近园区时，只画出离园区最近的几颗卫星的每个波束/)).toBeDefined()
  })

  it("says where the park stands and how many beams a satellite has from the view it was given", async () => {
    // The note follows the data: the task of the channel changes the beams, and the park the
    // platform assumes may move. A fixed sentence would contradict the drawing.
    const view = viewFixture()
    gateway.answer("GET", "/api/v1/constellations", () => ({ status: 200, body: listFixture() }))
    gateway.answer("GET", VIEW_PATH, () => ({
      status: 200,
      body: {
        ...view,
        park: { ...view.park, latitude_deg: -33.87, longitude_deg: 151.21 },
        beams: view.beams.map((pattern) => ({ ...pattern, beam_count: 37 })),
      },
    }))

    renderPage()

    const notes = await screen.findByRole("region", { name: "数据来源与假设" })
    expect(
      await within(notes).findByText(/园区的位置是假设的：南纬 33.87°、东经 151.21°/, {}, { timeout: 5000 }),
    ).toBeDefined()
    // The width is still an assumption, as the patterns say, and the count is theirs.
    expect(within(notes).getByText(/波束的宽度暂按轨道高度估算，每颗卫星 37 个波束/)).toBeDefined()
  })

  it("does not say the width of a beam is assumed once the patterns say it is not", async () => {
    const view = viewFixture()
    gateway.answer("GET", "/api/v1/constellations", () => ({ status: 200, body: listFixture() }))
    gateway.answer("GET", VIEW_PATH, () => ({
      status: 200,
      body: { ...view, beams: view.beams.map((pattern) => ({ ...pattern, basis: "antenna_model_v1" })) },
    }))

    renderPage()

    const notes = await screen.findByRole("region", { name: "数据来源与假设" })
    expect(await within(notes).findByText(/每颗卫星 19 个波束/, {}, { timeout: 5000 })).toBeDefined()
    expect(within(notes).queryByText(/暂按轨道高度估算/)).toBeNull()
    expect(within(notes).queryByText(/待链路模型定义后替换/)).toBeNull()
  })

  it("says what the gateway answered when it refuses the view, and draws nothing", async () => {
    gateway.answer("GET", "/api/v1/constellations", () => ({ status: 200, body: listFixture() }))
    gateway.answer("GET", VIEW_PATH, () => ({
      status: 404,
      body: { error_code: "RESOURCE_NOT_FOUND", message: "the platform ships no constellation named that", details: {} },
    }))

    renderPage()

    expect(await screen.findByRole("alert")).toBeDefined()
    expect(screen.getByRole("alert").textContent).toContain("the platform ships no constellation named that")
    expect(screen.queryByRole("region", { name: "星座视图场景" })).toBeNull()
  })
})
