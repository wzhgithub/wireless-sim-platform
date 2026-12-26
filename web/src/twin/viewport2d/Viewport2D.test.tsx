import { fireEvent, render, screen } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { chartThemeFor } from "../../ui/chartTheme"
import { HANDOVER, OCCLUSION, playbackFrameFixture, playbackMetaFixture, venueFixture } from "../api/twinFixtures"
import { buildTwinScene } from "../shared/twinScene"
import type { TwinScene } from "../shared/twinScene"
import { fitView } from "./projection"
import { Viewport2D } from "./Viewport2D"
import type { GroundPointer, HoverReadout } from "./Viewport2D"

const WIDTH = 800
const HEIGHT = 600
const shape = { stationCount: 2, terminalCount: 6 }

function sceneOf(frameIndex: number | null, selectedNodeId: string | null = null): TwinScene {
  return buildTwinScene({
    venue: venueFixture(),
    meta: playbackMetaFixture(shape),
    frame: frameIndex === null ? null : playbackFrameFixture(frameIndex, shape),
    selectedNodeId,
  })
}

/** Where a node is drawn, in the viewport's pixels. */
function pixelOf(scene: TwinScene, nodeId: string): readonly [number, number] {
  const node = scene.nodes.find((candidate) => candidate.id === nodeId)
  if (node === undefined) {
    throw new Error(`no node ${nodeId}`)
  }
  const view = fitView(scene.bounds, WIDTH, HEIGHT)
  const [x, y] = node.position
  return [WIDTH / 2 + (x - view.centerX) * view.scale, HEIGHT / 2 - (y - view.centerY) * view.scale]
}

function pointer(svg: Element, type: "pointerDown" | "pointerMove" | "pointerUp", x: number, y: number): void {
  fireEvent[type](svg, { clientX: x, clientY: y, button: 0, pointerId: 1 })
}

function layer(name: string): Element {
  const found = document.querySelector(`[data-layer="${name}"]`)
  if (found === null) {
    throw new Error(`no layer ${name}`)
  }
  return found
}

