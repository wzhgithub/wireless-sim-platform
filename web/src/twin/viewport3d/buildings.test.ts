import { Vector3 } from "three"
import { describe, expect, it } from "vitest"
import { playbackMetaFixture, venueFixture } from "../api/twinFixtures"
import { buildTwinScene } from "../shared/twinScene"
import type { SceneObstacle } from "../shared/twinScene"
import { bodyUnder, distanceThroughBox, firstBoxHit } from "./buildingHit"
import { buildBuildings, roofFurnitureOf } from "./buildings"

/** A building as a venue gives it. */
function box(id: string, x: number, y: number, width: number, depth: number, height: number, material = "concrete", yawDeg = 0): SceneObstacle {
  return { id, name: id, shape: "box", position: [x, y, 0], size: [width, depth, height], yawDeg, footprint: null, siteLocked: false, material }
}

describe("the buildings of the place, as the scene builds them", () => {
  it("cost as few drawings as the looks they were given, be there three or three hundred", () => {
    const few = buildBuildings([box("a", 0, 0, 10, 10, 20), box("b", 20, 0, 10, 10, 20), box("c", 40, 0, 10, 10, 20)])
    const many = buildBuildings(Array.from({ length: 312 }, (_, index) => box(`bldg-${index}`, (index % 20) * 30, Math.floor(index / 20) * 30, 18, 14, 12 + (index % 7) * 9)))

    expect(few.count).toBe(3)
    expect(many.count).toBe(312)
    expect(many.facades.length).toBeLessThanOrEqual(3)
    // Every roof and what stands on them are each one drawing.
    expect(many.roofs).not.toBeNull()
    expect(many.roofFurniture).not.toBeNull()
    expect(many.roofFurniture?.geometry.getAttribute("position").count).toBeGreaterThan(0)
  })

  it("drawn solid: no wall lets what stands behind it show through", () => {
    const built = buildBuildings([box("a", 0, 0, 10, 10, 20, "glass"), box("b", 20, 0, 10, 10, 20, "wood")])
    for (const mesh of [...built.facades, built.roofs!, built.roofFurniture!]) {
      expect(Array.isArray(mesh.material)).toBe(false)
      expect((mesh.material as { transparent: boolean }).transparent).toBe(false)
      expect((mesh.material as { opacity: number }).opacity).toBe(1)
    }
  })

  it("take the look of the material the venue names", () => {
    const built = buildBuildings([box("tower", 0, 0, 10, 10, 40, "glass"), box("shed", 20, 0, 10, 10, 4, "wood"), box("silo", 40, 0, 10, 10, 4, "metal")])
    expect(built.styleOf.get("tower")).toMatch(/^glass/)
    expect(built.styleOf.get("shed")).toBe("wood")
    expect(built.styleOf.get("silo")).toMatch(/^metal/)
    // One drawing for each look.
    expect(built.facades.map((mesh) => mesh.name)).toEqual(["walls-glass", "walls-wood", "walls-metal"])
  })

  it("read their facade in whole columns and whole floors: the picture of one tile as often as the wall has them", () => {
    const built = buildBuildings([box("a", 0, 0, 7.4, 7.4, 19)])
    const walls = built.facades[0]!
    const uv = walls.geometry.getAttribute("uv")
    // Four walls, each with four corners: along each, four columns; up it, five floors.
    const along = new Set<number>()
    const up = new Set<number>()
    for (let index = 0; index < uv.count; index += 1) {
      along.add(uv.getX(index))
      up.add(uv.getY(index))
    }
    expect([...along].sort()).toEqual([0, 4])
    expect([...up].sort()).toEqual([0, 5])
  })

  it("stand a pole that is a cylinder as one solid, not as a building with a facade", () => {
    const built = buildBuildings([{ ...box("pole", 0, 0, 0.4, 0.4, 3, "steel"), shape: "cylinder" }])
    expect(built.facades).toHaveLength(0)
    expect(built.solids).not.toBeNull()
  })

  it("carry plant on their roofs, by their own names, never at the edge and always in the same place", () => {
    const wide = box("wide", 0, 0, 30, 24, 20)
    const plant = roofFurnitureOf(wide)
    expect(plant.length).toBeGreaterThanOrEqual(1)
    expect(plant.length).toBeLessThanOrEqual(3)
    for (const item of plant) {
      const [x, , z] = item.at
      const [across, , along] = item.size
      expect(Math.abs(x) + across / 2).toBeLessThanOrEqual(15)
      expect(Math.abs(z) + along / 2).toBeLessThanOrEqual(12)
      expect(item.at[1] - item.size[1] / 2).toBeCloseTo(20)
    }
    expect(roofFurnitureOf(wide)).toEqual(plant)
    // A hut has none.
    expect(roofFurnitureOf(box("hut", 0, 0, 4, 4, 3))).toEqual([])
  })
})

