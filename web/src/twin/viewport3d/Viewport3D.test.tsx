import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { StrictMode, useState } from "react"
import type { ReactElement } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { playbackFrameFixture, playbackMetaFixture, venueFixture } from "../api/twinFixtures"
import { chartThemeFor } from "../../ui/chartTheme"
import { buildTwinScene } from "../shared/twinScene"
import type { CoverageFieldResponseJson } from "../api/types"
import { coverageColour } from "../shared/coverageColours"
import { fitView } from "../viewport2d/projection"
import { coverageOfField } from "./coverageOverlay"
import type { CoverageOverlaySpec } from "./coverageOverlay"
import type { RoomInsets } from "./TwinScene3D"
import type { TwinScene } from "../shared/twinScene"
import { TwinScene3D } from "./TwinScene3D"
import { pixelRatioFor } from "./SceneCanvas"
import { useCameraControls } from "./cameraControls"
import type { CameraControls } from "./cameraControls"
import { Viewport3D } from "./Viewport3D"

/** How many times a WebGL context was asked of a canvas, as the browser's own method was called. */
const webglContextsAsked = (getContext: ReturnType<typeof vi.spyOn>): number =>
  getContext.mock.calls.filter(([kind]: [string, unknown]) => kind === "webgl2" || kind === "webgl").length

const WIDTH = 800
const HEIGHT = 600
const scene = buildTwinScene({
  venue: venueFixture(),
  meta: playbackMetaFixture({ stationCount: 2, terminalCount: 6 }),
  frame: null,
  selectedNodeId: null,
})

let camera: CameraControls | null = null

/** The viewport with the camera controls a page keeps, and what the page chose. */
function Harness({ onSelect, coverage, onScene, scene: shown = scene, trafficFlowing, insets }: { readonly onSelect?: (nodeId: string | null) => void; readonly coverage?: CoverageOverlaySpec | null; readonly onScene?: (made: TwinScene3D) => void; readonly scene?: TwinScene; readonly trafficFlowing?: boolean; readonly insets?: RoomInsets }): ReactElement {
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const controls = useCameraControls(selectedNodeId)
  camera = controls
  return (
    <>
      <Viewport3D
        scene={shown}
        selectedNodeId={selectedNodeId}
        onSelect={(nodeId) => {
          setSelectedNodeId(nodeId)
          onSelect?.(nodeId)
        }}
        camera={controls}
        coverage={coverage}
        trafficFlowing={trafficFlowing}
        onScene={onScene}
        insets={insets}
      />
      <output aria-label="相机指令">{`${controls.order.preset}#${controls.order.serial}`}</output>
    </>
  )
}

const order = (): string => screen.getByRole("status", { name: "相机指令" }).textContent ?? ""

function pixelOf(nodeId: string): readonly [number, number] {
  const node = scene.nodes.find((candidate) => candidate.id === nodeId)
  if (node === undefined) {
    throw new Error(`no node ${nodeId}`)
  }
  const view = fitView(scene.bounds, WIDTH, HEIGHT)
  return [WIDTH / 2 + (node.position[0] - view.centerX) * view.scale, HEIGHT / 2 - (node.position[1] - view.centerY) * view.scale]
}

/** How many contexts the renderer gave up, as a browser lets it: one for each canvas that went away. */
let contextsReleased = 0

