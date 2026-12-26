import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { StrictMode, useState } from "react"
import type { ReactElement } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { playbackMetaFixture, venueFixture } from "../api/twinFixtures"
import { buildTwinScene } from "../shared/twinScene"
import { fitView } from "../viewport2d/projection"
import { TwinScene3D } from "./TwinScene3D"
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
function Harness({ onSelect }: { readonly onSelect?: (nodeId: string | null) => void }): ReactElement {
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const controls = useCameraControls(selectedNodeId)
  camera = controls
  return (
    <>
      <Viewport3D
        scene={scene}
        selectedNodeId={selectedNodeId}
        onSelect={(nodeId) => {
          setSelectedNodeId(nodeId)
          onSelect?.(nodeId)
        }}
        camera={controls}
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

describe("the 3D viewport where WebGL is to be had", () => {
  let askedOf: HTMLCanvasElement[] = []

  beforeEach(() => {
    // A browser that knows WebGL at all defines these; the context itself is the stand-in below.
    vi.stubGlobal("WebGLRenderingContext", function WebGLRenderingContext() {})
    vi.stubGlobal("WebGL2RenderingContext", function WebGL2RenderingContext() {})
    askedOf = []
    contextsReleased = 0
    // The stand-in answers for WebGL, and remembers which canvas asked; anything else has no context.
    HTMLCanvasElement.prototype.getContext = function getContext(this: HTMLCanvasElement, kind: string) {
      if (kind === "webgl2" || kind === "webgl") {
        askedOf.push(this)
        return fakeContext()
      }
      return null
    } as unknown as HTMLCanvasElement["getContext"]
  })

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
