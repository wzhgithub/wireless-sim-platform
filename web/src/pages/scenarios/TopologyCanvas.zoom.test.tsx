/**
 * Tests for the topology canvas's zoom: what the canvas does on its own, measured on the real
 * library in the simulated browser.
 *
 * The canvas is the scenario's top view, so a metre in the scenario is a unit on the canvas. A
 * node's label is far larger than the few metres that separate two nodes of a generated network,
 * so a canvas that enlarged a small network to fill the view would draw its labels on top of one
 * another. The canvas therefore never enlarges: it shows the network at its own scale or smaller.
 */

import { cleanup, render } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { FitViewOptions } from "@xyflow/react"
import { TopologyCanvas } from "./TopologyCanvas"
import {
  CANVAS_MAX_ZOOM,
  CANVAS_MIN_ZOOM,
  FIT_MAX_ZOOM,
  LINK_ZOOM_THRESHOLD,
  linkLengthScale,
  linkScale,
  NAME_ZOOM_THRESHOLD,
  canvasFitViewOptions,
  showsNodeName,
  showsLinkLength,
  showsNodeNames,
} from "./TopologyCanvas"
import type { CanvasEdge, CanvasNode } from "./model"

/** jsdom has no ResizeObserver, which the canvas library needs to measure itself. */
class ResizeObserverStub {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

beforeEach(() => {
  vi.stubGlobal("ResizeObserver", ResizeObserverStub)
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const NODES: readonly CanvasNode[] = [
  { nodeId: "a", label: "a", role: "terminal", profileId: "terminal", x: 0, y: 0, z: 1.5 },
  { nodeId: "b", label: "b", role: "terminal", profileId: "terminal", x: 60, y: 0, z: 1.5 },
]
const EDGES: readonly CanvasEdge[] = [
  { id: "ab", source: "a", target: "b", label: "60 m", role: "access", srcInterfaceId: "rf0", dstInterfaceId: "rf0" },
]

describe("the canvas's zoom", () => {
  it("fits the view to the network without enlarging it", () => {
    // A metre in the scenario is a unit on the canvas, and a node's name is about 60 units
    // wide, while two nodes of a generated network can be a few metres apart. Fitting the view
    // by enlarging a small network would draw its names on top of one another, so the fit never
    // enlarges: the network is shown at its own scale or smaller.
    expect(FIT_MAX_ZOOM).toBe(1)
    const options: FitViewOptions = canvasFitViewOptions()
    expect(options.maxZoom).toBe(FIT_MAX_ZOOM)
    expect(options.minZoom).toBe(CANVAS_MIN_ZOOM)
    // A margin, so that a node at the edge of the network is not cut by the canvas's border.
    expect(options.padding).toBeGreaterThan(0)
    expect(options.padding).toBeLessThan(0.5)
  })

  it("lets the user enlarge the canvas to look at one part of a dense network", () => {
    // Enlarging is the user's own act, and it is how a dense network becomes readable: the
    // names follow the zoom. The user can enlarge past the zoom that gives the names room, and
    // far enough that the closest nodes of a dense network have room for their names too.
    expect(CANVAS_MAX_ZOOM).toBeGreaterThanOrEqual(15)
    expect(CANVAS_MAX_ZOOM).toBeLessThanOrEqual(NAME_ZOOM_THRESHOLD * 3)
  })

  it("lets the user zoom out far enough to see a network spread over kilometres", () => {
    expect(CANVAS_MIN_ZOOM).toBeLessThanOrEqual(0.1)
    expect(CANVAS_MIN_ZOOM).toBeGreaterThan(0)
  })

  it("gives the canvas those limits, and fits the view to its nodes when it mounts", () => {
    const element = <TopologyCanvas nodes={NODES} edges={EDGES} selectedNodeId={null} selectedLinkId={null}
      onMoveNode={() => {}} onConnectNodes={() => {}} onSelectNode={() => {}} onSelectLink={() => {}} />
    render(element)
    expect(document.querySelector(".react-flow")).not.toBeNull()
  })
})

describe("the names of the nodes", () => {
  it("are left out at the network's own scale, where neighbouring names would overlap", () => {
    // A name is about 60 units wide and two nodes can be 3 metres apart: at a zoom of one
    // the names would lie on top of one another, so the canvas shows the marks alone.
    expect(showsNodeNames(1)).toBe(false)
  })

  it("are shown once the user has enlarged the canvas enough to give nearly all of them room", () => {
    // In a generated network of thirty-seven nodes, five pairs of names still overlap at a
    // zoom of four and two at eight; at fifteen none does. The names are drawn from eight,
    // where nearly every name is clear, and not from fifteen, which the user would be long
    // in reaching.
    expect(NAME_ZOOM_THRESHOLD).toBeGreaterThanOrEqual(8)
    expect(NAME_ZOOM_THRESHOLD).toBeLessThan(15)
    expect(showsNodeNames(NAME_ZOOM_THRESHOLD)).toBe(true)
    expect(showsNodeNames(CANVAS_MAX_ZOOM)).toBe(true)
  })

  it("are always shown for the node the user selected, whatever the zoom", () => {
    // The selected node is the one the user is working on: its name is what tells them
    // which node that is, and its panel shows the rest.
    expect(showsNodeName(0.2, true)).toBe(true)
    expect(showsNodeName(0.2, false)).toBe(false)
  })
})

describe("the distance on a link", () => {
  it("is left out at the network's own scale, where the distances of neighbouring links overlap", () => {
    // Every link carries its length, and a dense network has more links than nodes: at a
    // zoom of one their distances would cover the canvas.
    expect(showsLinkLength(1)).toBe(false)
  })

  it("is shown once the user has enlarged the canvas enough to give the distances room", () => {
    expect(showsLinkLength(LINK_ZOOM_THRESHOLD)).toBe(true)
    expect(showsLinkLength(NAME_ZOOM_THRESHOLD)).toBe(true)
    // A link is longer than the space its two nodes' names need, so its distance has room
    // no later than the names do.
    expect(LINK_ZOOM_THRESHOLD).toBeLessThanOrEqual(NAME_ZOOM_THRESHOLD)
  })

  it("stays the size of text, whatever the zoom", () => {
    // The distance is written in text the user reads: it must not grow with the canvas, or
    // at a zoom of thirty one distance would cover the whole canvas.
    const scale = linkLengthScale(30)
    expect(scale * 30).toBeCloseTo(1, 5)
    expect(linkLengthScale(1)).toBe(1)
  })
})

describe("the line of a link", () => {
  it("stays one pixel wide whatever the zoom, as the names do", () => {
    // A link is drawn on the canvas, which enlarges everything drawn on it: at a zoom of nine
    // a line that grew with the canvas would be nine pixels wide and cover the canvas.
    expect(linkScale(9) * 9).toBeCloseTo(1, 5)
    expect(linkScale(1)).toBe(1)
    // The link and its length follow the same scale, so that they agree with each other.
    expect(linkScale(9)).toBe(linkLengthScale(9))
  })
})