/** A WebGL context that answers whatever is asked of it and draws nothing: enough for a renderer to start. */
function fakeContext(): unknown {
  let next = 100
  const constants = new Map<string, number>()
  const known: Record<string, number> = { VERSION: 1, SHADING_LANGUAGE_VERSION: 2, SCISSOR_BOX: 3, VIEWPORT: 4, HIGH_FLOAT: 5, MEDIUM_FLOAT: 6, HIGH_INT: 7, MEDIUM_INT: 8 }
  const answers: Record<string, unknown> = {
    getParameter: (parameter: number) =>
      parameter === 1 ? "WebGL 2.0" : parameter === 2 ? "WebGL GLSL ES 3.00" : parameter === 3 || parameter === 4 ? new Int32Array([0, 0, WIDTH, HEIGHT]) : 16,
    // The renderer gives a context up through this extension, where the browser offers it.
    getExtension: (name: string) => (name === "WEBGL_lose_context" ? { loseContext: () => { contextsReleased += 1 } } : null),
    getSupportedExtensions: () => [],
    getShaderPrecisionFormat: () => ({ precision: 23, rangeMin: 127, rangeMax: 127 }),
    getContextAttributes: () => ({ alpha: true, antialias: true, depth: true, stencil: false, premultipliedAlpha: true, preserveDrawingBuffer: false }),
    checkFramebufferStatus: () => 36053,
    isContextLost: () => false,
    getProgramParameter: () => true,
    getShaderParameter: () => true,
    getProgramInfoLog: () => "",
    getShaderInfoLog: () => "",
    getActiveUniform: () => ({ name: "x", size: 1, type: 0 }),
    getActiveAttrib: () => ({ name: "a", size: 1, type: 0 }),
    getUniformLocation: () => ({}),
    getAttribLocation: () => 0,
    getError: () => 0,
    createProgram: () => ({}),
    createShader: () => ({}),
    createTexture: () => ({}),
    createBuffer: () => ({}),
    createFramebuffer: () => ({}),
    createVertexArray: () => ({}),
    createQuery: () => ({}),
  }
  const target: Record<string, unknown> = {}
  return new Proxy(target, {
    get(_item, property: string) {
      if (property in answers) {
        return answers[property]
      }
      if (known[property] !== undefined) {
        return known[property]
      }
      if (/^[A-Z][A-Z0-9_]*$/.test(property)) {
        if (!constants.has(property)) {
          next += 1
          constants.set(property, next)
        }
        return constants.get(property)
      }
      return () => undefined
    },
    set: () => true,
  })
}

const browserGetContext = HTMLCanvasElement.prototype.getContext

