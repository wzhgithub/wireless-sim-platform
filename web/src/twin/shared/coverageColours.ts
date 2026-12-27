/**
 * The two colours of a coverage field, shared by the plan and the scene (ADR-0014, "a coverage
 * field can be laid over the scene with its legend, in the same colours as the plan").
 *
 * The scales follow the rules every chart of the console keeps. How strong a signal is, is one
 * hue from light to full, never a rainbow; a difference about a baseline is two hues that read as
 * opposite with a neutral middle. The colours are the chart theme's, so that a field reads the
 * same in the dark scheme as in the light one.
 *
 * Nothing else belongs here. The plan's own arithmetic on a field — its cells, a route walked
 * through it, a fitted line — stays in the workbench (`workbench/coverageMath.ts`), and how the
 * scene lays a field over the ground stays in the viewport (`viewport3d/coverageOverlay.ts`);
 * both take the colour of a point from this one module, so the plan and the scene cannot drift
 * apart.
 */

import type { ChartTheme } from "../../ui/chartTheme"

/** Where the scale of a reference-signal field begins and ends, in dBm: the legend's own ends. */
export const RSRP_SCALE_DBM: readonly [number, number] = [-110, -70]
/** Where the scale of a difference about a baseline ends, in dB on either side of zero. */
export const DELTA_SCALE_DB = 10

/** A colour written as its red, green and blue shares. */
type Rgb = readonly [number, number, number]

/** A colour as CSS writes it (`#rrggbb` or `rgb(...)`) as its shares; null for any other writing. */
export function rgbOf(colour: string): Rgb | null {
  const hex = /^#([0-9a-f]{6})$/i.exec(colour.trim())
  if (hex !== null) {
    const value = Number.parseInt(hex[1] ?? "0", 16)
    return [(value >> 16) & 255, (value >> 8) & 255, value & 255]
  }
  const rgb = /^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)/i.exec(colour.trim())
  if (rgb !== null) {
    return [Number(rgb[1]), Number(rgb[2]), Number(rgb[3])]
  }
  return null
}

/** Where `value` stands from `low` to `high`, kept between nothing and all of it. */
export function shareBetween(value: number, low: number, high: number): number {
  if (!Number.isFinite(value) || high <= low) {
    return 0
  }
  return Math.min(1, Math.max(0, (value - low) / (high - low)))
}

/** `from` mixed into `to` by `share`: nothing of `to` at 0, all of it at 1. */
function mix(from: Rgb, to: Rgb, share: number): string {
  const blended = to.map((channel, index) => Math.round((from[index] ?? 0) + (channel - (from[index] ?? 0)) * share))
  return `rgb(${blended[0]}, ${blended[1]}, ${blended[2]})`
}

/**
 * The colour of one point of a reference-signal field: the theme's leading hue, light where the
 * signal is weak and full where it is strong. A point weaker than the scale says is drawn at the
 * scale's weakest, never as nothing — a weak signal is a reading, not the absence of one.
 */
export function coverageColour(valueDbm: number, theme: ChartTheme): string | null {
  const surface = rgbOf(theme.surface)
  const hue = rgbOf(theme.primary)
  if (surface === null || hue === null) {
    return null
  }
  return mix(surface, hue, 0.12 + 0.88 * shareBetween(valueDbm, RSRP_SCALE_DBM[0], RSRP_SCALE_DBM[1]))
}

/**
 * The colour of one point of a difference about a baseline: the theme's warm colour where the
 * field grew weaker, its cool one where it grew stronger, and the surface where it did not move.
 */
export function deltaColour(deltaDb: number, theme: ChartTheme): string | null {
  const surface = rgbOf(theme.surface)
  const weaker = rgbOf(theme.error)
  const stronger = rgbOf(theme.palette[1])
  if (surface === null || weaker === null || stronger === null) {
    return null
  }
  const share = shareBetween(Math.abs(deltaDb), 0, DELTA_SCALE_DB)
  if (share === 0 || deltaDb === 0) {
    return theme.surface
  }
  return mix(surface, deltaDb < 0 ? weaker : stronger, 0.15 + 0.85 * share)
}
