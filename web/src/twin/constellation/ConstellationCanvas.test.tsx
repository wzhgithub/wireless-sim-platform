import { act, render, screen, waitFor } from "@testing-library/react"
import { createRef } from "react"
import type { ReactElement } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { coloursFromTokens } from "./colours"
import type { ConstellationColours } from "./colours"
import { ASSUMED_PLACE_SUFFIX, ConstellationCanvas } from "./ConstellationCanvas"
import type { ConstellationCanvasHandle, ViewOrder } from "./ConstellationCanvas"
import { PARK_MARK_PX, SATELLITE_MARK_PX, STATION_MARK_PX } from "./ConstellationScene"
import { viewFixture } from "./fixtures"
import { fakeWebGLContext, resetStandIn, standInOutcomes } from "./webglStandIn"

const WIDTH = 800
const HEIGHT = 600
const data = viewFixture()
const colours = coloursFromTokens(() => null)

const browserGetContext = HTMLCanvasElement.prototype.getContext
const browserDevicePixelRatio = window.devicePixelRatio

/**
 * How many frames the renderer has drawn. Three.js gives each renderer its own functions, which
 * cannot be watched on a prototype; a frame begins with the renderer clearing the graphics
 * context, and the standing-in context counts its clears.
 */
const framesDrawn = (): number => standInOutcomes().framesCleared

/** Waits until the canvas has drawn at least ``count`` frames. */
async function drawnAtLeast(count: number): Promise<void> {
  await waitFor(() => expect(framesDrawn()).toBeGreaterThanOrEqual(count))
}

/** Waits until the canvas has stopped drawing — no frame for a quarter of a second — and says
 * how many it drew. */
async function settled(): Promise<number> {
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
  return last
}

interface HarnessProps {
  readonly playing?: boolean
  readonly speed?: number
  readonly view?: ViewOrder
  readonly beamsShown?: boolean
  readonly colours?: ConstellationColours
  readonly onNearPark?: (near: boolean) => void
  readonly onUnavailable?: () => void
  readonly canvasRef?: ReturnType<typeof createRef<ConstellationCanvasHandle | null>>
}

/** The canvas as a page mounts it, with the answers a page gives. */
function Harness({
  playing = false,
  speed = 1,
  view = { view: "whole", serial: 0 },
  beamsShown = true,
  colours: palette = colours,
  onNearPark = () => undefined,
  onUnavailable = () => undefined,
  canvasRef,
}: HarnessProps): ReactElement {
  return (
    <ConstellationCanvas
      ref={canvasRef}
      data={data}
      colours={palette}
      playing={playing}
      beamsShown={beamsShown}
      speed={speed}
      view={view}
      onTime={() => undefined}
      onNearPark={onNearPark}
      onUnavailable={onUnavailable}
    />
  )
}

/** How many vertices of the reach of the beams the renderer has asked the card to draw so far. */
const reachDrawn = (): number =>
  standInOutcomes()
    .linesDrawn.filter((draw) => draw.kind === "LINES")
    .reduce((sum, draw) => sum + draw.vertices, 0)

beforeEach(() => {
  resetStandIn()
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
  Object.defineProperty(window, "devicePixelRatio", { configurable: true, value: browserDevicePixelRatio })
  vi.restoreAllMocks()
})

