/**
 * The marks of the Constellation View: what a satellite, a Feeder Station and the park look like.
 *
 * A kind of mark has a shape of its own — a satellite a disc, a station a square and the park a
 * diamond — so that the kinds are told apart without their colours, by a person who does not see
 * the colours apart and on a screen that prints in grey. Each is drawn onto a canvas by the
 * console's own script when the view is made; nothing is loaded for it. A ring in the colour of
 * the page's background sets each mark off from whatever it is drawn over.
 *
 * The marks are points of a fixed size in pixels of the page, so that a satellite stays as visible
 * from beyond the highest orbit as from the region of the park. WebGL reads a point's width in
 * device pixels, and Three.js multiplies a material's size by the renderer's pixel ratio before it
 * gives the size to the graphics card (`refreshUniformsPoints`), so a mark is as wide on the page
 * on a screen of several device pixels to one as on any other, and nothing here knows the ratio.
 */

import { CanvasTexture, SRGBColorSpace } from "three"
import type { Color, Texture } from "three"

/** What a mark stands for. */
export type MarkKind = "satellite" | "station" | "park"

/** The shapes the marks are drawn in: one to a kind. */
export type MarkShape = "circle" | "square" | "diamond"

/** The shape of each kind of mark. */
export const MARK_SHAPES: Readonly<Record<MarkKind, MarkShape>> = {
  satellite: "circle",
  station: "square",
  park: "diamond",
}

/** The size of each kind of mark, in pixels of the page, at every distance. */
export const MARK_SIZES_PX: Readonly<Record<MarkKind, number>> = {
  satellite: 6,
  station: 10,
  park: 12,
}

/** The canvas a mark's texture is drawn on, in its own pixels: room for a crisp edge. */
const TEXTURE_PX = 64

/**
 * A mark of ``shape``, filled with ``fill`` and ringed with ``outline``, as a texture; null
 * where the browser gives no canvas to draw on, and the mark is then drawn in its plain colour.
 */
export function markTexture(shape: MarkShape, fill: Color, outline: Color): Texture | null {
  if (typeof document === "undefined") {
    return null
  }
  const canvas = document.createElement("canvas")
  canvas.width = TEXTURE_PX
  canvas.height = TEXTURE_PX
  const context = canvas.getContext("2d")
  if (context === null) {
    return null
  }
  paintMark(context, TEXTURE_PX, shape, `#${fill.getHexString()}`, `#${outline.getHexString()}`)
  const texture = new CanvasTexture(canvas)
  texture.colorSpace = SRGBColorSpace
  return texture
}

/** Draws one mark, centred, filling most of a square of ``size`` pixels. */
export function paintMark(
  context: CanvasRenderingContext2D,
  size: number,
  shape: MarkShape,
  fill: string,
  outline: string,
): void {
  const middle = size / 2
  const radius = middle * 0.72
  const ring = Math.max(2, size / 16)
  context.clearRect(0, 0, size, size)
  context.beginPath()
  if (shape === "circle") {
    context.arc(middle, middle, radius, 0, 2 * Math.PI)
  } else if (shape === "square") {
    const half = radius * 0.9
    context.rect(middle - half, middle - half, 2 * half, 2 * half)
  } else {
    context.moveTo(middle, middle - radius)
    context.lineTo(middle + radius, middle)
    context.lineTo(middle, middle + radius)
    context.lineTo(middle - radius, middle)
    context.closePath()
  }
  context.lineWidth = ring * 2
  context.strokeStyle = outline
  context.stroke()
  context.fillStyle = fill
  context.fill()
}
