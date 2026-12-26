import { describe, expect, it } from "vitest"
import { placeBetween } from "./scale"

/**
 * Where a reading lies between the lowest and the highest one a chart draws. The readings are the
 * platform's and may be as far apart as numbers can be; a chart must still place them at points
 * that are numbers.
 */

describe("where a reading lies on a chart's scale", () => {
  it("is its share of the way from the lowest reading to the highest", () => {
    expect(placeBetween(5, 0, 10)).toBe(0.5)
    expect(placeBetween(0, 0, 10)).toBe(0)
    expect(placeBetween(10, 0, 10)).toBe(1)
    expect(placeBetween(2, -2, 2)).toBe(1)
  })

  it("is placed where the readings are as large or as far apart as numbers can be", () => {
    expect(placeBetween(1e308, -1e308, 1e308)).toBe(1)
    expect(placeBetween(-1e308, -1e308, 1e308)).toBe(0)
    expect(placeBetween(0, -1e308, 1e308)).toBeCloseTo(0.5)
    expect(placeBetween(1e308, 0, 1e308)).toBe(1)
    expect(placeBetween(-5e307, -1e308, 0)).toBeCloseTo(0.5)
  })

  it("is the middle where every reading is the same", () => {
    expect(placeBetween(3, 3, 3)).toBe(0.5)
    expect(placeBetween(0, 0, 0)).toBe(0.5)
  })

  it("is nowhere at all where a reading or an end of the scale is not a finite number", () => {
    expect(placeBetween(Infinity, 0, 1)).toBeNull()
    expect(placeBetween(NaN, 0, 1)).toBeNull()
    expect(placeBetween(0, -Infinity, 1)).toBeNull()
    expect(placeBetween(0, 0, Infinity)).toBeNull()
  })
})
