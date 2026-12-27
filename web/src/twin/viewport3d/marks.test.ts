import { Vector3 } from "three"
import type { BufferAttribute } from "three"
import { describe, expect, it } from "vitest"
import { TrafficLayer } from "./marks"

describe("the dots of traffic on the lines", () => {
  it("are written into the same buffers from one frame to the next, so that a running scene allocates none", () => {
    const layer = new TrafficLayer(null)
    const white = { r: 1, g: 1, b: 1 }
    layer.set([new Vector3(0, 0, 0), new Vector3(1, 1, 1)], [white, white])
    const positions = layer.geometry.getAttribute("position") as BufferAttribute
    const colours = layer.geometry.getAttribute("color") as BufferAttribute
    const version = positions.version

    // The frame after has the dots elsewhere; more of them fit without a new buffer.
    layer.set([new Vector3(2, 2, 2), new Vector3(3, 3, 3), new Vector3(4, 4, 4)], [white, white, white])

    expect(layer.geometry.getAttribute("position")).toBe(positions)
    expect(layer.geometry.getAttribute("color")).toBe(colours)
    // The same buffers, marked as changed for the graphics card.
    expect(positions.version).toBeGreaterThan(version)
    expect(colours.version).toBeGreaterThan(0)
    expect(layer.geometry.drawRange.count).toBe(3)
    expect(Array.from(positions.array.slice(0, 9))).toEqual([2, 2, 2, 3, 3, 3, 4, 4, 4])
    layer.dispose()
  })

  it("draw no dot where none is given, after some were", () => {
    const layer = new TrafficLayer(null)
    layer.set([new Vector3(0, 0, 0)], [{ r: 1, g: 0, b: 0 }])

    layer.set([], [])

    expect(layer.geometry.drawRange.count).toBe(0)
    layer.dispose()
  })
})
