/**
 * What a chart is drawn with: the colours of the design system, named for a chart, in the scheme
 * the page is drawn in. A chart asks for them where it is built, so that it follows the scheme as
 * the rest of the page does.
 */

import { useColorScheme } from "./theme"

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
  /** A series of its own: one colour for each, in the order a chart takes them. */
  readonly palette: readonly [string, string, string, string, string, string]
  /** The colour that leads: the first of the palette, and a lighter step of it for a dark ground. */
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

const LIGHT: ChartTheme = {
  dark: false,
  surface: "#ffffff",
  text: "#3f3f46",
  mutedText: "#a1a1aa",
  grid: "#e4e4e7",
  tooltipBackground: "#ffffff",
  tooltipBorder: "#e4e4e7",
  palette: ["#4f46e5", "#0ea5e9", "#10b981", "#f59e0b", "#ec4899", "#8b5cf6"],
  primary: "#4f46e5",
  error: "#ef4444",
  errorText: "#b91c1c",
  success: "#10b981",
  successText: "#047857",
  pending: "#3b82f6",
}

const DARK: ChartTheme = {
  dark: true,
  surface: "#131316",
  text: "#d4d4d8",
  mutedText: "#71717a",
  grid: "#232329",
  tooltipBackground: "#1c1c20",
  tooltipBorder: "#3f3f46",
  palette: ["#818cf8", "#38bdf8", "#34d399", "#fbbf24", "#f472b6", "#a78bfa"],
  primary: "#818cf8",
  error: "#f87171",
  errorText: "#fca5a5",
  success: "#34d399",
  successText: "#6ee7b7",
  pending: "#60a5fa",
}

/** What a chart is drawn with, in the scheme the page is drawn in now. */
export function useChartTheme(): ChartTheme {
  return useColorScheme() === "dark" ? DARK : LIGHT
}
