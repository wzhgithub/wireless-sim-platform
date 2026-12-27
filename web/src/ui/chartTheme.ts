/**
 * What a chart is drawn with: the colours of the design system, named for a chart, in the scheme
 * the page is drawn in. A chart asks for them where it is built, so that it follows the scheme as
 * the rest of the page does.
 *
 * The theme holds no colour of its own. Every colour it names is a token of `tokens.css`, read as
 * text (`tokens.ts`) — the same file the stylesheet draws the page from — so a figure and a card
 * can never disagree. The chart's tokens are marked so that each reads as a mark on the surface a
 * chart draws on, 3 to 1 at the least, in both schemes.
 */

import { readTokens } from "./tokens"
import type { Tokens } from "./tokens"
import { useColorScheme } from "./theme"
import type { Scheme } from "./theme"

export interface ChartTheme {
  /** The scheme the page is drawn in. */
  readonly dark: boolean
  /** The ground a chart is drawn on: the card's. */
  readonly surface: string
  /** What the chart writes: the names of the axes and the legend. */
  readonly text: string
  /** What the chart writes that a reader need not read: the scale of an axis. */
  readonly mutedText: string
  /** The lines a chart is measured on. */
  readonly grid: string
  /** What a chart says of a point when the pointer is on it: the panel and its edge. */
  readonly tooltipBackground: string
  readonly tooltipBorder: string
  /**
   * A series of its own: one colour for each, in the order a chart takes them — blue, teal,
   * purple, orange, rose, and the quiet grey-blue of what is idle or of none of the others.
   */
  readonly palette: readonly [string, string, string, string, string, string]
  /** The colour that leads: the first of the palette. */
  readonly primary: string
  /** What went wrong: a mark of it, and the word of it. */
  readonly error: string
  readonly errorText: string
  /** What went right: a mark of it, and the word of it. */
  readonly success: string
  readonly successText: string
  /** What is still going. */
  readonly pending: string
}

/** The chart theme a scheme's tokens make. */
function themeFrom(scheme: Scheme, tokens: Tokens): ChartTheme {
  const colour = (name: string): string => {
    const value = tokens[name]
    if (value === undefined) {
      throw new Error(`the tokens do not name "${name}"`)
    }
    return value
  }
  return {
    dark: scheme === "dark",
    surface: colour("--chart-surface"),
    text: colour("--chart-text"),
    mutedText: colour("--chart-muted-text"),
    grid: colour("--chart-grid"),
    tooltipBackground: colour("--chart-tooltip"),
    tooltipBorder: colour("--chart-tooltip-border"),
    palette: [
      colour("--chart-1"),
      colour("--chart-2"),
      colour("--chart-3"),
      colour("--chart-4"),
      colour("--chart-5"),
      colour("--chart-6"),
    ],
    primary: colour("--chart-1"),
    error: colour("--chart-error"),
    errorText: colour("--chart-error-text"),
    success: colour("--chart-success"),
    successText: colour("--chart-success-text"),
    pending: colour("--chart-pending"),
  }
}

const byScheme: Partial<Record<Scheme, ChartTheme>> = {}

/** What a chart is drawn with in a scheme, from that scheme's tokens. */
export function chartThemeFor(scheme: Scheme): ChartTheme {
  const madeAlready = byScheme[scheme]
  if (madeAlready === undefined) {
    const made = themeFrom(scheme, readTokens(scheme))
    byScheme[scheme] = made
    return made
  }
  return madeAlready
}

/** What a chart is drawn with, in the scheme the page is drawn in now. */
export function useChartTheme(): ChartTheme {
  return chartThemeFor(useColorScheme())
}
