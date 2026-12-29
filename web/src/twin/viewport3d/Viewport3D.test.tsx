import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { StrictMode, useState } from "react"
import type { ReactElement } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { playbackFrameFixture, playbackMetaFixture, venueFixture } from "../api/twinFixtures"
import type { PlaybackMetaJson } from "../api/types"
import { chartThemeFor } from "../../ui/chartTheme"
import { buildTwinScene } from "../shared/twinScene"
import { pickDefaultFollowNodeId } from "../shared/scriptPreviewMotion"
import type { CoverageFieldResponseJson } from "../api/types"
import { coverageColour } from "../shared/coverageColours"
import { fitView } from "../viewport2d/projection"
import { coverageOfField } from "./coverageOverlay"
import type { CoverageOverlaySpec } from "./coverageOverlay"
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
const shape = { stationCount: 2, terminalCount: 6 }
const metaOf = (terminalTypeOf: (terminal: number) => string = (terminal) => (terminal % 2 === 1 ? "pedestrian" : "agv")): PlaybackMetaJson => {
  const meta = playbackMetaFixture(shape)
  let terminal = 0
  return { ...meta, nodes: meta.nodes.map((node) => (node.role === "terminal" ? { ...node, terminal_type: terminalTypeOf((terminal += 1)) } : node)) }
}
const scene = buildTwinScene({ venue: venueFixture(), meta: metaOf(), frame: null, selectedNodeId: null })

/** The same place with terminals that stand still — cameras on their poles — and so no node that a view could follow on the move. */
const stillScene = buildTwinScene({ venue: venueFixture(), meta: metaOf(() => "fixed_camera"), frame: null, selectedNodeId: null })

let camera: CameraControls | null = null

/** The viewport with the camera controls a page keeps, and what the page chose. */
function Harness({
  onSelect,
  coverage,
  onScene,
  scene: shown = scene,
  trafficFlowing,
  pipDefault = false,
  followNodeId,
  followsScene,
}: {
  readonly onSelect?: (nodeId: string | null) => void
  readonly coverage?: CoverageOverlaySpec | null
  readonly onScene?: (made: TwinScene3D) => void
  readonly scene?: TwinScene
  readonly trafficFlowing?: boolean
  /**
   * What the page says of the small view before a person chooses: that it is open or closed, or
   * `"scene"` where the page says nothing and the scene decides. A test that says nothing of it
   * gets a closed one, so that each looks at one view.
   */
  readonly pipDefault?: boolean | "scene"
  readonly followNodeId?: string | null
  /** The page tells its camera which terminal of the scene to follow where nothing is chosen. */
  readonly followsScene?: boolean
}): ReactElement {
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const controls = useCameraControls(selectedNodeId, followsScene ? pickDefaultFollowNodeId(shown.nodes) : null)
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
        pipDefaultOpen={pipDefault === "scene" ? undefined : pipDefault}
        followNodeId={followNodeId}
      />
      <output aria-label="相机指令">{`${controls.order.preset}#${controls.order.serial}`}</output>
    </>
  )
}

const order = (): string => screen.getByRole("status", { name: "相机指令" }).textContent ?? ""

/** The view that fills the viewport, and the small one in its corner, as each says what it shows. */
const bigView = (): HTMLElement => {
  const found = document.querySelector<HTMLElement>('[data-viewport-role="main"][data-view]')
  if (found === null) {
    throw new Error("no view fills the viewport")
  }
  return found
}
const smallView = (): HTMLElement | null => document.querySelector<HTMLElement>('[data-viewport-role="inset"]')

/** Presses a node on the view that fills the viewport, where it is drawn. */
const press = (nodeId: string): void => {
  const plan = within(bigView()).getByRole("application", { name: "场所平面图" })
  const [x, y] = pixelOf(nodeId)
  fireEvent.pointerDown(plan, { clientX: x, clientY: y, button: 0, pointerId: 1 })
  fireEvent.pointerUp(plan, { clientX: x, clientY: y, button: 0, pointerId: 1 })
}

/** How the plan in a view is drawn now: where the place stands in it and how near it is. */
const planTransformOf = (role: "main" | "inset"): string =>
  document.querySelector(`[data-viewport-role="${role}"] [data-layer="viewport"]`)?.getAttribute("transform") ?? ""

