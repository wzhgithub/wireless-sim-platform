import { describe, expect, it } from "vitest"
import type { TwinVenueSummaryJson } from "../api/types"
import { venueChoices } from "./VenueChoice"

const stored = (venueId: string, version: string): TwinVenueSummaryJson => ({
  venue_id: venueId,
  version,
  name: venueId,
  kind: "indoor_lab",
  sha256: "a".repeat(64),
  owner_user_id: null,
  created_at: "2026-12-25T08:00:00Z",
})

describe("the version a place is offered at", () => {
  it("is the newest the gateway stores for it, and not the one listed last", () => {
    // A store seeded before the laboratory's walks were marked keeps 1.0.0 beside 1.1.0; the
    // gateway lists a place's versions as text, where 1.10.0 would come before 1.9.0.
    const choices = venueChoices([stored("lab-studio", "1.9.0"), stored("lab-studio", "1.10.0"), stored("lab-studio", "1.0.0")])
    expect(choices.find((choice) => choice.venueId === "lab-studio")?.storedVersion).toBe("1.10.0")
  })

  it("is none where the gateway stores none of the place", () => {
    expect(venueChoices([]).find((choice) => choice.venueId === "lab-studio")?.storedVersion).toBeNull()
  })
})