describe("the canvas of the Constellation View", () => {
  it("draws only when something changes, and nothing while the view is at rest", async () => {
    render(<Harness />)

    await drawnAtLeast(1)
    const atRest = await settled()
    expect(atRest).toBeGreaterThan(0)
    // Nothing is asked for: a quarter of a second passes, and no frame is drawn.
    expect(await settled()).toBe(atRest)
  })

  it("draws again when time is moved, and only then", async () => {
    const canvas = createRef<ConstellationCanvasHandle | null>()
    render(<Harness canvasRef={canvas} />)
    await settled()
    const before = framesDrawn()

    act(() => canvas.current?.seek(20))

    await drawnAtLeast(before + 1)
    const after = await settled()
    // One change, one frame.
    expect(after).toBe(before + 1)
  })

  it("draws a frame after another while time is played, and stops when it is paused", async () => {
    const page = render(<Harness playing />)
    await drawnAtLeast(3)

    page.rerender(<Harness playing={false} />)
    const paused = await settled()
    expect(paused).toBeGreaterThanOrEqual(3)
    expect(await settled()).toBe(paused)
  })

  it("tells the page when the view is near enough to the park to offer the way to its scene, and when it is not", async () => {
    const near: boolean[] = []
    const page = render(<Harness view={{ view: "whole", serial: 0 }} onNearPark={(value) => near.push(value)} />)
    await waitFor(() => expect(near).toEqual([false]))

    page.rerender(<Harness view={{ view: "park", serial: 1 }} onNearPark={(value) => near.push(value)} />)

    // A flight to a view takes a second or so, frame by frame.
    await waitFor(() => expect(near).toContain(true), { timeout: 5000 })

    page.rerender(<Harness view={{ view: "whole", serial: 2 }} onNearPark={(value) => near.push(value)} />)

    await waitFor(() => expect(near.filter((value) => value === false).length).toBeGreaterThanOrEqual(2), {
      timeout: 5000,
    })
  })

  it("carries the simulation time forward while it is played, within the span it was given", async () => {
    const times: number[] = []
    render(
      <ConstellationCanvas
        data={data}
        colours={colours}
        playing
        speed={30}
        view={{ view: "whole", serial: 0 }}
        onTime={(seconds) => times.push(seconds)}
        onNearPark={() => undefined}
        onUnavailable={() => undefined}
      />,
    )
    await drawnAtLeast(4)

    expect(times.length).toBeGreaterThan(2)
    expect(times.every((seconds) => seconds >= 0 && seconds <= 30)).toBe(true)
    // Played at thirty times the clock's rate, the time moves by whole seconds between frames.
    expect(times.at(-1)!).toBeGreaterThan(times[0]!)
  })

  it("labels the park where it is drawn, and says that its place is an assumption", async () => {
    render(<Harness />)

    const label = await screen.findByText(`园区${ASSUMED_PLACE_SUFFIX}`)
    expect(label).toBeDefined()
    expect(screen.getByText("测试信关站")).toBeDefined()
  })

  it("says so when the browser gives it no graphics context, and draws nothing", async () => {
    HTMLCanvasElement.prototype.getContext = vi.fn().mockReturnValue(null) as unknown as HTMLCanvasElement["getContext"]
    const unavailable = vi.fn()
    resetStandIn()

    render(<Harness onUnavailable={unavailable} />)

    await waitFor(() => expect(unavailable).toHaveBeenCalledTimes(1))
    expect(framesDrawn()).toBe(0)
  })

  it("gives its graphics context up when it goes away", async () => {
    resetStandIn()
    const page = render(<Harness />)
    await settled()

    page.unmount()

    expect(standInOutcomes().contextsReleased).toBe(1)
  })

  it("draws the reach of the beams when it is shown, and not when the page has it switched off", async () => {
    resetStandIn()
    const shown = render(<Harness />)
    await settled()
    // A satellite is above the park's horizon at the first instant, so its reach is drawn.
    expect(reachDrawn()).toBeGreaterThan(0)

    shown.unmount()
    resetStandIn()
    render(<Harness beamsShown={false} />)
    await settled()
    expect(reachDrawn()).toBe(0)
  })

  it("stands where the page has it when the scene is drawn anew in other colours", async () => {
    // The console changes its colour scheme while the page is open. The canvas then draws its
    // scene anew, in the new colours; the page still names the view that was chosen, so the new
    // scene stands at that view, with the reach of the beams as the legend's switch has it.
    const near: boolean[] = []
    const page = render(
      <Harness
        view={{ view: "park", serial: 1 }}
        beamsShown={false}
        onNearPark={(value) => near.push(value)}
      />,
    )
    await waitFor(() => expect(near).toContain(true), { timeout: 5000 })
    await settled()
    expect(reachDrawn()).toBe(0)
    const told = near.length

    page.rerender(
      <Harness
        view={{ view: "park", serial: 1 }}
        beamsShown={false}
        colours={coloursFromTokens(() => null)}
        onNearPark={(value) => near.push(value)}
      />,
    )

    await settled()
    // The new scene told the page where it stands, and never said the view had left the park.
    expect(near.length).toBeGreaterThan(told)
    expect(near.slice(told)).not.toContain(false)
    expect(reachDrawn()).toBe(0)
  })

  it("draws its marks as wide in pixels of the page on a dense screen as on any other", async () => {
    // A screen of two device pixels to a pixel of the page. The canvas draws at that ratio, and
    // the width of a point reaches the graphics card in device pixels. The marks' materials are
    // sized in pixels of the page; the renderer scales each by its own ratio when it gives it to
    // the card, so a satellite's 6 is told as 12 device pixels and is 6 pixels wide on the page.
    Object.defineProperty(window, "devicePixelRatio", { configurable: true, value: 2 })
    render(<Harness />)
    await settled()

    const drawing = screen.getByRole("region", { name: "星座视图场景" }).querySelector("canvas")
    expect(drawing?.width).toBe(WIDTH * 2)
    const widths = [...new Set(standInOutcomes().pointWidths)].sort((one, other) => one - other)
    expect(widths).toEqual([2 * SATELLITE_MARK_PX, 2 * STATION_MARK_PX, 2 * PARK_MARK_PX])
  })
})