/** What the compass reads, in degrees, or null where it reads nothing. */
const compassDeg = (): number | null => {
  const read = screen.getByRole("status", { name: "指南针" }).textContent?.trim() ?? ""
  return read.endsWith("°") ? Number(read.slice(0, -1)) : null
}

/** The scene with its first pedestrian moved `east` metres and `north` metres from where it stands. */
const walkerMovedBy = (base: TwinScene, east: number, north = 0): TwinScene => ({
  ...base,
  nodes: base.nodes.map((node) => (node.id === "ue-001" ? { ...node, position: [node.position[0] + east, node.position[1] + north, node.position[2]] } : node)),
})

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
    // A place with nothing on the move: its small view has no node to follow, and shows the whole place.
    render(<Harness scene={stillScene} />)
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

    // Closing the small view gives the view that fills the viewport back to the page's own, which
    // was asked to come close to the node.
    fireEvent.click(screen.getByRole("button", { name: "关闭小窗" }))
    expect(document.querySelectorAll('[data-viewport-role="inset"]')).toHaveLength(0)
    expect(viewOf("main")).toBe(closeUp)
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

describe("the small view that follows a walker, on the plan", () => {
  it("stays closed from the start on the plan, though the scene has a pedestrian, and follows the first of them when a person opens it", () => {
    render(<Harness pipDefault="scene" />)

    // Where three dimensions are not to be had there is no camera to follow anything with, and a
    // second plan beside the first would only repeat it: the small view waits to be asked for.
    expect(smallView()).toBeNull()
    expect(screen.getByRole("button", { name: "显示小窗" }).getAttribute("aria-pressed")).toBe("false")

    fireEvent.click(screen.getByRole("button", { name: "显示小窗" }))

    expect(smallView()?.getAttribute("data-view")).toBe("follow")
    expect(smallView()?.getAttribute("data-followed-node")).toBe("ue-001")
    // Its caption names who it follows, and offers to swap it with the main view.
    expect(smallView()?.textContent).toContain("ue-001 · 跟随")
    // The main view stays the page's own view of the whole place.
    expect(bigView().getAttribute("data-view")).toBe("overview")
    expect(bigView().getAttribute("data-followed-node")).toBeNull()
    expect(screen.getByRole("button", { name: "关闭小窗" }).getAttribute("aria-pressed")).toBe("true")
  })

  it("follows the first pedestrian before a car or a drone that the scene lists earlier", () => {
    const walkersAndOthers = buildTwinScene({
      venue: venueFixture(),
      meta: metaOf((terminal) => ["vehicle", "uav", "pedestrian", "agv", "vehicle", "robot_dog"][terminal - 1] ?? "fixed"),
      frame: null,
      selectedNodeId: null,
    })

    // On the plan the small view is shown because the page says so.
    render(<Harness pipDefault scene={walkersAndOthers} />)

    expect(smallView()?.getAttribute("data-followed-node")).toBe("ue-003")
  })

  it("follows the first terminal that moves at all where the scene has no pedestrian", () => {
    const movers = buildTwinScene({ venue: venueFixture(), meta: metaOf(() => "agv"), frame: null, selectedNodeId: null })

    render(<Harness pipDefault scene={movers} />)

    expect(smallView()?.getAttribute("data-followed-node")).toBe("ue-001")
  })

  it("stays closed on a scene with no terminal that moves, and shows the whole place when a person opens it", () => {
    render(<Harness pipDefault="scene" scene={stillScene} />)

    expect(smallView()).toBeNull()
    expect(screen.getByRole("button", { name: "显示小窗" }).getAttribute("aria-pressed")).toBe("false")

    fireEvent.click(screen.getByRole("button", { name: "显示小窗" }))

    expect(smallView()?.getAttribute("data-view")).toBe("overview")
    expect(smallView()?.getAttribute("data-followed-node")).toBeNull()
    expect(smallView()?.textContent).toContain("总览")
  })

  it("is kept closed by a page that says so, though the scene has a pedestrian", () => {
    render(<Harness pipDefault={false} />)

    expect(smallView()).toBeNull()

    // A person may still open it, and it follows the walker.
    fireEvent.click(screen.getByRole("button", { name: "显示小窗" }))

    expect(smallView()?.getAttribute("data-followed-node")).toBe("ue-001")
  })

  it("takes a page's word each time the page changes it, over what the scene would decide", () => {
    const { rerender } = render(<Harness pipDefault="scene" scene={stillScene} />)
    expect(smallView()).toBeNull()

    // The page says to open it, on a scene where nothing moves.
    rerender(<Harness pipDefault scene={stillScene} />)
    expect(smallView()).not.toBeNull()
    expect(smallView()?.getAttribute("data-view")).toBe("overview")

    // The page says nothing again: the scene decides, and here that is to stay closed.
    rerender(<Harness pipDefault="scene" scene={stillScene} />)
    expect(smallView()).toBeNull()
  })

  it("follows the terminal a person chose in the main view, before the scene's own", () => {
    render(<Harness pipDefault />)

    press("ue-003")

    expect(smallView()?.getAttribute("data-followed-node")).toBe("ue-003")
    expect(smallView()?.textContent).toContain("ue-003 · 跟随")
  })

  it("follows the terminal a page names, where no person has chosen one", () => {
    const { unmount } = render(<Harness pipDefault followNodeId="ue-005" />)
    expect(smallView()?.getAttribute("data-followed-node")).toBe("ue-005")
    unmount()

    // A name that is no terminal of the scene, or none, leaves the choice to the scene.
    render(<Harness pipDefault followNodeId="gnb-01" />)
    expect(smallView()?.getAttribute("data-followed-node")).toBe("ue-001")
  })

  it("swaps with the main view when its caption is pressed, and swaps back", () => {
    render(<Harness pipDefault />)

    fireEvent.click(screen.getByRole("button", { name: "交换主视角与小窗：ue-001 · 跟随" }))

    // The main view now follows the walker, and the small one shows the whole place.
    expect(bigView().getAttribute("data-view")).toBe("follow")
    expect(bigView().getAttribute("data-followed-node")).toBe("ue-001")
    expect(smallView()?.getAttribute("data-view")).toBe("overview")
    expect(screen.getByRole("button", { name: "交换主视角与小窗：总览" })).toBeDefined()

    fireEvent.click(screen.getByRole("button", { name: "交换主视角与小窗：总览" }))

    expect(bigView().getAttribute("data-view")).toBe("overview")
    expect(smallView()?.getAttribute("data-followed-node")).toBe("ue-001")
  })

  it("swaps with the main view when the small view itself is pressed, where the press is not a drag of it", () => {
    render(<Harness pipDefault />)
    const small = smallView()
    if (small === null) {
      throw new Error("no small view")
    }
    const plan = within(small).getByRole("application", { name: "场所平面图" })

    // Held down in the small view and let go a pixel or two away: a press on it.
    fireEvent.pointerDown(plan, { clientX: 600, clientY: 40, button: 0, pointerId: 1 })
    fireEvent.click(plan, { clientX: 601, clientY: 41 })

    expect(bigView().getAttribute("data-view")).toBe("follow")
    expect(smallView()?.getAttribute("data-view")).toBe("overview")

    // Held down and moved across the small view: the view is turned or panned, and is not swapped.
    fireEvent.pointerDown(plan, { clientX: 600, clientY: 40, button: 0, pointerId: 1 })
    fireEvent.click(plan, { clientX: 640, clientY: 60 })

    expect(bigView().getAttribute("data-view")).toBe("follow")
    expect(smallView()?.getAttribute("data-view")).toBe("overview")
  })

  it("shows the whole place while the main view itself follows a node", () => {
    render(<Harness pipDefault followsScene />)

    // Asked to follow with nothing chosen, the page's camera follows the scene's own pedestrian.
    // (The view's own button is named by its label; the small view's caption speaks of following too.)
    fireEvent.click(screen.getByRole("button", { name: /^跟随/ }))

    expect(camera?.followedNodeId).toBe("ue-001")
    expect(order()).toMatch(/^follow#/)
    expect(bigView().getAttribute("data-view")).toBe("follow")
    expect(bigView().getAttribute("data-followed-node")).toBe("ue-001")
    expect(smallView()?.getAttribute("data-view")).toBe("overview")
    expect(smallView()?.textContent).toContain("总览")
  })

  it("is put away by its button, and brought back following the same walker", () => {
    render(<Harness pipDefault />)

    fireEvent.click(screen.getByRole("button", { name: "关闭小窗" }))
    expect(smallView()).toBeNull()
    // The main view is left as it was.
    expect(bigView().getAttribute("data-view")).toBe("overview")

    fireEvent.click(screen.getByRole("button", { name: "显示小窗" }))
    expect(smallView()?.getAttribute("data-followed-node")).toBe("ue-001")
  })

  it("keeps the main view where the page's camera put it while the small view follows a walker", () => {
    render(<Harness pipDefault />)

    act(() => camera?.locate("ue-004"))

    expect(bigView().getAttribute("data-view")).toBe("focus")
    expect(smallView()?.getAttribute("data-followed-node")).toBe("ue-001")
  })

  it("changes hands on the first press, before any view has been asked for again: each plan is then drawn as the other was", () => {
    render(<Harness pipDefault />)
    const wholePlace = planTransformOf("main")
    const closeUp = planTransformOf("inset")
    expect(wholePlace).not.toBe("")
    expect(closeUp).not.toBe(wholePlace)

    // The page's first request and the small view's first one are both the first each has made.
    // Each view is asked by a number of its own all the same, so each takes up what it is handed.
    fireEvent.click(screen.getByRole("button", { name: "交换主视角与小窗：ue-001 · 跟随" }))

    // The plan that fills the viewport is drawn on the walker; the small one on the whole place.
    expect(planTransformOf("main")).toBe(closeUp)
    expect(planTransformOf("inset")).toBe(wholePlace)

    // And back again.
    fireEvent.click(screen.getByRole("button", { name: "交换主视角与小窗：总览" }))

    expect(planTransformOf("main")).toBe(wholePlace)
    expect(planTransformOf("inset")).toBe(closeUp)
  })

  it("gives the main view back to the page's view when the small view is put away, after the two had changed hands", () => {
    render(<Harness pipDefault />)
    fireEvent.click(screen.getByRole("button", { name: /^角落/ }))
    const corner = planTransformOf("main")
    expect(order()).toMatch(/^corner#/)
    expect(order()).not.toMatch(/^corner#1$/)

    fireEvent.click(screen.getByRole("button", { name: "交换主视角与小窗：ue-001 · 跟随" }))
    expect(planTransformOf("main")).not.toBe(corner)

    fireEvent.click(screen.getByRole("button", { name: "关闭小窗" }))

    // The page's view is the corner view, and the plan that fills the viewport is drawn there again.
    expect(smallView()).toBeNull()
    expect(bigView().getAttribute("data-view")).toBe("corner")
    expect(planTransformOf("main")).toBe(corner)
  })
})

describe("the small view that follows a walker, in three dimensions", () => {
  beforeEach(stubWebGL)

  /** The viewport on a page, left once the browser has let its scene be drawn in three dimensions. */
  const drawn = async (page: ReactElement): Promise<void> => {
    render(page)
    await waitFor(() => expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("webgl"))
  }

  it("is open from the start on a scene that has a pedestrian, and follows the first of them", async () => {
    await drawn(<Harness pipDefault="scene" />)

    expect(smallView()?.getAttribute("data-view")).toBe("follow")
    expect(smallView()?.getAttribute("data-followed-node")).toBe("ue-001")
    // Its caption names who it follows, and offers to swap it with the main view.
    expect(smallView()?.textContent).toContain("ue-001 · 跟随")
    // The main view stays the page's own view of the whole place.
    expect(bigView().getAttribute("data-view")).toBe("overview")
    expect(bigView().getAttribute("data-followed-node")).toBeNull()
    expect(screen.getByRole("button", { name: "关闭小窗" }).getAttribute("aria-pressed")).toBe("true")
  })

  it("stays closed from the start on a scene with no terminal that moves, and shows the whole place when a person opens it", async () => {
    await drawn(<Harness pipDefault="scene" scene={stillScene} />)

    expect(smallView()).toBeNull()
    // One canvas, and so one context: nothing is drawn for a view that is not on screen.
    expect(askedOf).toHaveLength(1)
    expect(screen.getByRole("button", { name: "显示小窗" }).getAttribute("aria-pressed")).toBe("false")

    fireEvent.click(screen.getByRole("button", { name: "显示小窗" }))

    await waitFor(() => expect(askedOf).toHaveLength(2))
    expect(smallView()?.getAttribute("data-view")).toBe("overview")
    expect(smallView()?.getAttribute("data-followed-node")).toBeNull()
  })

  it("is kept closed by a page that says so, though the scene has a pedestrian", async () => {
    await drawn(<Harness pipDefault={false} />)

    expect(smallView()).toBeNull()
    expect(askedOf).toHaveLength(1)
  })

  it("is opened for a terminal a page names, where the scene has none that moves", async () => {
    await drawn(<Harness pipDefault="scene" scene={stillScene} followNodeId="ue-002" />)

    expect(smallView()?.getAttribute("data-followed-node")).toBe("ue-002")
  })

  it("is closed again by itself when the scene can no longer be drawn in three dimensions and the plan takes its place", async () => {
    await drawn(<Harness pipDefault="scene" />)
    expect(smallView()).not.toBeNull()

    // The browser takes back the context of the view that fills the viewport.
    const canvas = document.querySelector('[aria-label="三维场景视图"] canvas')
    if (canvas === null) {
      throw new Error("no canvas")
    }
    act(() => {
      canvas.dispatchEvent(new Event("webglcontextlost", { cancelable: true }))
    })
    await waitFor(() => expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("compat"))

    // The small view was open only because the scene was drawn in three dimensions. It closes
    // with that, and the plan stands alone; a person may still open a second one.
    expect(smallView()).toBeNull()
    expect(screen.getAllByRole("application", { name: "场所平面图" })).toHaveLength(1)

    fireEvent.click(screen.getByRole("button", { name: "显示小窗" }))

    expect(smallView()?.getAttribute("data-followed-node")).toBe("ue-001")
  })

  it("changes hands on the first press: each canvas is asked for the other view and goes there, and neither canvas is made again", async () => {
    const flownTo = vi.spyOn(TwinScene3D.prototype, "flyToPreset")
    await drawn(<Harness pipDefault="scene" />)
    await waitFor(() => expect(flownTo).toHaveBeenCalledTimes(2))
    const canvases = [...document.querySelectorAll('[aria-label="三维场景视图"] canvas')]
    expect(canvases).toHaveLength(2)
    flownTo.mockClear()

    // The page's first request and the small view's first one are both the first each has made.
    fireEvent.click(screen.getByRole("button", { name: "交换主视角与小窗：ue-001 · 跟随" }))

    // Each canvas is asked all the same: the one that fills the viewport to follow the walker,
    // and the small one to look at the whole place. Neither is made again to be asked.
    await waitFor(() => expect(flownTo).toHaveBeenCalledTimes(2))
    expect(flownTo).toHaveBeenCalledWith("follow", scene, "ue-001")
    expect(flownTo).toHaveBeenCalledWith("overview", scene, null)
    expect(askedOf).toHaveLength(2)
    expect([...document.querySelectorAll('[aria-label="三维场景视图"] canvas')]).toEqual(canvases)

    // And each camera goes where it is asked.
    const sceneAsked = (preset: string): TwinScene3D => {
      const context = flownTo.mock.contexts[flownTo.mock.calls.findIndex((call) => call[0] === preset)]
      if (!(context instanceof TwinScene3D)) {
        throw new Error(`no scene was asked for ${preset}`)
      }
      return context
    }
    const walker = scene.nodes.find((node) => node.id === "ue-001")
    if (walker === undefined) {
      throw new Error("no pedestrian")
    }
    const toWalker = sceneAsked("follow")
    const toPlace = sceneAsked("overview")
    await waitFor(() => expect(toWalker.pose().target[0]).toBeCloseTo(walker.position[0], 3), { timeout: 6000 })
    expect(toWalker.pose().target[1]).toBeCloseTo(walker.position[1], 3)
    await waitFor(() => expect(toPlace.pose().target[0]).toBeCloseTo((scene.bounds.minX + scene.bounds.maxX) / 2, 3), { timeout: 6000 })
    expect(toPlace.pose().target[1]).toBeCloseTo((scene.bounds.minY + scene.bounds.maxY) / 2, 3)
    expect(bigView().getAttribute("data-view")).toBe("follow")
    expect(smallView()?.getAttribute("data-view")).toBe("overview")
  }, 20000)

  it("gives the main view back to the page's view when a person asks for the plan while the two have changed hands", async () => {
    await drawn(<Harness pipDefault="scene" />)
    fireEvent.click(screen.getByRole("button", { name: "交换主视角与小窗：ue-001 · 跟随" }))
    expect(bigView().getAttribute("data-view")).toBe("follow")

    fireEvent.click(screen.getByRole("checkbox", { name: "二维兼容模式" }))

    // One plan, drawn on the whole place as the page's own view has it. The small view was open
    // only because the scene was three-dimensional, and the main view is the page's again.
    expect(screen.getAllByRole("application", { name: "场所平面图" })).toHaveLength(1)
    expect(bigView().getAttribute("data-view")).toBe("overview")
    expect(planTransformOf("main")).toBe(`translate(${WIDTH / 2} ${HEIGHT / 2}) scale(${(WIDTH * 0.9) / 40} ${-(WIDTH * 0.9) / 40}) translate(-20 -12)`)
    expect(document.querySelector('[aria-label="三维场景视图"] canvas')).toBeNull()
  })

  it("gives the main view back to the page's view when the scene changes for one with nothing to follow, and does not change hands again on the next", async () => {
    const flownTo = vi.spyOn(TwinScene3D.prototype, "flyToPreset")
    const page = (own: TwinScene): ReactElement => <Harness pipDefault="scene" scene={own} />
    const { rerender } = render(page(scene))
    await waitFor(() => expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("webgl"))
    await waitFor(() => expect(flownTo).toHaveBeenCalledWith("follow", scene, "ue-001"))
    // The scene that fills the viewport is the one asked first, for the whole place.
    const main = flownTo.mock.contexts[0]
    if (!(main instanceof TwinScene3D)) {
      throw new Error("no scene fills the viewport")
    }
    fireEvent.click(screen.getByRole("button", { name: /^角落/ }))
    expect(flownTo).toHaveBeenLastCalledWith("corner", scene, null)

    fireEvent.click(screen.getByRole("button", { name: "交换主视角与小窗：ue-001 · 跟随" }))
    expect(bigView().getAttribute("data-view")).toBe("follow")
    flownTo.mockClear()

    // The place changes for one whose terminals all stand still. There is nothing left for the
    // small view to follow, so it closes; the view that fills the viewport is the page's again,
    // and its camera is asked for the corner view a second time.
    rerender(page(stillScene))
    expect(smallView()).toBeNull()
    expect(bigView().getAttribute("data-view")).toBe("corner")
    expect(flownTo).toHaveBeenCalledWith("corner", stillScene, null)
    expect(main.followedNodeId()).toBeNull()
    await waitFor(() => expect(main.pose().target[0]).toBeCloseTo((stillScene.bounds.minX + stillScene.bounds.maxX) / 2, 3), { timeout: 6000 })

    // A scene with a walker in it comes back. The small view opens beside the page's view, and
    // the two have not changed hands a second time: the main view is not asked to follow anyone.
    rerender(page(scene))
    await waitFor(() => expect(smallView()?.getAttribute("data-followed-node")).toBe("ue-001"))
    expect(bigView().getAttribute("data-view")).toBe("corner")
    const askedOfMain = flownTo.mock.calls.filter((_, index) => flownTo.mock.contexts[index] === main).map((call) => call[0])
    expect(askedOfMain).not.toContain("follow")
    expect(askedOfMain).not.toContain("overview")
  }, 20000)

  /** The canvas of the view that fills the viewport. The test browser measures no element and holds no pointer; both are given as the control that turns the camera needs them. */
  const bigCanvas = (): HTMLCanvasElement => {
    const canvas = bigView().querySelector("canvas")
    if (canvas === null) {
      throw new Error("no canvas")
    }
    Object.defineProperty(canvas, "clientWidth", { configurable: true, get: () => WIDTH })
    Object.defineProperty(canvas, "clientHeight", { configurable: true, get: () => HEIGHT })
    canvas.setPointerCapture = (): void => undefined
    canvas.releasePointerCapture = (): void => undefined
    return canvas
  }

  /** A drag of the camera of the view that fills the viewport: the pointer held down on its canvas, moved across, and let go. */
  const dragCamera = (fromX: number, toX: number): void => {
    const canvas = bigCanvas()
    fireEvent.pointerDown(canvas, { button: 0, clientX: fromX, clientY: 300, pageX: fromX, pageY: 300, pointerId: 1, pointerType: "mouse", isPrimary: true })
    // The control hears the move and the release on the document, as a drag leaves the element it began on.
    fireEvent.pointerMove(document, { clientX: toX, clientY: 300, pageX: toX, pageY: 300, pointerId: 1, pointerType: "mouse" })
    fireEvent.pointerUp(document, { button: 0, clientX: toX, clientY: 300, pageX: toX, pageY: 300, pointerId: 1, pointerType: "mouse" })
  }

  /** How far the camera of a scene stands from what it looks at. */
  const reachOfScene = (drawnScene: TwinScene3D): number => {
    const pose = drawnScene.pose()
    return Math.hypot(pose.position[0] - pose.target[0], pose.position[1] - pose.target[1], pose.position[2] - pose.target[2])
  }

  /** Waits until the compass has read the same whole degree for half a second, and gives that reading: the camera has finished moving. */
  const settledCompass = async (): Promise<number> => {
    let last = compassDeg()
    for (let waited = 0; waited < 20_000; waited += 500) {
      await new Promise((resolve) => setTimeout(resolve, 500))
      const now = compassDeg()
      if (now === last && now !== null) {
        return now
      }
      last = now
    }
    throw new Error(`the compass did not settle: ${last}`)
  }

  /** Opens the page on a scene drawn in three dimensions, with the page's camera following its first pedestrian from behind. */
  const followingInThreeDimensions = async (): Promise<{ readonly followed: () => TwinScene3D; readonly rerender: (scene: TwinScene) => void }> => {
    const flownTo = vi.spyOn(TwinScene3D.prototype, "flyToPreset")
    const page = (own: TwinScene): ReactElement => <Harness pipDefault={false} followsScene scene={own} />
    const { rerender } = render(page(scene))
    await waitFor(() => expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("webgl"))
    fireEvent.click(screen.getByRole("button", { name: /^跟随/ }))
    const followed = (): TwinScene3D => {
      const context = flownTo.mock.contexts[flownTo.mock.calls.findIndex((call) => call[0] === "follow")]
      if (!(context instanceof TwinScene3D)) {
        throw new Error("no scene follows the pedestrian")
      }
      return context
    }
    await waitFor(() => expect(followed().hasActiveMotion()).toBe(false), { timeout: 6000 })
    expect(compassDeg()).toBe(0)
    return { followed, rerender: (own) => rerender(page(own)) }
  }

  it("leaves the camera where a person turned it, and does not bring it back behind the walker when the walker goes on", async () => {
    const { followed, rerender } = await followingInThreeDimensions()

    // A person drags the view a little way round, and the walker's next window comes at once.
    dragCamera(400, 480)
    rerender(walkerMovedBy(scene, 0.4))

    await waitFor(() => expect(compassDeg()).not.toBe(0), { timeout: 8000 })
    const turned = await settledCompass()
    // Well round from north, and from the way the walker goes.
    expect(turned).not.toBe(0)
    expect(turned).not.toBe(90)

    // The walker goes on east. The camera goes with it and keeps the person's angle on it: it is
    // not brought back round behind the walker.
    const before = reachOfScene(followed())
    rerender(walkerMovedBy(scene, 4))
    const after = await settledCompass()

    expect(after).toBe(turned)
    expect(reachOfScene(followed())).toBeCloseTo(before, 5)
  }, 40000)

  it("leaves the camera where a person zoomed it, and does not bring it back behind the walker when the walker goes on", async () => {
    const { followed, rerender } = await followingInThreeDimensions()
    const canvas = bigCanvas()
    const before = reachOfScene(followed())

    // A person turns the wheel towards the view, three notches. The control brings the camera
    // nearer at once, and the walker's next window comes before the frame after it.
    fireEvent.wheel(canvas, { deltaY: -100, clientX: 400, clientY: 300 })
    fireEvent.wheel(canvas, { deltaY: -100, clientX: 400, clientY: 300 })
    fireEvent.wheel(canvas, { deltaY: -100, clientX: 400, clientY: 300 })
    rerender(walkerMovedBy(scene, 0.4))

    // The camera has come nearer to the walker, and stays as near as it was brought.
    await waitFor(() => expect(reachOfScene(followed())).toBeLessThan(before * 0.9), { timeout: 8000 })
    const near = reachOfScene(followed())

    // The walker goes on east. The camera goes with it, as near as it was, still looking north:
    // it is not brought round behind the walker, which would stand it further off again.
    rerender(walkerMovedBy(scene, 4))
    const after = await settledCompass()

    expect(after).toBe(0)
    expect(reachOfScene(followed())).toBeCloseTo(near, 5)
  }, 40000)

  it("opens a graphics context for each canvas on screen: two while the small view is shown, and one when it is put away", async () => {
    const scenesReleased = vi.spyOn(TwinScene3D.prototype, "dispose")
    render(<Harness pipDefault="scene" />)
    await waitFor(() => expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("webgl"))

    // Two canvases, each with the context it asked for: no context was asked of anything else.
    expect(document.querySelectorAll('[aria-label="三维场景视图"] canvas')).toHaveLength(2)
    expect(askedOf).toHaveLength(2)
    expect(new Set(askedOf).size).toBe(2)

    fireEvent.click(screen.getByRole("button", { name: "关闭小窗" }))

    // The small view's canvas, its scene and its context are let go with it.
    expect(document.querySelectorAll('[aria-label="三维场景视图"] canvas')).toHaveLength(1)
    await waitFor(() => expect(contextsReleased).toBe(1))
    expect(scenesReleased).toHaveBeenCalledTimes(1)
    expect(askedOf[0]).toBe(document.querySelector('[aria-label="三维场景视图"] canvas'))

    fireEvent.click(screen.getByRole("button", { name: "显示小窗" }))

    await waitFor(() => expect(askedOf).toHaveLength(3))
    expect(document.querySelectorAll('[aria-label="三维场景视图"] canvas')).toHaveLength(2)
  })

  it("follows the walker in the small view alone, and the compass reads the main view", async () => {
    // What each scene the viewport makes is asked of, read at the scene's own door.
    const flownTo = vi.spyOn(TwinScene3D.prototype, "flyToPreset")
    const told = vi.fn()
    render(<Harness pipDefault="scene" onScene={told} />)
    const compass = screen.getByRole("status", { name: "指南针" })
    await waitFor(() => expect(screen.getByRole("region", { name: "三维场景视图" }).getAttribute("data-mode")).toBe("webgl"))

    // The view that fills the viewport is asked for the whole place and follows no one; the small
    // view is asked to follow the pedestrian.
    expect(flownTo).toHaveBeenCalledWith("overview", scene, null)
    expect(flownTo).toHaveBeenCalledWith("follow", scene, "ue-001")
    // A page that asks for the scene is told of the one that fills the viewport, once, and not of the small one's.
    expect(told).toHaveBeenCalledTimes(1)
    expect(told.mock.calls[0]?.[0]?.followedNodeId()).toBeNull()
    const small = flownTo.mock.contexts.find((context): context is TwinScene3D => context instanceof TwinScene3D && context.followedNodeId() === "ue-001")
    const walker = scene.nodes.find((node) => node.id === "ue-001")
    if (small === undefined || walker === undefined) {
      throw new Error("no small view following the pedestrian")
    }
    // Its camera comes to the walker, where it looks.
    await waitFor(() => expect(small.pose().target[0]).toBeCloseTo(walker.position[0], 3), { timeout: 6000 })
    expect(small.pose().target[1]).toBeCloseTo(walker.position[1], 3)

    // The main view goes to the corner, north-east: the compass reads 45 degrees.
    fireEvent.click(screen.getByRole("button", { name: /角落/ }))
    await waitFor(() => expect(compass.textContent).toContain("45°"), { timeout: 6000 })

    // Swapped: the main view is the one that follows the walker and looks north, and the compass
    // reads that — not the 45 degrees of the corner view, which is now the small one. The whole
    // reading is compared: "0°" is the end of "10°" and "20°" as well.
    fireEvent.click(screen.getByRole("button", { name: "交换主视角与小窗：ue-001 · 跟随" }))
    await waitFor(() => expect(compass.textContent).toMatch(/^0°$/), { timeout: 6000 })
    await new Promise((resolve) => setTimeout(resolve, 400))
    expect(compass.textContent).toBe("0°")
    expect(bigView().getAttribute("data-followed-node")).toBe("ue-001")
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
    expect(legend.textContent).toContain("来源：内置射线投射器")
    expect(screen.queryByRole("application", { name: "场所平面图" })).toBeNull()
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