beforeEach(() => {
  Element.prototype.getBoundingClientRect = function getBoundingClientRect(this: Element) {
    return { left: 0, top: 0, right: WIDTH, bottom: HEIGHT, width: WIDTH, height: HEIGHT, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
  }
})

afterEach(() => {
  HTMLCanvasElement.prototype.getContext = browserGetContext
  camera = null
  vi.restoreAllMocks()
})

describe("the 3D viewport where WebGL is not to be had", () => {
  it("draws the plan instead, and says that it has", () => {
    render(<Harness />)

    const viewport = screen.getByRole("region", { name: "三维场景视图" })
    expect(viewport.getAttribute("data-mode")).toBe("compat")
    expect(within(viewport).getByRole("application", { name: "场所平面图" })).toBeDefined()
    expect(within(viewport).getByRole("status", { name: "视图状态" }).textContent).toContain("WebGL")
  })

  it("stills the dots on the plan's lines too when the traffic is stilled, as while a playback is paused", () => {
    // A window in which the terminals carried traffic: its lines have dots.
    const flowing = buildTwinScene({ venue: venueFixture(), meta: playbackMetaFixture({ stationCount: 2, terminalCount: 6 }), frame: playbackFrameFixture(0, { stationCount: 2, terminalCount: 6 }), selectedNodeId: null })
    const first = render(<Harness scene={flowing} />)
    expect(document.querySelector("[data-traffic-dot]")).not.toBeNull()

    first.unmount()
    render(<Harness scene={flowing} trafficFlowing={false} />)

    expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("compat")
    expect(document.querySelector("[data-traffic-dot]")).toBeNull()
    // The lines themselves stay.
    expect(document.querySelectorAll('[data-layer="access-lines"] [data-access-line]')).toHaveLength(flowing.accessLines.length)
  })

  it("asks for no WebGL context anywhere, neither for the view nor for a small view shown beside it", () => {
    const getContext = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null)
    render(<Harness />)

    fireEvent.click(screen.getByRole("button", { name: "显示小窗" }))
    fireEvent.click(screen.getByRole("button", { name: "主视角与小窗互换" }))
    expect(document.querySelectorAll('[aria-label="三维场景视图"] canvas')).toHaveLength(0)

    expect(webglContextsAsked(getContext)).toBe(0)
  })

  it("draws the whole place there: bodies, scenery, lines and nodes, and picks a node when clicked", () => {
    const onSelect = vi.fn()
    render(<Harness onSelect={onSelect} />)
    const plan = screen.getByRole("application", { name: "场所平面图" })

    expect(document.querySelector('[data-layer="obstacles"] rect[data-obstacle-id="bldg-a"]')).not.toBeNull()
    expect(document.querySelector('[data-layer="access-lines"] [data-access-line="ue-001>gnb-01"]')).not.toBeNull()
    expect(document.querySelectorAll('[data-layer="nodes"] [data-node-id]')).toHaveLength(8)

    const [x, y] = pixelOf("ue-003")
    fireEvent.pointerDown(plan, { clientX: x, clientY: y, button: 0, pointerId: 1 })
    fireEvent.pointerUp(plan, { clientX: x, clientY: y, button: 0, pointerId: 1 })
    expect(onSelect).toHaveBeenLastCalledWith("ue-003")
    expect(document.querySelector('[data-node-id="ue-003"][data-selected="true"]')).not.toBeNull()
  })

  it("takes its named views from the buttons on it", async () => {
    render(<Harness />)
    expect(order()).toBe("overview#1")

    for (const [label, preset] of [
      ["俯视", "top-down"],
      ["跟随", "follow"],
      ["角落", "corner"],
      ["总览", "overview"],
    ] as const) {
      fireEvent.click(screen.getByRole("button", { name: new RegExp(label) }))
      expect(order()).toContain(`${preset}#`)
    }
  })

  it("follows the node a person has chosen when asked to follow, and comes close to a node it is asked to locate", () => {
    render(<Harness />)
    const plan = screen.getByRole("application", { name: "场所平面图" })
    const [x, y] = pixelOf("ue-002")
    fireEvent.pointerDown(plan, { clientX: x, clientY: y, button: 0, pointerId: 1 })
    fireEvent.pointerUp(plan, { clientX: x, clientY: y, button: 0, pointerId: 1 })

    fireEvent.click(screen.getByRole("button", { name: /跟随/ }))
    expect(camera?.followedNodeId).toBe("ue-002")

    act(() => camera?.locate("gnb-02"))
    expect(camera?.order.preset).toBe("focus")
    expect(camera?.order.nodeId).toBe("gnb-02")
    expect(camera?.followedNodeId).toBeNull()
  })

  it("zooms and resets its view from its buttons", () => {
    render(<Harness />)
    const transform = (): string => document.querySelector('[data-viewport-role="main"] [data-layer="viewport"]')?.getAttribute("transform") ?? ""

    fireEvent.click(screen.getByRole("button", { name: "放大" }))
    const zoomed = transform()
    expect(zoomed).not.toBe("")
    expect(zoomed).not.toBe(`translate(${WIDTH / 2} ${HEIGHT / 2}) scale(${(WIDTH * 0.9) / 40} ${-(WIDTH * 0.9) / 40}) translate(-20 -12)`)

    fireEvent.click(screen.getByRole("button", { name: "复位视角" }))
    expect(transform()).toBe(`translate(${WIDTH / 2} ${HEIGHT / 2}) scale(${(WIDTH * 0.9) / 40} ${-(WIDTH * 0.9) / 40}) translate(-20 -12)`)
  })

  it("shows a second, small view of the whole place, and swaps what the two views show", () => {
    render(<Harness />)
    expect(document.querySelectorAll('[data-viewport-role="inset"]')).toHaveLength(0)

    const viewOf = (role: "main" | "inset"): string =>
      document.querySelector(`[data-viewport-role="${role}"] [data-layer="viewport"]`)?.getAttribute("transform") ?? ""
    const wholePlace = viewOf("main")
    expect(wholePlace).not.toBe("")

    // The main view is asked to come close to a node; it is no longer looking at the whole place.
    act(() => camera?.locate("ue-004"))
    const closeUp = viewOf("main")
    expect(closeUp).not.toBe(wholePlace)

    fireEvent.click(screen.getByRole("button", { name: "显示小窗" }))
    // The small view shows the whole place; the main one keeps the view that was asked for.
    expect(viewOf("main")).toBe(closeUp)
    expect(viewOf("inset")).toBe(wholePlace)

    fireEvent.click(screen.getByRole("button", { name: "主视角与小窗互换" }))
    expect(viewOf("main")).toBe(wholePlace)
    expect(viewOf("inset")).toBe(closeUp)

    // Closing the small view leaves the main view where it is.
    fireEvent.click(screen.getByRole("button", { name: "关闭小窗" }))
    expect(document.querySelectorAll('[data-viewport-role="inset"]')).toHaveLength(0)
    expect(viewOf("main")).toBe(wholePlace)
  })
})

/** The canvases the WebGL stand-in was asked of. */
let askedOf: HTMLCanvasElement[] = []

/** A browser that knows WebGL: its classes are defined, and each canvas that asks is answered by the stand-in context. */
function stubWebGL(): void {
  vi.stubGlobal("WebGLRenderingContext", function WebGLRenderingContext() {})
  vi.stubGlobal("WebGL2RenderingContext", function WebGL2RenderingContext() {})
  askedOf = []
  contextsReleased = 0
  HTMLCanvasElement.prototype.getContext = function getContext(this: HTMLCanvasElement, kind: string) {
    if (kind === "webgl2" || kind === "webgl") {
      askedOf.push(this)
      return fakeContext()
    }
    return null
  } as unknown as HTMLCanvasElement["getContext"]
}

