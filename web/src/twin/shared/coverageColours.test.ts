import { describe, expect, it } from "vitest"
import { coverageColour, deltaColour } from "./coverageColours"
import type { ChartTheme } from "../../ui/chartTheme"

const theme: ChartTheme = {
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

