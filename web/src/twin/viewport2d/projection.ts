/**
 * How a place in metres becomes a picture in pixels, and back. A view of the place is where its
 * centre lies, and how many pixels one metre takes. Nothing here knows the page: the functions
 * answer a new view for a question asked of an old one, so that panning and zooming are pure
 * arithmetic a test can check.
 */

import type { SceneBounds } from "../shared/twinScene"

/** A view of the place: which point of it is at the centre of the viewport, and the pixels a metre takes. */
export interface PlanView {
  readonly centerX: number
  readonly centerY: number
  readonly scale: number
}

/** The share of the viewport a place fills when it is fitted into it. */
const FILL = 0.9

/** A metre never takes less, nor more, than this many pixels: a view always shows something. */
const LEAST_SCALE = 0.05
const MOST_SCALE = 5000

const clampScale = (scale: number): number => Math.min(MOST_SCALE, Math.max(LEAST_SCALE, scale))

/** The view that shows the whole place, as large as the viewport lets it. */
export function fitView(bounds: SceneBounds, width: number, height: number): PlanView {
  const extentX = Math.max(bounds.maxX - bounds.minX, 1e-9)
  const extentY = Math.max(bounds.maxY - bounds.minY, 1e-9)
  const scale = clampScale(
    Math.min((Math.max(width, 1) * FILL) / extentX, (Math.max(height, 1) * FILL) / extentY),
  )
  return { centerX: (bounds.minX + bounds.maxX) / 2, centerY: (bounds.minY + bounds.maxY) / 2, scale }
}

/** The pixel a point of the place is drawn at. North is up: a larger y is nearer the top. */
export function venueToScreen(
  view: PlanView,
  x: number,
  y: number,
  width: number,
  height: number,
): readonly [number, number] {
  return [width / 2 + (x - view.centerX) * view.scale, height / 2 - (y - view.centerY) * view.scale]
}

/** The point of the place a pixel of the viewport shows. */
export function screenToVenue(
  view: PlanView,
  px: number,
  py: number,
  width: number,
  height: number,
): readonly [number, number] {
  return [view.centerX + (px - width / 2) / view.scale, view.centerY - (py - height / 2) / view.scale]
}

/** The view after zooming by `factor` about one pixel: the point of the place under it stays there. */
export function zoomAt(view: PlanView, factor: number, px: number, py: number, width: number, height: number): PlanView {
  const scale = clampScale(view.scale * factor)
  const [x, y] = screenToVenue(view, px, py, width, height)
  return {
    centerX: x - (px - width / 2) / scale,
    centerY: y + (py - height / 2) / scale,
    scale,
  }
}

/** The view moved so that its centre lies `dx` pixels right and `dy` pixels down from where it was. */
export function panBy(view: PlanView, dx: number, dy: number): PlanView {
  return { centerX: view.centerX - dx / view.scale, centerY: view.centerY + dy / view.scale, scale: view.scale }
}

/** The view centred on a point of the place, at the scale given. */
export function centredOn(view: PlanView, x: number, y: number, scale: number = view.scale): PlanView {
  return { centerX: x, centerY: y, scale: clampScale(scale) }
}