describe("the 3D viewport where WebGL is to be had", () => {
  beforeEach(stubWebGL)

  it("opens a WebGL context only for a canvas that is drawn on: one for the view, and one more for a small view once shown", async () => {
    render(<Harness />)
    await waitFor(() => expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("webgl"))
    expect(askedOf).toHaveLength(1)

    fireEvent.click(screen.getByRole("button", { name: "显示小窗" }))
    await waitFor(() => expect(askedOf).toHaveLength(2))
    // Two canvases, each with the context it asked for: no context was asked of anything else.
    expect(new Set(askedOf).size).toBe(2)
    expect(document.querySelectorAll('[aria-label="三维场景视图"] canvas')).toHaveLength(2)
  })

  it("draws again on a new canvas after the console's strict mode has mounted, unmounted and mounted the view", async () => {
    const scenesReleased = vi.spyOn(TwinScene3D.prototype, "dispose")
    render(
      <StrictMode>
        <Harness />
      </StrictMode>,
    )

    // The first canvas gave its context up as the view was unmounted; the view that came back
    // draws on a canvas of its own, with a context of its own, and the view stays three-dimensional.
    await waitFor(() => expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("webgl"))
    await waitFor(() => expect(askedOf).toHaveLength(2))
    expect(new Set(askedOf).size).toBe(2)
    expect(scenesReleased).toHaveBeenCalledTimes(1)
    expect(contextsReleased).toBe(1)
    // The canvas on the page is the new one; the first, whose context was given up, is gone.
    const [first, second] = askedOf
    expect(document.querySelectorAll('[aria-label="三维场景视图"] canvas')).toHaveLength(1)
    expect(document.querySelector('[aria-label="三维场景视图"] canvas')).toBe(second)
    expect(first?.isConnected).toBe(false)
  })

  it("releases the scene and its graphics context when the view goes away, on a change to the plan or on leaving the page", async () => {
    const scenesReleased = vi.spyOn(TwinScene3D.prototype, "dispose")
    const { unmount } = render(<Harness />)
    await waitFor(() => expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("webgl"))

    // Chosen from the view's own control: the canvases go, and what they held is let go.
    fireEvent.click(screen.getByRole("checkbox", { name: "二维兼容模式" }))
    expect(document.querySelectorAll('[aria-label="三维场景视图"] canvas')).toHaveLength(0)
    expect(scenesReleased).toHaveBeenCalledTimes(1)
    expect(contextsReleased).toBe(1)

    // Chosen back: a scene and a context are opened again for the canvas that is drawn on.
    fireEvent.click(screen.getByRole("checkbox", { name: "二维兼容模式" }))
    await waitFor(() => expect(document.querySelectorAll('[aria-label="三维场景视图"] canvas')).toHaveLength(1))
    expect(askedOf).toHaveLength(2)

    // The page goes away: the second scene and context are let go with it.
    unmount()
    expect(scenesReleased).toHaveBeenCalledTimes(2)
    expect(contextsReleased).toBe(2)
  })

  it("draws with WebGL, and offers the plan as a mode a person can choose", () => {
    const { unmount } = render(<Harness />)

    const viewport = screen.getByRole("region", { name: "三维场景视图" })
    expect(viewport.getAttribute("data-mode")).toBe("webgl")
    expect(viewport.querySelector("canvas")).not.toBeNull()
    expect(screen.queryByRole("application", { name: "场所平面图" })).toBeNull()

    fireEvent.click(screen.getByRole("checkbox", { name: "二维兼容模式" }))
    expect(viewport.getAttribute("data-mode")).toBe("compat")
    expect(screen.getByRole("application", { name: "场所平面图" })).toBeDefined()

    expect(() => unmount()).not.toThrow()
  })

  it("falls back cleanly to the plan without console errors when WebGL globals exist but context creation returns null", async () => {
    HTMLCanvasElement.prototype.getContext = vi.fn().mockReturnValue(null) as unknown as HTMLCanvasElement["getContext"]
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined)

    render(<Harness />)

    await waitFor(() => expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("compat"))
    expect(screen.getByRole("application", { name: "场所平面图" })).toBeDefined()
    expect(consoleError).not.toHaveBeenCalled()
  })

  it("moves its scene to a named view when one is asked for, without an error", async () => {
    render(<Harness />)
    const compass = screen.getByRole("status", { name: "指南针" })
    // From the south, the opening view looks north.
    await waitFor(() => expect(compass.textContent).toContain("0°"), { timeout: 4000 })

    fireEvent.click(screen.getByRole("button", { name: /角落/ }))

    expect(order()).toContain("corner#")
    expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("webgl")
    // The corner view looks in from the place's south-west corner: north-east, 45 degrees round.
    await waitFor(() => expect(compass.textContent).toContain("45°"), { timeout: 6000 })
  }, 20000)
})

