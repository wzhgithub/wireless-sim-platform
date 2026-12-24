/**
 * The contrast the charts pick their marks by: the two helpers
 * (`hexContrast`, `readableMarkColour`) turn the theme's colours into a mark
 * that reads on the surface the chart draws on. A known pair pins the ratio
 * down, and the fallbacks do what the charts rely on: a colour that is no
 * plain hex is not measured and keeps the theme's own order, and a mark no
 * candidate can make readable takes the theme's last candidate.
 */

import { describe, expect, it } from "vitest"
import { hexContrast, readableMarkColour, withAlpha } from "./EChartFigure"

describe("the contrast the charts pick their marks by", () => {
  it("answers the WCAG 2 ratio of two plain colours, either way round", () => {
    expect(hexContrast("#000000", "#ffffff")).toBe(21)
    expect(hexContrast("#ffffff", "#000000")).toBe(21)
    expect(hexContrast("#2563eb", "#ffffff")).toBeCloseTo(5.1686, 3)
    expect(hexContrast("#ffffff", "#2563eb")).toBeCloseTo(5.1686, 3)
    // The dark scheme's own case: the primary colour's plain step is too quiet
    // on the container's ground, its hover step reads.
    expect(hexContrast("#2257cb", "#141414")).toBeCloseTo(2.8894, 3)
    expect(hexContrast("#497ee0", "#141414")).toBeCloseTo(4.6881, 3)
    expect(hexContrast("#ff4d4f", "#ffffff")).toBeCloseTo(3.2677, 3)
    expect(hexContrast("#141414", "#141414")).toBe(1)
  })

  it("answers null for a colour that is no plain #rrggbb", () => {
    expect(hexContrast("rgba(255, 255, 255, 1)", "#ffffff")).toBeNull()
    expect(hexContrast("#fff", "#ffffff")).toBeNull()
    expect(hexContrast("#ffffff", "")).toBeNull()
  })

  it("keeps the theme's first candidate when it is no plain hex to measure", () => {
    // An rgba() theme colour is not measured, so it is not ranked against the
    // others either: the candidates arrive in the theme's own order, and the
    // first one stands.
    expect(readableMarkColour("#141414", ["rgba(255, 255, 255, 1)", "#497ee0"])).toBe(
      "rgba(255, 255, 255, 1)",
    )
  })

  it("takes the first candidate the surface lets read as a mark", () => {
    expect(readableMarkColour("#141414", ["#2257cb", "#497ee0"])).toBe("#497ee0")
    expect(readableMarkColour("#ffffff", ["#2563eb", "#4f8af7"])).toBe("#2563eb")
  })

  it("falls back to the theme's last candidate when none reads", () => {
    expect(readableMarkColour("#777777", ["#888888", "#666666"])).toBe("#666666")
  })
})

describe("the alpha a large mark's fill wears", () => {
  it("lays the alpha over a plain hex colour", () => {
    expect(withAlpha("#ef4444", 0.75)).toBe("rgba(239, 68, 68, 0.75)")
  })
  it("keeps a colour it cannot parse as it came, its own alpha intact", () => {
    expect(withAlpha("rgba(255, 255, 255, 1)", 0.5)).toBe("rgba(255, 255, 255, 1)")
    expect(withAlpha("#fff", 0.5)).toBe("#fff")
    expect(withAlpha("", 0.5)).toBe("")
  })
})
