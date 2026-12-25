import { describe, expect, it } from "vitest"
import { playbackMetaFixture, venueFixture } from "../api/twinFixtures"
import { buildTwinScene } from "../shared/twinScene"
import { pickNodeAt, pickObstacleAt } from "./hitTest"

const scene = buildTwinScene({ venue: venueFixture(), meta: playbackMetaFixture({ stationCount: 2, terminalCount: 4 }), frame: null, selectedNodeId: null })

describe("what a point of the place hits", () => {
  it("is the node nearest to it, when one is close enough", () => {
    const first = scene.nodes.find((node) => node.id === "ue-001")
    if (first === undefined) {
      throw new Error("no terminal")
    }

    expect(pickNodeAt(scene, [first.position[0] + 0.3, first.position[1]], 1)).toBe("ue-001")
    expect(pickNodeAt(scene, [first.position[0] + 50, first.position[1]], 1)).toBeNull()
  })

  it("is a building when the point is inside it", () => {
    expect(pickObstacleAt(scene, [12, 8])).toBe("bldg-a")
    expect(pickObstacleAt(scene, [20, 20])).toBeNull()
  })
})
