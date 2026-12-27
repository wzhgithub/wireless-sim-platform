/**
 * How a coverage field becomes a picture on the plan (features 22, 23 and 52): where its cells
 * lie, a field sampled along a route, and where a walk stands at a moment.
 *
 * The colour of a point is not decided here: it comes from `shared/coverageColours.ts`, which the
 * scene lays over the ground from as well, so that the plan and the scene give one point the same
 * colour.
 */

import type { BiasRegressionResponseJson, CoverageDeltaResponseJson, CoverageFieldResponseJson } from "../api/types"
import type { Vec3 } from "../api/types"
import { COVERAGE_RSRP_DBM } from "./workbenchMetrics"

/** One cell of a field as the plan draws it: where it lies and what it reads. */
export interface FieldCell {
  readonly x: number
  readonly y: number
  readonly width: number
  readonly height: number
  readonly value: number
}

/** A field as the cells of its grid: one for every point, laid from the grid's minimum corner by its step. */
export function cellsOf(field: CoverageFieldResponseJson | CoverageDeltaResponseJson, values: readonly (readonly number[])[]): FieldCell[] {
  const [minX, , minY] = field.grid.bounds_m
  const step = field.grid.step_m
  const cells: FieldCell[] = []
  values.forEach((row, rowIndex) => {
    row.forEach((value, columnIndex) => {
      cells.push({ x: minX + columnIndex * step, y: minY + rowIndex * step, width: step, height: step, value })
    })
  })
  return cells
}

/** The readings of a field with a fitted line applied, as the gateway makes a corrected field. */
export function calibratedValues(field: CoverageFieldResponseJson, fit: BiasRegressionResponseJson): number[][] {
  return field.values.map((row) => row.map((value) => fit.slope * value + fit.intercept_db))
}

/** A route walked from its first corner: each corner's distance from the start, and its whole length. */
export interface RouteLengths {
  readonly cumulative: readonly number[]
  /** The length of the whole route; a closed route's last corner is joined back to its first. */
  readonly total: number
}

/** How far along a route each corner lies, in metres. */
export function routeLengths(waypoints: readonly Vec3[], closedLoop: boolean): RouteLengths {
  const cumulative: number[] = [0]
  for (let index = 1; index < waypoints.length; index += 1) {
    const from = waypoints[index - 1]
    const to = waypoints[index]
    if (from === undefined || to === undefined) {
      continue
    }
    cumulative.push((cumulative[index - 1] ?? 0) + Math.hypot(to[0] - from[0], to[1] - from[1]))
  }
  const first = waypoints[0]
  const last = waypoints[waypoints.length - 1]
  const closing = closedLoop && first !== undefined && last !== undefined ? Math.hypot(first[0] - last[0], first[1] - last[1]) : 0
  return { cumulative, total: (cumulative[cumulative.length - 1] ?? 0) + closing }
}

/** The point of a route at a distance from its start, along its corners; a closed route wraps around. */
export function pointAlongRoute(waypoints: readonly Vec3[], closedLoop: boolean, distanceM: number): Vec3 | null {
  if (waypoints.length === 0) {
    return null
  }
  const { cumulative, total } = routeLengths(waypoints, closedLoop)
  if (total <= 0) {
    return waypoints[0] ?? null
  }
  const distance = closedLoop ? (((distanceM % total) + total) % total) : Math.min(Math.max(distanceM, 0), total)
  // A leg runs from one corner to the next; a closed route has one more, back to its first corner.
  const legs = waypoints.length - 1 + (closedLoop ? 1 : 0)
  for (let leg = 0; leg < legs; leg += 1) {
    const from = waypoints[leg]
    const closing = closedLoop && leg === waypoints.length - 1
    const to = closing ? waypoints[0] : waypoints[leg + 1]
    if (from === undefined || to === undefined) {
      break
    }
    const legStart = cumulative[leg] ?? 0
    const legEnd = closing ? total : (cumulative[leg + 1] ?? total)
    if (distance <= legEnd + 1e-9) {
      const length = legEnd - legStart
      const share = length > 0 ? (distance - legStart) / length : 0
      return [
        from[0] + (to[0] - from[0]) * share,
        from[1] + (to[1] - from[1]) * share,
        from[2] + (to[2] - from[2]) * share,
      ]
    }
  }
  return waypoints[waypoints.length - 1] ?? null
}

/** Where a route crosses a coverage grid: the field's value at each of `count` points spaced evenly along it. */
export function fieldAlongRoute(
  field: CoverageFieldResponseJson,
  values: readonly (readonly number[])[],
  waypoints: readonly Vec3[],
  closedLoop: boolean,
  count: number,
): { readonly distanceM: number; readonly valueDbm: number | null; readonly x: number; readonly y: number }[] {
  const { total } = routeLengths(waypoints, closedLoop)
  const [minX, , minY] = field.grid.bounds_m
  const step = field.grid.step_m
  return Array.from({ length: Math.max(0, count) }, (_, index) => {
    const distanceM = count <= 1 ? 0 : (total * index) / (count - 1)
    const point = pointAlongRoute(waypoints, closedLoop, distanceM)
    const x = point?.[0] ?? 0
    const y = point?.[1] ?? 0
    const column = Math.round((x - minX) / step)
    const row = Math.round((y - minY) / step)
    const value = values[row]?.[column]
    return { distanceM, valueDbm: typeof value === "number" && Number.isFinite(value) ? value : null, x, y }
  })
}

/** Whether a point of a field is covered, as the estimator decides it of a terminal. */
export const isCovered = (valueDbm: number): boolean => valueDbm >= COVERAGE_RSRP_DBM
