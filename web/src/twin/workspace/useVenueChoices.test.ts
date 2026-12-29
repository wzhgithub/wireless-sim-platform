import { describe, expect, it } from "vitest"
import type { TwinVenueSummaryJson } from "../api/types"
import { venueChoices } from "../architecture/VenueChoice"
import { SHIPPED_VENUES } from "../architecture/shippedVenues"
import type { VenueChoice } from "../architecture/VenueChoice"
import { DEFAULT_HOME_VENUE_ID, FEATURED_VENUE_IDS, offeredPlaces } from "./useVenueChoices"

/** What the gateway lists for each place: its version 1.0.0, and who owns it. */
const storedOf = (venueIds: readonly string[], ownerUserId: string | null = null): TwinVenueSummaryJson[] =>
  venueIds.map((venueId) => {
    const shipped = SHIPPED_VENUES.find((venue) => venue.venueId === venueId)
    return {
      venue_id: venueId,
      version: "1.0.0",
      name: shipped?.name ?? `我的 ${venueId}`,
      kind: shipped?.kind ?? "factory",
      sha256: "d".repeat(64),
      owner_user_id: ownerUserId,
      created_at: "2026-12-29T08:00:00Z",
    }
  })

const idsOf = (places: readonly VenueChoice[]): string[] => places.map((place) => place.venueId)

describe("the places offered in the bar above the scene", () => {
  it("are the two places the owner kept of the platform's own, the walking campus first and the Binjiang park second", () => {
    expect(FEATURED_VENUE_IDS).toEqual(["campus-walk", "campus-binjiang"])
    expect(DEFAULT_HOME_VENUE_ID).toBe("campus-walk")
    // Both are places the platform ships, so what each holds is still read from the shipped list.
    for (const venueId of FEATURED_VENUE_IDS) {
      expect(SHIPPED_VENUES.some((venue) => venue.venueId === venueId)).toBe(true)
    }

    const offered = offeredPlaces(venueChoices(storedOf(SHIPPED_VENUES.map((venue) => venue.venueId))), null)
    expect(idsOf(offered)).toEqual(["campus-walk", "campus-binjiang"])
    expect(offered.map((place) => place.name)).toEqual(["步行园区", "滨江科创园"])
    // The platform's other places are still shipped: they are only not offered here.
    expect(SHIPPED_VENUES.map((venue) => venue.venueId)).toEqual(["campus-binjiang", "lab-studio", "campus-small", "campus-walk", "factory-demo", "high-speed-hetero"])
  })

  it("stand when the gateway cannot be reached, read from what the console knows of the platform's own places", () => {
    const offered = offeredPlaces(venueChoices([]), null)
    expect(idsOf(offered)).toEqual(["campus-walk", "campus-binjiang"])
    expect(offered.every((place) => place.storedVersion === null && place.own === false)).toBe(true)
  })

  it("list the venues of the signed-in user's own after the platform's, in the order the gateway lists them", () => {
    const stored = [...storedOf(["my-rooftop"], "usr-researcher"), ...storedOf(SHIPPED_VENUES.map((venue) => venue.venueId)), ...storedOf(["my-corridor"], "usr-researcher")]
    const offered = offeredPlaces(venueChoices(stored), null)
    expect(idsOf(offered)).toEqual(["campus-walk", "campus-binjiang", "my-rooftop", "my-corridor"])
    expect(offered.slice(2).map((place) => [place.name, place.own, place.storedVersion])).toEqual([
      ["我的 my-rooftop", true, "1.0.0"],
      ["我的 my-corridor", true, "1.0.0"],
    ])
  })

  it("keep the place the address names among those offered, named as the gateway stores it, wherever it comes from", () => {
    const stored = [...storedOf(SHIPPED_VENUES.map((venue) => venue.venueId)), ...storedOf(["my-rooftop"], "usr-researcher")]
    stored[1] = { ...stored[1]!, version: "1.1.0", name: "实验室（改）" }
    const offered = offeredPlaces(venueChoices(stored), "lab-studio")

    // The place the address names stands among the choices, so that the bar shows where it is by name...
    expect(idsOf(offered)).toEqual(["campus-walk", "campus-binjiang", "my-rooftop", "lab-studio"])
    expect(offered.at(-1)).toMatchObject({ venueId: "lab-studio", name: "实验室（改）", storedVersion: "1.1.0", own: false })
    // ...and the two kept places still come first, whoever asked for them.
    expect(idsOf(offeredPlaces(venueChoices(stored), "campus-walk"))).toEqual(["campus-walk", "campus-binjiang", "my-rooftop"])
    expect(idsOf(offeredPlaces(venueChoices(stored), "my-rooftop"))).toEqual(["campus-walk", "campus-binjiang", "my-rooftop"])
  })

  it("offer a place the address names that nobody stores once only: as the choice the bar falls back on", () => {
    const offered = offeredPlaces(venueChoices(storedOf([])), "no-such-place")
    expect(idsOf(offered)).toEqual(["campus-walk", "campus-binjiang"])
    expect(offered.find((place) => place.venueId === "no-such-place")).toBeUndefined()
  })

  it("offer the corridor of the high-speed preset when the address names it, as a place the bar can show", () => {
    const offered = offeredPlaces(venueChoices(storedOf(SHIPPED_VENUES.map((venue) => venue.venueId))), "high-speed-hetero")
    expect(idsOf(offered)).toEqual(["campus-walk", "campus-binjiang", "high-speed-hetero"])
  })
})
