import { describe, expect, it } from "vitest"
import { HIGH_SPEED_PRESET_ID, SHIPPED_VENUE_IDS, SHIPPED_VENUES, venueKindLabel } from "./shippedVenues"
import { TWIN_WORKBENCH_PATH } from "./twinRoutes"

describe("the places the console lists as shipped", () => {
  it("are six: the five venues of the Digital Twin, in the owner's order, and the corridor last", () => {
    expect([...SHIPPED_VENUE_IDS]).toEqual([
      "campus-binjiang",
      "lab-studio",
      "campus-small",
      "campus-walk",
      "factory-demo",
      HIGH_SPEED_PRESET_ID,
    ])
    // The list and the ids name the same places in the same order, each once.
    expect(SHIPPED_VENUES.map((venue) => venue.venueId)).toEqual([...SHIPPED_VENUE_IDS])
    expect(new Set(SHIPPED_VENUE_IDS).size).toBe(SHIPPED_VENUES.length)
    expect(SHIPPED_VENUES.filter((venue) => venue.preset).map((venue) => venue.venueId)).toEqual([HIGH_SPEED_PRESET_ID])
  })

  it("list the walking campus of the reference page 课题四 with what its venue holds", () => {
    const walk = SHIPPED_VENUES.find((venue) => venue.venueId === "campus-walk")

    // Counted from what `presets_examples/venues/campus_walk.py` puts in the venue: thirteen
    // campus buildings, the central one and thirty of the ring, on bounds of 384 m by 384 m, and
    // the pedestrian's one route.
    expect(walk?.name).toBe("步行园区")
    expect(walk?.kind).toBe("campus_3d")
    expect(walk?.holds).toBe("384 m × 384 m 的步行园区 · 44 栋建筑 · 1 条步行路线")
    expect(walk?.preset).toBe(false)
    expect(venueKindLabel(walk!.kind)).toBe("三维园区")
  })

  it("give every shipped venue a way into its workbench of its own", () => {
    for (const venue of SHIPPED_VENUES) {
      if (venue.preset) {
        continue
      }
      expect(venue.wayIn.path).toContain(TWIN_WORKBENCH_PATH)
      expect(venue.wayIn.path).toContain(`venue=${venue.venueId}`)
      expect(venue.wayIn.label).toMatch(/工作台$/)
    }
    const walk = SHIPPED_VENUES.find((venue) => venue.venueId === "campus-walk")
    expect(walk?.wayIn.label).toBe("打开步行园区工作台")
  })
})