beforeEach(() => {
  // The test browser measures nothing: the viewport is told how much room it has.
  Element.prototype.getBoundingClientRect = function getBoundingClientRect(this: Element) {
    return { left: 0, top: 0, right: WIDTH, bottom: HEIGHT, width: WIDTH, height: HEIGHT, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
  }
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe("the two-dimensional viewport", () => {
  it("draws the place in layers: what a radio wave ignores, what blocks it, the lines between nodes, and the nodes", () => {
    render(<Viewport2D scene={sceneOf(null)} selectedNodeId={null} onSelect={() => undefined} />)

    expect(document.querySelector('[data-layer="obstacles"] rect[data-obstacle-id="bldg-a"]')).not.toBeNull()
    // A cylinder is drawn round, and a body of the Live Site is marked as belonging to it.
    const pole = document.querySelector('[data-layer="obstacles"] ellipse[data-obstacle-id="rru-pole"]')
    expect(pole?.getAttribute("data-site-locked")).toBe("true")
    expect(layer("scenery").childElementCount).toBeGreaterThan(0)
    expect(document.querySelector('[data-layer="nodes"] [data-node-id="gnb-01"][data-kind="station"]')).not.toBeNull()
    expect(document.querySelector('[data-layer="nodes"] [data-node-id="ue-001"][data-kind="terminal"][data-terminal-type="pedestrian"]')).not.toBeNull()
    // Each terminal is joined to the station serving it.
    expect(document.querySelector('[data-layer="access-lines"] [data-access-line="ue-001>gnb-01"]')).not.toBeNull()
  })

  it("draws a polygon from its own corners, and a body turned on the place as turned", () => {
    const scene = buildTwinScene({
      venue: venueFixture({
        obstacles: [
          {
            obstacle_id: "wing",
            name: "配楼",
            shape: "polygon",
            position_m: [0, 0, 0],
            size_m: [0, 0, 3],
            rotation_deg: [0, 0, 0],
            footprint_m: [
              [10, 10],
              [16, 10],
              [13, 15],
            ],
            material: "concrete",
            attenuation_db: 0,
            editable: true,
            site_locked: false,
          },
          {
            obstacle_id: "turned",
            name: "斜楼",
            shape: "box",
            position_m: [30, 6, 0],
            size_m: [8, 3, 3],
            rotation_deg: [0, 0, 30],
            footprint_m: null,
            material: "concrete",
            attenuation_db: 0,
            editable: true,
            site_locked: false,
          },
        ],
        site_boundary: { has_live_site: false, locked_node_ids: [], locked_obstacle_ids: [], boundary_statement: "", factory_default_snapshot_sha256: null },
      }),
      meta: playbackMetaFixture(shape),
      frame: null,
      selectedNodeId: null,
    })
    render(<Viewport2D scene={scene} selectedNodeId={null} onSelect={() => undefined} />)

    const polygon = document.querySelector('[data-layer="obstacles"] polygon[data-obstacle-id="wing"]')
    expect(polygon?.getAttribute("points")?.split(" ").length).toBe(3)
    expect(document.querySelector('[data-layer="obstacles"] [data-obstacle-id="turned"]')?.getAttribute("transform")).toContain("rotate(-30")
  })

  it("picks the node a person clicks on, and clears the choice when they click the ground", () => {
    const scene = sceneOf(null)
    const onSelect = vi.fn()
    render(<Viewport2D scene={scene} selectedNodeId={null} onSelect={onSelect} />)
    const svg = screen.getByRole("application", { name: "场所平面图" })

    const [x, y] = pixelOf(scene, "ue-001")
    pointer(svg, "pointerDown", x, y)
    pointer(svg, "pointerUp", x, y)
    expect(onSelect).toHaveBeenLastCalledWith("ue-001")

    pointer(svg, "pointerDown", 400, 300)
    pointer(svg, "pointerUp", 400, 300)
    expect(onSelect).toHaveBeenLastCalledWith(null)
  })

  it("reads out, under the pointer, where it is in the place and what is there", () => {
    const scene = sceneOf(0)
    render(<Viewport2D scene={scene} selectedNodeId={null} onSelect={() => undefined} />)
    const svg = screen.getByRole("application", { name: "场所平面图" })
    const readout = (): string => screen.getByRole("status", { name: "悬停读数" }).textContent ?? ""

    pointer(svg, "pointerMove", 40, 516)
    expect(readout()).toContain("0.0 m")
    expect(readout()).not.toContain("终端")

    const [x, y] = pixelOf(scene, "ue-001")
    pointer(svg, "pointerMove", x, y)
    expect(readout()).toContain("ue-001")
    expect(readout()).toContain("行人")
    expect(readout()).toContain("gnb-01")
    expect(readout()).toContain("RSRP")

    // The first building stands at (12, 8).
    const view = fitView(scene.bounds, WIDTH, HEIGHT)
    pointer(svg, "pointerMove", WIDTH / 2 + (12 - view.centerX) * view.scale, HEIGHT / 2 - (8 - view.centerY) * view.scale)
    expect(readout()).toContain("bldg-a")
    expect(readout()).toContain("屏蔽间")
  })

  it("zooms about the point under the wheel, and pans when dragged", () => {
    const scene = sceneOf(null)
    const onViewChange = vi.fn()
    const onSelect = vi.fn()
    render(<Viewport2D scene={scene} selectedNodeId={null} onSelect={onSelect} onViewChange={onViewChange} />)
    const svg = screen.getByRole("application", { name: "场所平面图" })

    fireEvent.wheel(svg, { deltaY: -100, clientX: 530, clientY: 270 })
    const zoomed = onViewChange.mock.calls.at(-1)?.[0] as { centerX: number; centerY: number; scale: number } | undefined
    expect(zoomed?.scale).toBeCloseTo((720 / 40) * 1.25, 6)

    onViewChange.mockClear()
    pointer(svg, "pointerDown", 400, 300)
    pointer(svg, "pointerMove", 450, 320)
    pointer(svg, "pointerUp", 450, 320)

    // The place moves with the pointer: its centre goes 50 px left and 20 px up, in metres.
    const panned = onViewChange.mock.calls.at(-1)?.[0] as { centerX: number; centerY: number; scale: number }
    if (zoomed === undefined) {
      throw new Error("the wheel did not change the view")
    }
    expect(panned.scale).toBeCloseTo(zoomed.scale, 6)
    expect(panned.centerX).toBeCloseTo(zoomed.centerX - 50 / panned.scale, 6)
    expect(panned.centerY).toBeCloseTo(zoomed.centerY + 20 / panned.scale, 6)
    // A drag is not a click: nothing was picked.
    expect(onSelect).not.toHaveBeenCalled()
  })

  it("highlights the buildings that block the selected node's way and draws the ray through them", () => {
    render(<Viewport2D scene={sceneOf(OCCLUSION.fromWindow + 5, OCCLUSION.terminal)} selectedNodeId={OCCLUSION.terminal} onSelect={() => undefined} />)

    expect(document.querySelector('[data-obstacle-id="bldg-b"][data-highlighted="true"]')).not.toBeNull()
    expect(document.querySelector('[data-obstacle-id="bldg-a"][data-highlighted="true"]')).toBeNull()
    const ray = document.querySelector('[data-layer="rays"] [data-ray="ue-005>gnb-01"]')
    expect(ray).not.toBeNull()
    // The selected node is marked as selected, and so is the one it is served by.
    expect(document.querySelector('[data-node-id="ue-005"][data-selected="true"]')).not.toBeNull()
  })

  it("draws a station, the terminals it serves and their lines in one colour, and each station in a colour of its own", () => {
    const theme = chartThemeFor("light")
    render(<Viewport2D scene={sceneOf(0)} selectedNodeId={null} onSelect={() => undefined} />)
    /** The fill of the first shape that makes a node's mark. */
    const markOf = (id: string): string | null | undefined =>
      document.querySelector(`[data-layer="nodes"] [data-node-id="${id}"]`)?.querySelector("path, rect, circle")?.getAttribute("fill")

    // The first station's mark is a mast, filled in the palette's first colour; the second station wears the next.
    expect(markOf("gnb-01")).toBe(theme.palette[0])
    expect(markOf("gnb-02")).toBe(theme.palette[1])
    // Terminals are shared among the stations in turn: the first serves terminals 1 and 3, the second 2 and 4.
    expect(markOf("ue-001")).toBe(theme.palette[0])
    expect(markOf("ue-002")).toBe(theme.palette[1])
    expect(markOf("ue-003")).toBe(theme.palette[0])

    // The line from a terminal to its station is drawn in the station's colour too.
    expect(document.querySelector('[data-access-line="ue-001>gnb-01"]')?.getAttribute("stroke")).toBe(theme.palette[0])
    expect(document.querySelector('[data-access-line="ue-002>gnb-02"]')?.getAttribute("stroke")).toBe(theme.palette[1])
  })

  it("runs the traffic on a line towards the station when it is uplink and away from it when it is downlink, with as many dots as the rate", () => {
    const frame = playbackFrameFixture(0, shape)
    const scene = buildTwinScene({
      venue: venueFixture(),
      meta: playbackMetaFixture(shape),
      frame,
      selectedNodeId: null,
      linkTraffic: { "ue-001": { uplinkMbps: 0.5, downlinkMbps: 0 }, "ue-002": { uplinkMbps: 0, downlinkMbps: 3.5 } },
    })
    render(<Viewport2D scene={scene} selectedNodeId={null} onSelect={() => undefined} />)
    // What is drawn with a line: the line, and the group its dots are drawn in beside it.
    const drawnWith = (line: string): Element | null => document.querySelector(`[data-access-line="${line}"]`)?.parentElement ?? null
    const dotPaths = (line: string): (string | null)[] =>
      [...(drawnWith(line)?.querySelectorAll("animateMotion") ?? [])].map((motion) => motion.getAttribute("path"))
    const node = (id: string) => scene.nodes.find((candidate) => candidate.id === id)?.position
    if (node("ue-001") === undefined || node("ue-002") === undefined) {
      throw new Error("no terminals")
    }

    // Uplink, half a megabit a second: one dot, from the terminal to its station.
    const [uplink] = dotPaths("ue-001>gnb-01")
    expect(uplink?.startsWith(`M ${node("ue-001")![0]} ${node("ue-001")![1]} L ${node("gnb-01")![0]} ${node("gnb-01")![1]}`)).toBe(true)
    expect(dotPaths("ue-001>gnb-01")).toHaveLength(1)

    // Downlink, three and a half megabits a second: four dots, from the station to the terminal.
    const downlink = dotPaths("ue-002>gnb-02")
    expect(downlink).toHaveLength(4)
    for (const path of downlink) {
      expect(path?.startsWith(`M ${node("gnb-02")![0]} ${node("gnb-02")![1]} L ${node("ue-002")![0]} ${node("ue-002")![1]}`)).toBe(true)
    }
  })

  it("draws each dot of traffic in a group beside its line, where a browser paints it: a line is no container, and paints nothing put inside it", () => {
    render(<Viewport2D scene={sceneOf(0)} selectedNodeId={null} onSelect={() => undefined} />)
    const dots = [...document.querySelectorAll("[data-traffic-dot]")]
    expect(dots.length).toBeGreaterThan(0)
    for (const dot of dots) {
      expect(dot.parentElement?.tagName).toBe("g")
    }
    // Each line and its dots are drawn under one group, where the dots run along it.
    const lines = [...document.querySelectorAll("[data-access-line]")]
    expect(lines.length).toBeGreaterThan(0)
    for (const line of lines) {
      expect(line.tagName).toBe("line")
      expect(line.parentElement?.tagName).toBe("g")
    }
  })

  it("draws no dots on the lines when the traffic is stilled, as while a playback is paused, and keeps the lines themselves", () => {
    const frame = playbackFrameFixture(0, shape)
    const scene = buildTwinScene({ venue: venueFixture(), meta: playbackMetaFixture(shape), frame, selectedNodeId: null })

    const { unmount } = render(<Viewport2D scene={scene} selectedNodeId={null} onSelect={() => undefined} trafficFlowing={false} />)

    expect(document.querySelector("[data-traffic-dot]")).toBeNull()
    expect(document.querySelector("animateMotion")).toBeNull()
    // The lines are drawn as they were, in their stations' colours.
    expect(document.querySelectorAll('[data-layer="access-lines"] [data-access-line]')).toHaveLength(scene.accessLines.length)
    expect(scene.accessLines.some((line) => line.active)).toBe(true)

    unmount()
    render(<Viewport2D scene={scene} selectedNodeId={null} onSelect={() => undefined} />)

    // Unless a page stills the traffic, the dots run.
    expect(document.querySelector("[data-traffic-dot]")).not.toBeNull()
  })

  it("rings a terminal in the window it hands over in, and draws a station that is off as off", () => {
    render(<Viewport2D scene={sceneOf(HANDOVER.windowIndex, "ue-001")} selectedNodeId={"ue-001"} onSelect={() => undefined} />)

    expect(document.querySelector(`[data-layer="handover-pulses"] [data-handover-of="${HANDOVER.terminal}"]`)).not.toBeNull()
    expect(document.querySelector('[data-layer="handover-pulses"]')?.childElementCount).toBe(1)

    render(<Viewport2D scene={sceneOf(320)} selectedNodeId={null} onSelect={() => undefined} />)
    expect(document.querySelectorAll('[data-node-id="gnb-02"]')[1]?.getAttribute("data-online")).toBe("false")
  })

  it("draws a picture under the place when the venue has one on the console's own origin, and none from another site", () => {
    const scene = sceneOf(null)
    const { unmount } = render(<Viewport2D scene={scene} selectedNodeId={null} onSelect={() => undefined} basemapUri="/api/v1/twin/venues/lab-studio/basemap.png" />)

    expect(document.querySelector('[data-layer="basemap"] image')?.getAttribute("href")).toBe("/api/v1/twin/venues/lab-studio/basemap.png")
    unmount()

    render(<Viewport2D scene={scene} selectedNodeId={null} onSelect={() => undefined} basemapUri="https://cdn.example.com/lab.png" />)
    expect(document.querySelector('[data-layer="basemap"]')).toBeNull()
  })

  it("gives a later page a layer of its own in the place's metres, and tells it where the pointer is on the ground", () => {
    const onGroundPointer = vi.fn()
    const scene = sceneOf(null)
    render(
      <Viewport2D scene={scene} selectedNodeId={null} onSelect={() => undefined} onGroundPointer={onGroundPointer}>
        <rect data-later-page="coverage" x={0} y={0} width={10} height={10} />
      </Viewport2D>,
    )
    const svg = screen.getByRole("application", { name: "场所平面图" })

    const overlay = layer("overlay")
    expect(overlay.querySelector('[data-later-page="coverage"]')).not.toBeNull()
    // The layer sits inside the group that carries the view of the place, so it is drawn in the place's metres.
    expect(overlay.parentElement?.getAttribute("transform")).toContain(`scale(${720 / 40} ${-720 / 40})`)

    pointer(svg, "pointerMove", 400, 516)
    const pointed: GroundPointer | undefined = onGroundPointer.mock.calls.at(-1)?.[0]
    expect(pointed?.x).toBeCloseTo(20, 6)
    expect(pointed?.y).toBeCloseTo(0, 6)
    expect(pointed?.nodeId).toBeNull()
  })

  it("follows a node, keeping it at the centre of the view at a scale a person can read", () => {
    const scene = sceneOf(0)
    const onViewChange = vi.fn()
    render(
      <Viewport2D
        scene={scene}
        selectedNodeId={null}
        onSelect={() => undefined}
        onViewChange={onViewChange}
        followedNodeId="ue-002"
        cameraRequest={{ preset: "follow", serial: 1 }}
      />,
    )

    const followed = scene.nodes.find((node) => node.id === "ue-002")
    const view = onViewChange.mock.calls.at(-1)?.[0] as { centerX: number; centerY: number; scale: number }
    expect(view.centerX).toBeCloseTo(followed?.position[0] ?? NaN, 6)
    expect(view.centerY).toBeCloseTo(followed?.position[1] ?? NaN, 6)
    expect(view.scale).toBeGreaterThan(fitView(scene.bounds, WIDTH, HEIGHT).scale * 2)
  })

  it("takes a named view when the page asks for one: the whole place, or a corner of it", () => {
    const scene = sceneOf(null)
    const onViewChange = vi.fn()
    const { rerender } = render(
      <Viewport2D scene={scene} selectedNodeId={null} onSelect={() => undefined} onViewChange={onViewChange} cameraRequest={{ preset: "corner", serial: 1 }} />,
    )
    const fromCorner = onViewChange.mock.calls.at(-1)?.[0] as { scale: number }
    expect(fromCorner.scale).toBeCloseTo(fitView(scene.bounds, WIDTH, HEIGHT).scale * 2, 6)

    onViewChange.mockClear()
    rerender(
      <Viewport2D scene={scene} selectedNodeId={null} onSelect={() => undefined} onViewChange={onViewChange} cameraRequest={{ preset: "overview", serial: 2 }} />,
    )
    const overview = onViewChange.mock.calls.at(-1)?.[0] as { centerX: number; centerY: number; scale: number }
    expect(overview).toEqual(fitView(scene.bounds, WIDTH, HEIGHT))
  })

  it("takes a named view again when the place it shows changes, so that the whole place stays whole", () => {
    const first = sceneOf(null)
    const { rerender } = render(
      <Viewport2D scene={first} selectedNodeId={null} onSelect={() => undefined} cameraRequest={{ preset: "overview", serial: 1 }} />,
    )
    const transform = (): string => document.querySelector('[data-layer="viewport"]')?.getAttribute("transform") ?? ""
    const before = transform()

    // The place is read afterwards and is larger than its nodes alone made it: a corridor rather than a room.
    const corridor = { ...first, bounds: { minX: -600, maxX: 12_600, minY: -800, maxY: 800, minZ: 0, maxZ: 500 } }
    rerender(<Viewport2D scene={corridor} selectedNodeId={null} onSelect={() => undefined} cameraRequest={{ preset: "overview", serial: 1 }} />)

    expect(transform()).not.toBe(before)
    // Centred on the corridor, and drawn small enough for all of it: a metre is a twentieth of a pixel.
    expect(transform()).toContain("translate(-6000 0)")
    const metresToPixels = Number(/scale\(([-\d.e]+) /.exec(transform())?.[1])
    expect(metresToPixels).toBeCloseTo(720 / 13200, 12)
  })

  it("tells a page what is under the pointer, for a readout of its own", () => {
    const onHover = vi.fn()
    const scene = sceneOf(0)
    render(<Viewport2D scene={scene} selectedNodeId={null} onSelect={() => undefined} onHover={onHover} />)
    const [x, y] = pixelOf(scene, "ue-001")

    pointer(screen.getByRole("application", { name: "场所平面图" }), "pointerMove", x, y)

    const readout: HoverReadout | undefined = onHover.mock.calls.at(-1)?.[0]
    expect(readout?.nodeId).toBe("ue-001")
    expect(readout?.obstacleId).toBeNull()
  })
})