/** A coverage field over the middle of the laboratory: four points of reference-signal power, ten metres apart. */
function fieldFixture(): CoverageFieldResponseJson {
  return {
    field_id: "field-1",
    venue_id: "lab-studio",
    venue_version: "1.0.0",
    run_id: null,
    grid: { bounds_m: [10, 30, 5, 15], step_m: 10, height_m: 1.5, method: "builtin_ray_caster" },
    source: "builtin_ray_caster",
    metric: "rsrp_dbm",
    unit: "dBm",
    values: [
      [-110, -90],
      [-80, -70],
    ],
    confidence_level: "model_assumption",
    artifact_sha256: null,
  }
}

/** How many frames the scene has drawn, as its host says. */
const framesDrawn = (): number => Number(document.querySelector('[data-viewport-role="main"] [data-frames]')?.getAttribute("data-frames"))

describe("the scene draws only when something changes", () => {
  beforeEach(stubWebGL)
  it("leaves a still scene alone once it is drawn, and draws a flight until it lands", async () => {
    // The scene tells the page when it is made; the test keeps it, to ask whether it is moving.
    let drawn: TwinScene3D | null = null
    render(<Harness onScene={(made) => (drawn = made)} />)
    await waitFor(() => expect(drawn).not.toBeNull())
    // The opening flight is carried to its end, and then nothing in this scene moves: its
    // terminals stand still and carry no traffic.
    await waitFor(() => expect(drawn?.isAnimating()).toBe(false), { timeout: 8000 })
    // The last frame of the flight is drawn, and one more after it in which nothing moves; then
    // the scene is left alone.
    await new Promise((resolve) => setTimeout(resolve, 300))
    const settled = framesDrawn()
    await new Promise((resolve) => setTimeout(resolve, 900))
    expect(framesDrawn()).toBe(settled)

    fireEvent.click(screen.getByRole("button", { name: /角落/ }))
    await waitFor(() => expect(framesDrawn()).toBeGreaterThan(settled))
    await waitFor(() => expect(drawn?.isAnimating()).toBe(false), { timeout: 8000 })
    await new Promise((resolve) => setTimeout(resolve, 300))
    const landed = framesDrawn()
    await new Promise((resolve) => setTimeout(resolve, 700))
    expect(framesDrawn()).toBe(landed)
  }, 20000)

  it("keeps the sharpness it is drawn at within bounds, on a screen of many device pixels to a pixel", () => {
    expect(pixelRatioFor(1)).toBe(1)
    expect(pixelRatioFor(2)).toBe(2)
    // A screen with three device pixels to a pixel is drawn at two: the picture is as sharp as
    // a person can tell, and the graphics card is asked for no more than it can keep up with.
    expect(pixelRatioFor(3)).toBe(2)
    expect(pixelRatioFor(0)).toBe(1)
  })
})

