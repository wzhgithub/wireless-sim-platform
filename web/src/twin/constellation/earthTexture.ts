/**
 * The texture the Earth is drawn with, painted by the console's own script when the view is
 * made: the ocean over the whole of it and the continents of `continents.ts` upon the ocean, in
 * an equirectangular projection — the longitude along the width and the latitude down the height
 * — which is the projection Three.js wraps a sphere in, with the left edge at 180° west.
 *
 * Nothing is loaded: there is no image file and no address. The two colours are the values of
 * design tokens, handed in by name's reader in `colours.ts`.
 */

import { CanvasTexture, SRGBColorSpace } from "three"
import type { Texture } from "three"
import { LAND, WATER } from "./continents"
import type { Outline } from "./continents"

/** The texture's size in pixels: eight to a degree of longitude. The outlines are coarser than
 * that, but the ground is read from four hundred kilometres up in the region of the park, where
 * a degree spans a fifth of the view, and four pixels to a degree blurred the coasts there. */
export const TEXTURE_WIDTH = 2880
export const TEXTURE_HEIGHT = TEXTURE_WIDTH / 2

/**
 * The Earth's texture, painted with the two colours; null where the browser gives no canvas to
 * paint on, and the Earth is then drawn in the colour of the ocean alone.
 */
export function earthTexture(ocean: string, land: string): Texture | null {
  if (typeof document === "undefined") {
    return null
  }
  const canvas = document.createElement("canvas")
  canvas.width = TEXTURE_WIDTH
  canvas.height = TEXTURE_HEIGHT
  const context = canvas.getContext("2d")
  if (context === null) {
    return null
  }
  paintEarth(context, TEXTURE_WIDTH, TEXTURE_HEIGHT, ocean, land)
  const texture = new CanvasTexture(canvas)
  texture.colorSpace = SRGBColorSpace
  texture.anisotropy = 8
  return texture
}

/** Where a place at ``longitudeDeg`` east and ``latitudeDeg`` north falls in the texture, in
 * pixels of a texture of ``width`` by ``height``. */
export function pixelOf(
  longitudeDeg: number,
  latitudeDeg: number,
  width: number = TEXTURE_WIDTH,
  height: number = TEXTURE_HEIGHT,
): readonly [number, number] {
  return [((longitudeDeg + 180) / 360) * width, ((90 - latitudeDeg) / 180) * height]
}

/** Paints the ocean and the land onto ``context``: every outline at its own place, and again a
 * turn of the globe to either side, so a coast that runs past 180° is drawn whole. */
export function paintEarth(
  context: CanvasRenderingContext2D,
  width: number,
  height: number,
  ocean: string,
  land: string,
): void {
  context.fillStyle = ocean
  context.fillRect(0, 0, width, height)
  context.fillStyle = land
  for (const ring of LAND) {
    for (const turn of [-360, 0, 360]) {
      fillOutline(context, ring, turn, width, height, land)
    }
  }
  for (const ring of WATER) {
    fillOutline(context, ring, 0, width, height, ocean)
  }
}

/** Fills one closed outline, its longitudes moved by ``turn`` degrees. */
export function fillOutline(
  context: CanvasRenderingContext2D,
  outline: Outline,
  turn: number,
  width: number,
  height: number,
  colour: string,
): void {
  if (outline.length < 6) {
    return
  }
  context.beginPath()
  for (let index = 0; index + 1 < outline.length; index += 2) {
    const [x, y] = pixelOf(outline[index]! + turn, outline[index + 1]!, width, height)
    if (index === 0) {
      context.moveTo(x, y)
    } else {
      context.lineTo(x, y)
    }
  }
  context.closePath()
  context.fillStyle = colour
  context.fill()
}
