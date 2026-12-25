import { describe, expect, it } from "vitest"
import { coverageFieldFixture } from "./workbenchFixtures"
import { calibratedValues, cellsOf, coverageColour, deltaColour, fieldAlongRoute, pointAlongRoute, routeLengths } from "./coverageMath"
import { kpiDeltas, kpisOfEstimate, kpisOfField, kpisOfFrame } from "./workbenchMetrics"
import { estimateFixture, workbenchFrame } from "./workbenchFixtures"

const theme = {
  dark: false,
  surface: "#ffffff",
  text: "#3f3f46",
  mutedText: "#71717a",
  grid: "#e4e4e7",
  tooltipBackground: "#ffffff",
  tooltipBorder: "#e4e4e7",
  palette: ["#4f46e5", "#0284c7", "#059669", "#d97706", "#db2777", "#7c3aed"] as const,
  primary: "#4f46e5",
  error: "#ef4444",
  errorText: "#b91c1c",
  success: "#10b981",
  successText: "#047857",
  pending: "#3b82f6",
}

const square = (walk: readonly (readonly [number, number])[]): (readonly [number, number, number])[] =>
  walk.map(([x, y]) => [x, y, 0])

describe("the colour of a reading", () => {
  it("grows from the surface to the full hue as a signal grows stronger", () => {
    const weak = coverageColour(-110, theme)
    const strong = coverageColour(-70, theme)
    const middle = coverageColour(-90, theme)
    expect(weak).not.toBe(strong)
    expect(middle).not.toBe(weak)
    expect(middle).not.toBe(strong)
    // A signal off either end of the scale is drawn at that end.
    expect(coverageColour(-130, theme)).toBe(weak)
    expect(coverageColour(-50, theme)).toBe(strong)
  })

  it("reads a loss and a gain as opposite hues, and no change as the surface", () => {
    expect(deltaColour(0, theme)).toBe(theme.surface)
    expect(deltaColour(3, theme)).not.toBe(deltaColour(-3, theme))
    expect(deltaColour(30, theme)).toBe(deltaColour(10, theme))
  })
})

describe("a field on the plan and along a route", () => {
  it("lays one cell for every point of the grid, from its minimum corner", () => {
    const field = coverageFieldFixture("f1")
    const cells = cellsOf(field, field.values)
    expect(cells).toHaveLength(41 * 25)
    expect(cells[0]).toMatchObject({ x: 0, y: 0, width: 1, height: 1 })
    expect(cells[41]).toMatchObject({ x: 0, y: 1 })
  })

  it("applies a fitted line as the gateway makes a corrected field", () => {
    const field = coverageFieldFixture("f1")
    const corrected = calibratedValues(field, { slope: 2, intercept_db: 1, sample_count: 3, field_id: "f1", r_squared: 1, mae_db: 0, rmse_db: 0, corrected_field_id: "f1-calibrated", confidence_level: "hybrid_calibrated" })
    const first = field.values[0]?.[0] ?? 0
    expect(corrected[0]?.[0]).toBeCloseTo(first * 2 + 1)
  })

  it("finds where a walk stands at a distance along its route, around a closed loop and to the end of an open one", () => {
    const loop = square([[0, 0], [10, 0], [10, 10], [0, 10]])
    expect(routeLengths(loop, true).total).toBe(40)
    expect(pointAlongRoute(loop, true, 5)).toEqual([5, 0, 0])
    expect(pointAlongRoute(loop, true, 45)).toEqual([5, 0, 0])
    expect(pointAlongRoute(loop, false, 500)).toEqual([0, 10, 0])
    expect(pointAlongRoute([], true, 5)).toBeNull()
  })

  it("reads the field at points spaced evenly along a route", () => {
    const field = coverageFieldFixture("f1")
    const line = square([[0, 6], [20, 6]])
    const samples = fieldAlongRoute(field, field.values, line, false, 5)
    expect(samples.map((sample) => sample.distanceM)).toEqual([0, 5, 10, 15, 20])
    // The fixture's field is strongest one metre from its first station, at (1, 6).
    expect(samples[0]?.valueDbm).toBeGreaterThan(samples[4]?.valueDbm ?? 0)
  })
})

describe("the numbers of the cards", () => {
  it("read a coverage field's coverage and its median", () => {
    const field = coverageFieldFixture("f1")
    const read = kpisOfField(field)
    expect(read.coverage).toBeGreaterThan(0.5)
    expect(read.coverage).toBeLessThanOrEqual(1)
    expect(read.medianDbm).not.toBeNull()
  })

  it("read an estimate and a window the same way", () => {
    const estimate = kpisOfEstimate(estimateFixture())
    expect(estimate).toEqual({ coverage: 1, meanRsrpDbm: -70, meanSinrDb: 10.5, throughputMbps: 3 })
    const frame = kpisOfFrame(workbenchFrame("", 0))
    expect(frame.meanRsrpDbm).toBeCloseTo(-82)
    expect(frame.coverage).toBe(1)
    // The two terminals' throughputs together: 2 Mbit/s and 1.5 Mbit/s.
    expect(frame.throughputMbps).toBeCloseTo(3.5)
  })

  it("tell how far each number moved from the baseline's, and nothing where either was not measured", () => {
    const now = { coverage: 0.9, meanRsrpDbm: -80, meanSinrDb: 8, throughputMbps: 3 }
    const was = { coverage: 1, meanRsrpDbm: null, meanSinrDb: 10, throughputMbps: 4 }
    expect(kpiDeltas(now, was)).toEqual({ coverage: expect.closeTo(-0.1), meanRsrpDbm: null, meanSinrDb: -2, throughputMbps: -1 })
  })
})

describe("a walk along a route that goes nowhere", () => {
  it("stands still rather than divide by a length of nothing, and leaves no reading out of place", () => {
    const nowhere = square([[3, 3], [3, 3]])
    expect(routeLengths(nowhere, true).total).toBe(0)
    expect(pointAlongRoute(nowhere, true, 5)).toEqual([3, 3, 0])
    expect(pointAlongRoute(nowhere, false, 5)).toEqual([3, 3, 0])
    const field = coverageFieldFixture("f1")
    const samples = fieldAlongRoute(field, field.values, nowhere, true, 4)
    expect(samples.map((sample) => sample.distanceM)).toEqual([0, 0, 0, 0])
    expect(samples.every((sample) => sample.valueDbm !== null && Number.isFinite(sample.valueDbm))).toBe(true)
  })
})