describe("a coverage field over the ground", () => {
  beforeEach(stubWebGL)
  it("is laid over the scene with its legend, which says who computed it", async () => {
    render(<Harness coverage={coverageOfField(fieldFixture())} />)
    await waitFor(() => expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("webgl"))

    const legend = screen.getByLabelText("覆盖场图例")
    expect(within(legend).getByRole("group", { name: "RSRP 色标（dBm）" })).toBeDefined()
    expect(legend.textContent).toContain("-110")
    // In the words the plan and the dock name the same source by.
    expect(legend.textContent).toContain("来源：内置射线追踪")
    expect(screen.queryByRole("application", { name: "场所平面图" })).toBeNull()
  })

  it("keeps its legend and its notes above the room a page says its own controls take at the foot of the scene", async () => {
    render(<Harness coverage={coverageOfField(fieldFixture())} insets={{ top: 0, right: 0, bottom: 280, left: 0 }} />)
    await waitFor(() => expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("webgl"))

    // A playback bar 280 pixels high floats over the foot of the scene: nothing the viewport lays
    // at the foot stands under it, and the legend of the field is read whole.
    const foot = (element: HTMLElement): number => Number.parseInt(element.style.bottom, 10)
    expect(foot(screen.getByLabelText("覆盖场图例"))).toBeGreaterThanOrEqual(280)
    expect(foot(screen.getByRole("status", { name: "视图状态" }))).toBeGreaterThanOrEqual(280)
  })

  it("is laid over the plan, where the plan stands in for the scene, in the colour the plan gives each point", async () => {
    render(<Harness coverage={coverageOfField(fieldFixture())} />)
    await waitFor(() => expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("webgl"))
    fireEvent.click(screen.getByRole("checkbox", { name: "二维兼容模式" }))

    const theme = chartThemeFor("light")
    const cells = document.querySelectorAll('[data-layer="coverage"] [data-coverage-cell]')
    expect(cells).toHaveLength(4)
    // A cell is named by the corner it starts from, and the grid's points start at its minimum corner.
    const fillOf = (cell: Element): string | null => cell.getAttribute("fill")
    const weak = [...cells].find((cell) => cell.getAttribute("data-coverage-cell") === "10:5")
    const strong = [...cells].find((cell) => cell.getAttribute("data-coverage-cell") === "20:15")
    if (weak === undefined || strong === undefined) {
      throw new Error(`cells: ${[...cells].map((cell) => cell.getAttribute("data-coverage-cell")).join(",")}`)
    }
    void fillOf
    expect(weak?.getAttribute("fill")).toBe(coverageColour(-110, theme))
    expect(strong?.getAttribute("fill")).toBe(coverageColour(-70, theme))
    expect(weak?.getAttribute("fill")).not.toBe(strong?.getAttribute("fill"))
    expect(screen.getByLabelText("覆盖场图例")).toBeDefined()
  })
})

describe("what the scene says of itself", () => {
  beforeEach(stubWebGL)
  it("says that the dots on the lines are an illustration, where lines carry traffic", async () => {
    const withTraffic = buildTwinScene({ venue: venueFixture(), meta: playbackMetaFixture({ stationCount: 2, terminalCount: 6 }), frame: playbackFrameFixture(0, { stationCount: 2, terminalCount: 6 }), selectedNodeId: null })
    expect(withTraffic.accessLines.some((line) => line.active)).toBe(true)
    render(<HarnessWithScene scene={withTraffic} />)
    await waitFor(() => expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("webgl"))

    const note = screen.getByRole("status", { name: "连线说明" })
    expect(note.textContent).toContain("示意")
    expect(note.textContent).toContain("上行或下行")
    expect(note.textContent).toContain("速率")
  })

  it("offers the street and the river views beside the four it had, by their buttons", async () => {
    render(<Harness />)
    expect(screen.getByRole("button", { name: "街区近景" })).toBeDefined()
    expect(screen.getByRole("button", { name: "滨河" })).toBeDefined()

    fireEvent.click(screen.getByRole("button", { name: "街区近景" }))
    expect(order()).toContain("street#")
    fireEvent.click(screen.getByRole("button", { name: "滨河" }))
    expect(order()).toContain("riverside#")
  })
})

/** The viewport over a scene of a test's own, with the camera controls a page keeps. */
function HarnessWithScene({ scene: own }: { readonly scene: TwinScene }): ReactElement {
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const controls = useCameraControls(selectedNodeId)
  return <Viewport3D scene={own} selectedNodeId={selectedNodeId} onSelect={setSelectedNodeId} camera={controls} />
}

describe("what the viewports load", () => {
  it("is drawn from the console's own build: nothing comes from another site", () => {
    const sources = Object.values(
      import.meta.glob<string>(["./**/*.ts", "./**/*.tsx", "../viewport2d/**/*.ts", "../viewport2d/**/*.tsx", "!**/*.test.*"], {
        query: "?raw",
        import: "default",
        eager: true,
      }),
    )
    expect(sources.length).toBeGreaterThan(5)
    for (const source of sources) {
      expect(source).not.toMatch(/https?:\/\//i)
      expect(source).not.toMatch(/\/\/cdn\.|unpkg|jsdelivr/i)
    }
  })

  it("takes the scene library from the console's own dependencies, not from an address", () => {
    const sceneSource = Object.values(
      import.meta.glob<string>("./TwinScene3D.ts", { query: "?raw", import: "default", eager: true }),
    )[0]
    expect(sceneSource).toMatch(/from "three"/)
  })
})