describe("which body a line of sight meets", () => {
  const building = box("bldg-a", 12, 8, 8, 6, 3)

  it("is met at its near face and left at its far one", () => {
    // A ray from the west along the place's x: the building spans x 8–16 at y = 8.
    const at = distanceThroughBox(building, new Vector3(0, 1.5, -8), new Vector3(1, 0, 0))
    expect(at).toBeCloseTo(8, 6)
    // Above it, or beside it: not met.
    expect(distanceThroughBox(building, new Vector3(0, 5, -8), new Vector3(1, 0, 0))).toBeNull()
    expect(distanceThroughBox(building, new Vector3(0, 1.5, -20), new Vector3(1, 0, 0))).toBeNull()
    // From inside: met at once.
    expect(distanceThroughBox(building, new Vector3(12, 1.5, -8), new Vector3(1, 0, 0))).toBe(0)
  })

  it("is met where a turned building stands, as it is turned", () => {
    const turned = box("turned", 12, 8, 8, 2, 3, "concrete", 90)
    // Turned by a right angle, its long side now runs north–south: it spans x 11–13.
    expect(distanceThroughBox(turned, new Vector3(0, 1.5, -8), new Vector3(1, 0, 0))).toBeCloseTo(11, 6)
  })

  it("is the nearest of the bodies on the ray", () => {
    const scene = buildTwinScene({ venue: venueFixture(), meta: playbackMetaFixture(), frame: null, selectedNodeId: null })
    // From the west: the laboratory's first building (x 8–16) stands before its second (x 23–33).
    expect(firstBoxHit(scene.obstacles, new Vector3(0, 1.5, -8), new Vector3(1, 0, 0))).toBe("bldg-a")
    expect(firstBoxHit(scene.obstacles, new Vector3(0, 1.5, -15), new Vector3(1, 0, 0))).toBe("bldg-b")
    // From above, looking down at the pole: the pole.
    expect(firstBoxHit(scene.obstacles, new Vector3(4, 20, -20), new Vector3(0, -1, 0))).toBe("rru-pole")
    // Looking at the sky: nothing.
    expect(firstBoxHit(scene.obstacles, new Vector3(4, 1.5, -4), new Vector3(0, 1, 0))).toBeNull()
  })

  it("is the body a station's mast stands on, when one stands under it", () => {
    const scene = buildTwinScene({ venue: venueFixture(), meta: playbackMetaFixture(), frame: null, selectedNodeId: null })
    // On the roof of the first building, 3 m up: that building.
    expect(bodyUnder(scene.obstacles, new Vector3(12, 3, -8))?.id).toBe("bldg-a")
    // Above the second building's roof, 2 m up: that building, and not the first.
    expect(bodyUnder(scene.obstacles, new Vector3(28, 2, -15))?.id).toBe("bldg-b")
    // Over open ground: nothing holds it.
    expect(bodyUnder(scene.obstacles, new Vector3(30, 0.5, -30))).toBeNull()
  })
})
