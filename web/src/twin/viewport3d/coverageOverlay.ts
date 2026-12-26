/**
 * A coverage field laid over the ground of the place: the power a terminal would receive at each
 * point of a grid, the throughput it would be given, or the difference between a field and the
 * field it was set against. The 3D viewport lays it over the ground under everything that stands
 * on the place, and draws its legend beside the scene; the plan, when it stands in for the
 * scene, lays the same cells over the place in the same colours.
 *
 * The colours are the chart theme's and follow the console's rules, and are the plan's own: how
 * strong a signal is reads as one hue from light to full, a difference about a baseline as two
 * hues that read as opposite with a neutral middle. A page hands the viewport a field as the
 * gateway answered it, or the difference of two fields, and says nothing of how it is drawn.
 */

import type { ChartTheme } from "../../ui/chartTheme"
import type { CoverageDeltaResponseJson, CoverageFieldResponseJson } from "../api/types"
import { coverageColour, deltaColour } from "../workbench/coverageMath"

/** What a coverage field reads: the power received, the throughput given, or a difference against a baseline. */
export type CoverageScale = "rsrp" | "throughput" | "delta"

/** A coverage field to lay over the ground, as the viewport takes it. */
export interface CoverageOverlaySpec {
  readonly scale: CoverageScale
  /** The corner the grid starts from and the one it ends at, in the venue's metres: `[min_x, max_x, min_y, max_y]`. */
  readonly bounds: readonly [number, number, number, number]
  readonly stepM: number
  /** A row for every step in y from its minimum, a value in it for every step in x. */
  readonly values: ReadonlyArray<readonly number[]>
  /** The top of the scale of a throughput field, in Mbit/s; the other scales have ends of their own. */
  readonly mostMbps?: number
  /** Who computed the field, in a word or two, as the legend says beside it. */
  readonly source?: string
}

/** The top of the scale of a throughput field, in Mbit/s, where a page does not say. */
export const DEFAULT_MOST_MBPS = 100

/**
 * A field as the gateway answered it, as the viewport lays it over the ground. `values` are the
 * field's own, or a page's reading of them — a calibrated field's, for instance. A field whose
 * metric is a throughput is laid on the throughput scale, with `mostMbps` the top of it; any
 * other field is read as reference-signal power, which is what the gateway computes.
 */
export function coverageOfField(field: CoverageFieldResponseJson, values: ReadonlyArray<readonly number[]> = field.values, mostMbps?: number): CoverageOverlaySpec {
  const throughput = field.metric.toLowerCase().includes("throughput")
  return { scale: throughput ? "throughput" : "rsrp", bounds: field.grid.bounds_m, stepM: field.grid.step_m, values, source: field.source, ...(mostMbps === undefined ? {} : { mostMbps }) }
}

/** The difference between a field and the one it was set against, as the viewport lays it over the ground. */
export function coverageOfDelta(delta: CoverageDeltaResponseJson): CoverageOverlaySpec {
  return { scale: "delta", bounds: delta.grid.bounds_m, stepM: delta.grid.step_m, values: delta.delta_db }
}

/** The colour of one point of a field on its scale; null where the theme names no colour it can mix. */
export function coverageColourOf(scale: CoverageScale, value: number, theme: ChartTheme, mostMbps = DEFAULT_MOST_MBPS): string | null {
  if (scale === "delta") {
    return deltaColour(value, theme)
  }
  if (scale === "rsrp") {
    return coverageColour(value, theme)
  }
  // Throughput reads as one hue from light to full, over the scale a page gives it.
  const surface = rgbOf(theme.surface)
  const hue = rgbOf(theme.primary)
  if (surface === null || hue === null) {
    return null
  }
  const share = Math.min(1, Math.max(0, value / Math.max(mostMbps, 1e-9)))
  return `rgb(${surface.map((channel, index) => Math.round(channel + (hue[index]! - channel) * (0.12 + 0.88 * share))).join(", ")})`
}

/** A colour as CSS writes it (`#rrggbb` or `rgb(...)`) as its red, green and blue shares; null for any other writing. */
function rgbOf(colour: string): [number, number, number] | null {
  const hex = /^#([0-9a-f]{6})$/i.exec(colour.trim())
  if (hex !== null) {
    const value = Number.parseInt(hex[1]!, 16)
    return [(value >> 16) & 255, (value >> 8) & 255, value & 255]
  }
  const rgb = /^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)/i.exec(colour.trim())
  if (rgb !== null) {
    return [Number(rgb[1]), Number(rgb[2]), Number(rgb[3])]
  }
  return null
}

/** A colour's shares of red, green and blue, as a picture of a field holds them; black where the theme gave none. */
export function sharesOf(colour: string | null): readonly [number, number, number] {
  return rgbOf(colour ?? "") ?? [0, 0, 0]
}

/** One tick of a legend: where it stands along the bar, as a share from 0 to 1, what it reads, and a word where the scale has one. */
export interface LegendTick {
  readonly at: number
  readonly value: string
  readonly word?: string
}

/** The legend of a field's scale: what it measures and its ticks, in the words the console's legends use. */
export function coverageLegendOf(spec: CoverageOverlaySpec, mostMbps = spec.mostMbps ?? DEFAULT_MOST_MBPS): { readonly name: string; readonly ticks: readonly LegendTick[] } {
  switch (spec.scale) {
    case "delta":
      return {
        name: "覆盖差值色标（dB）",
        ticks: [
          { at: 0, word: "变差", value: "-10" },
          { at: 0.5, word: "持平", value: "0" },
          { at: 1, value: "+10", word: "变好" },
        ],
      }
    case "throughput":
      return {
        name: "吞吐量色标（Mbit/s）",
        ticks: [
          { at: 0, word: "低", value: "0" },
          { at: 0.5, value: String(mostMbps / 2) },
          { at: 1, value: String(mostMbps), word: "高" },
        ],
      }
    default:
      return {
        name: "RSRP 色标（dBm）",
        ticks: [
          { at: 0, word: "弱", value: "-110" },
          { at: 0.5, value: "-90" },
          { at: 1, value: "-70", word: "强" },
        ],
      }
  }
}

/** The cells of a field as the plan lays them over the place: one for every point, from the grid's minimum corner by its step. */
export function coverageCellsOf(spec: CoverageOverlaySpec): { readonly x: number; readonly y: number; readonly value: number }[] {
  const [minX, , minY] = spec.bounds
  const cells: { x: number; y: number; value: number }[] = []
  spec.values.forEach((row, rowIndex) => {
    row.forEach((value, columnIndex) => {
      cells.push({ x: minX + columnIndex * spec.stepM, y: minY + rowIndex * spec.stepM, value })
    })
  })
  return cells
}
