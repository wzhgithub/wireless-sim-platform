import { InstancedMesh, Vector3 } from "three"
import { afterEach, describe, expect, it, vi } from "vitest"
import { BodyLayer } from "./bodies"
import type { BodyKind } from "./bodies"

/** The one drawing a kind of body is drawn with. */
function drawingOf(layer: BodyLayer, kind: BodyKind): InstancedMesh {
  const mesh = layer.group.getObjectByName(`bodies-${kind}`)
  if (!(mesh instanceof InstancedMesh)) {
    throw new Error(`no drawing for a ${kind}`)
  }
  return mesh
}

/** How many corners a body's drawing has: a box has twenty-four, a figure of several solids far more. */
const cornersOf = (layer: BodyLayer, kind: BodyKind): number => drawingOf(layer, kind).geometry.attributes["position"]?.count ?? 0

afterEach(() => {
  vi.restoreAllMocks()
})

describe("a body under a mark near the camera", () => {
  it("gives a pedestrian a figure — legs, a torso, a head and an arm with a phone — and not one box", () => {
    const layer = new BodyLayer()
    // A box has 24 corners; the figure's seven solids have several times as many.
    expect(cornersOf(layer, "pedestrian")).toBeGreaterThan(24 * 4)
    // The other kinds are figures of several solids too.
    for (const kind of ["vehicle", "camera", "drone", "robot_dog"] as const) {
      expect(cornersOf(layer, kind)).toBeGreaterThan(24)
    }
    layer.dispose()
  })

  it("is built without an error from the graphics library, which refuses to merge solids of two kinds", () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => undefined)

    const layer = new BodyLayer()
    layer.set([{ id: "ue-1", kind: "pedestrian", at: new Vector3(0, 0, 0), colour: "#4477aa", headingDeg: 0 }], new Vector3(0, 0, 0), 120)

    expect(errors).not.toHaveBeenCalled()
    expect(drawingOf(layer, "pedestrian").count).toBe(1)
    layer.dispose()
  })
})
