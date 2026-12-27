import { describe, expect, it } from "vitest"
import { GatewayClient } from "../../api/gatewayClient"
import { FakeGateway } from "../../testing/fakeGateway"
import type { ConstellationListJson, ConstellationSummaryJson } from "./types"
import {
  CONSTELLATIONS_PATH,
  MOST_POSITIONS_A_VIEW_ASKS_FOR,
  THE_STEPS_A_VIEW_ASKS_BY,
  chooseSpanS,
  chooseStepS,
  constellationViewPath,
  fetchConstellationList,
  fetchConstellationView,
} from "./api"
import { viewFixture } from "./fixtures"

const summaryOf = (satelliteCount: number, periodS: number): ConstellationSummaryJson => ({
  ref: "test@1.0.0",
  constellation_id: "test",
  version: "1.0.0",
  name: "测试星座",
  description: "",
  satellite_count: satelliteCount,
  shells: [
    {
      shell_id: "shell-1",
      altitude_km: 1200,
      inclination_deg: 0,
      plane_count: 1,
      satellites_per_plane: satelliteCount,
      satellite_count: satelliteCount,
      orbit_period_s: periodS,
    },
  ],
  feeder_stations: [],
})

describe("the span and the step a view asks for", () => {
  it("asks for one orbit of the lowest shell, and no more than twenty minutes", () => {
    expect(chooseSpanS(summaryOf(72, 6556))).toBe(1200)
    expect(chooseSpanS(summaryOf(10, 600))).toBe(600)
  })

  it("asks by the second for a constellation a browser takes in at that step", () => {
    const step = chooseStepS(summaryOf(72, 6556), 1200)

    expect(step).toBe(1)
    expect(72 * (1200 / step + 1)).toBeLessThanOrEqual(MOST_POSITIONS_A_VIEW_ASKS_FOR)
  })

  it("asks by a longer step for a constellation of thousands of satellites, so that the answer stays within what a view takes in", () => {
    const starlink = summaryOf(4408, 5730)

    const step = chooseStepS(starlink, 1200)

    expect(step).toBeGreaterThan(1)
    const samples = Math.floor(1200 / step) + 1
    expect(4408 * samples).toBeLessThanOrEqual(MOST_POSITIONS_A_VIEW_ASKS_FOR)
    // It is the least step of those a view asks by that fits: the one before it does not.
    expect(THE_STEPS_A_VIEW_ASKS_BY).toContain(step)
    const shorter = THE_STEPS_A_VIEW_ASKS_BY.filter((candidate) => candidate < step)
    expect(shorter.length).toBeGreaterThan(0)
    for (const candidate of shorter) {
      expect(4408 * (Math.floor(1200 / candidate) + 1)).toBeGreaterThan(MOST_POSITIONS_A_VIEW_ASKS_FOR)
    }
  })
})

describe("the door to the gateway's routes of the constellation", () => {
  it("reads the list of constellations and one view over a span, by paths of the console's own origin", async () => {
    const gateway = new FakeGateway()
    const list: ConstellationListJson = { constellations: [summaryOf(72, 6556)] }
    gateway.answer("GET", "/api/v1/constellations", () => ({ status: 200, body: list }))
    gateway.answer("GET", "/api/v1/constellations/test%401.0.0/view?from_s=0&to_s=1200&step_s=1", () => ({
      status: 200,
      body: viewFixture(),
    }))
    const client = new GatewayClient({ fetch: gateway.fetch })

    const listed = await fetchConstellationList(client)
    const view = await fetchConstellationView(client, "test@1.0.0", { fromS: 0, toS: 1200, stepS: 1 })

    expect(listed.constellations[0]?.ref).toBe("test@1.0.0")
    expect(view.satellites).toHaveLength(6)
    expect(gateway.requests.map((request) => request.path)).toEqual([
      "/api/v1/constellations",
      "/api/v1/constellations/test%401.0.0/view?from_s=0&to_s=1200&step_s=1",
    ])
  })

  it("names the route of a view so that a constellation is named as a run names it", () => {
    expect(CONSTELLATIONS_PATH).toBe("/api/v1/constellations")
    expect(constellationViewPath("leo-1200@1.0.0", { fromS: 30, toS: 90, stepS: 10 })).toBe(
      "/api/v1/constellations/leo-1200%401.0.0/view?from_s=30&to_s=90&step_s=10",
    )
  })
})
