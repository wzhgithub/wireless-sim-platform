/**
 * The rules the console's design system keeps, measured on its own tokens (src/ui/tokens.css, read
 * as the chart theme reads them): the light scheme is the root and the dark one a choice for a
 * screen; text keeps a contrast of 4.5 to 1 on every ground it is written on, in both schemes; a
 * mark keeps 3 to 1; and what a chart is drawn with is the tokens' own colour, never a colour of
 * the chart theme's own.
 */

import { describe, expect, it } from "vitest"
import { chartThemeFor } from "./chartTheme"
import chartThemeSource from "./chartTheme.ts?raw"
import { readTokens } from "./tokens"
import type { Tokens } from "./tokens"
import type { Scheme } from "./theme"
import tokensSource from "./tokens.css?raw"

/** The WCAG 2 contrast of two plain colours. */
function contrast(first: string, second: string): number {
  const luminanceOf = (colour: string): number => {
    expect(colour).toMatch(/^#[0-9a-f]{6}$/)
    const [r = 0, g = 0, b = 0] = [1, 3, 5].map((at) => Number.parseInt(colour.slice(at, at + 2), 16) / 255)
    const linear = [r, g, b].map((channel) => (channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4))
    return 0.2126 * linear[0]! + 0.7152 * linear[1]! + 0.0722 * linear[2]!
  }
  const lighter = Math.max(luminanceOf(first), luminanceOf(second))
  const darker = Math.min(luminanceOf(first), luminanceOf(second))
  return (lighter + 0.05) / (darker + 0.05)
}

const SCHEMES: readonly Scheme[] = ["light", "dark"]

/** The tints: a ground for a number or a state of one meaning, on which a word of that meaning is
 * written — and, on the sign-in page, the ink and the quiet ink too. Every pair is held to the
 * rule, whichever page draws it: a tint may not be lightened or darkened under a text it carries. */
const SOFT_TINTS: readonly string[] = ["--blue-soft", "--teal-soft", "--purple-soft", "--orange-soft", "--red-soft"]

/** What is written in each colour of the ink, and the grounds it is written on. */
const TEXT_ON_GROUNDS: Readonly<Record<string, readonly string[]>> = {
  "--foreground": ["--background", "--card", "--muted", "--accent", "--secondary", "--sidebar", ...SOFT_TINTS],
  "--muted-foreground": ["--background", "--card", "--muted", "--accent", "--secondary", "--sidebar", ...SOFT_TINTS],
  "--secondary-foreground": ["--secondary", "--card"],
  "--accent-foreground": ["--accent", "--card"],
  "--primary-foreground": ["--primary", "--primary-hover"],
  "--destructive-foreground": ["--destructive"],
  "--sidebar-foreground": ["--sidebar", "--sidebar-accent"],
  "--sidebar-accent-foreground": ["--sidebar-accent"],
  "--link": ["--card", "--background"],
  "--blue-text": ["--card", "--background", "--blue-soft"],
  "--teal-text": ["--card", "--background", "--teal-soft"],
  "--purple-text": ["--card", "--background", "--purple-soft"],
  "--orange-text": ["--card", "--background", "--orange-soft"],
  "--red-text": ["--card", "--background", "--red-soft"],
}

/** What stands as a mark — a line of a chart, a dot of a state, a border that means something —
 * and the grounds it stands on. */
const MARK_ON_GROUNDS: Readonly<Record<string, readonly string[]>> = {
  "--blue": ["--card", "--background", "--blue-soft"],
  "--teal": ["--card", "--background", "--teal-soft"],
  "--purple": ["--card", "--background", "--purple-soft"],
  "--orange": ["--card", "--background", "--orange-soft"],
  "--red": ["--card", "--background", "--red-soft"],
  "--ring": ["--card", "--background"],
  "--idle": ["--card"],
  "--chart-1": ["--chart-surface"],
  "--chart-2": ["--chart-surface"],
  "--chart-3": ["--chart-surface"],
  "--chart-4": ["--chart-surface"],
  "--chart-5": ["--chart-surface"],
  "--chart-6": ["--chart-surface"],
  "--chart-error": ["--chart-surface"],
  "--chart-success": ["--chart-surface"],
  "--chart-pending": ["--chart-surface"],
}

/** Every pair of a text and one of its grounds, with the ratio their tokens make. */
function textRatios(tokens: Tokens): readonly (readonly [string, string, number])[] {
  return Object.entries(TEXT_ON_GROUNDS).flatMap(([text, grounds]) =>
    grounds.map((ground) => [text, ground, contrast(tokens[text]!, tokens[ground]!)] as const),
  )
}

/** Every pair of a mark and one of its grounds, with the ratio their tokens make. */
function markRatios(tokens: Tokens): readonly (readonly [string, string, number])[] {
  return Object.entries(MARK_ON_GROUNDS).flatMap(([mark, grounds]) =>
    grounds.map((ground) => [mark, ground, contrast(tokens[mark]!, tokens[ground]!)] as const),
  )
}

describe("the console's tokens", () => {
  it("name the light scheme at the root, and the dark one as a choice for a screen alone", () => {
    const light = readTokens("light")
    const dark = readTokens("dark")

    // The dark scheme changes values; it never names a token the light scheme does not have, so
    // a part written against one scheme is written against both.
    expect(Object.keys(dark).sort()).toEqual(Object.keys(light).sort())
    expect(dark["--background"]).not.toBe(light["--background"])
    expect(dark["--foreground"]).not.toBe(light["--foreground"])

    // The dark values sit inside a rule for a screen, so a page on paper takes the light ones.
    expect(tokensSource.indexOf("@media screen")).toBeGreaterThanOrEqual(0)
    expect(tokensSource.indexOf("@media screen")).toBeLessThan(tokensSource.indexOf(".dark {"))
  })

  it.each(SCHEMES)("keep a contrast of 4.5 to 1 between text and its ground in the %s scheme", (scheme) => {
    const failing = textRatios(readTokens(scheme)).filter(([, , ratio]) => ratio < 4.5)
    expect(failing).toEqual([])
  })

  it.each(SCHEMES)("keep a contrast of 3 to 1 between a mark and its ground in the %s scheme", (scheme) => {
    const failing = markRatios(readTokens(scheme)).filter(([, , ratio]) => ratio < 3)
    expect(failing).toEqual([])
  })
})

describe("what a chart is drawn with", () => {
  it.each(SCHEMES)("is the tokens' own colour, in the %s scheme", (scheme) => {
    const tokens = readTokens(scheme)
    const chart = chartThemeFor(scheme)
    expect(chart.dark).toBe(scheme === "dark")
    expect(chart.surface).toBe(tokens["--chart-surface"])
    expect(chart.text).toBe(tokens["--chart-text"])
    expect(chart.mutedText).toBe(tokens["--chart-muted-text"])
    expect(chart.grid).toBe(tokens["--chart-grid"])
    expect(chart.tooltipBackground).toBe(tokens["--chart-tooltip"])
    expect(chart.tooltipBorder).toBe(tokens["--chart-tooltip-border"])
    expect(chart.palette).toEqual([
      tokens["--chart-1"],
      tokens["--chart-2"],
      tokens["--chart-3"],
      tokens["--chart-4"],
      tokens["--chart-5"],
      tokens["--chart-6"],
    ])
    expect(chart.primary).toBe(tokens["--chart-1"])
    expect(chart.error).toBe(tokens["--chart-error"])
    expect(chart.errorText).toBe(tokens["--chart-error-text"])
    expect(chart.success).toBe(tokens["--chart-success"])
    expect(chart.successText).toBe(tokens["--chart-success-text"])
    expect(chart.pending).toBe(tokens["--chart-pending"])
  })

  it("holds no colour of its own, so a figure and a card can never disagree", () => {
    // Every colour the theme names comes from the tokens; a colour written in the theme itself
    // would be a second source.
    expect(chartThemeSource).not.toMatch(/#[0-9a-fA-F]{3,8}\b/)
    expect(chartThemeSource).not.toMatch(/\brgba?\(/)
  })

  it("gives a series colours that each differ from the next, in both schemes", () => {
    for (const scheme of SCHEMES) {
      const palette = chartThemeFor(scheme).palette
      expect(new Set(palette).size).toBe(palette.length)
    }
  })
})
