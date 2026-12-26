/**
 * The facades of the place's buildings, each painted once into a small picture that the scene
 * repeats along a wall: one picture is one column of windows wide and one floor high, as the
 * reference pages draw them — a floor about 3.8 m and a column of windows about 1.85 m — so that
 * a wall shows whole floors and whole columns whatever its size. What a facade is made of follows
 * the material the venue names: glass, metal, concrete or wood. Within a material a building
 * takes one of its variants, by its own name, so that a street of concrete buildings is not one
 * grey slab and the same building is always drawn the same.
 *
 * Nothing is loaded: the console's own script paints each picture, on whatever canvas the browser
 * offers. Nothing here knows Three.js.
 */

import { PLACE_COLOURS } from "./placeColours"
import type { PlaceColours } from "./placeColours"

/** How high a floor is drawn, in metres. */
export const FLOOR_HEIGHT_M = 3.8

/** How wide a column of windows is drawn, in metres. */
export const WINDOW_COLUMN_M = 1.85

/** The looks a facade can have: each belongs to a material and is one of its variants. */
export type FacadeStyle = "glass" | "glass-light" | "metal" | "metal-dark" | "concrete" | "concrete-warm" | "concrete-band" | "wood"

/** The materials a venue names that the scene knows how to draw. */
export type FacadeFamily = "glass" | "metal" | "concrete" | "wood"

/** The variants of each material, in the order a building's name chooses among them. */
const STYLES_OF: Readonly<Record<FacadeFamily, readonly FacadeStyle[]>> = {
  glass: ["glass", "glass-light"],
  metal: ["metal", "metal-dark"],
  concrete: ["concrete", "concrete-warm", "concrete-band"],
  wood: ["wood"],
}

/** The family a material belongs to; a material the scene does not know is drawn as concrete, or as metal when its name says steel. */
export function facadeFamilyOf(material: string): FacadeFamily {
  const word = material.trim().toLowerCase()
  if (word.includes("glass")) {
    return "glass"
  }
  if (word.includes("metal") || word.includes("steel") || word.includes("alu")) {
    return "metal"
  }
  if (word.includes("wood") || word.includes("timber")) {
    return "wood"
  }
  return "concrete"
}

/**
 * A number from 0 up that is always the same for the same name: the place of a building's
 * variant among its material's. It is a hash of the name, so nothing in the scene depends on a
 * random draw.
 */
export function hashOf(name: string): number {
  let hash = 2166136261
  for (let index = 0; index < name.length; index += 1) {
    hash ^= name.charCodeAt(index)
    hash = Math.imul(hash, 16777619) >>> 0
  }
  return hash >>> 0
}

/** The look of one building's facade: its material's family, and the variant its name picks. */
export function facadeStyleOf(material: string, name: string): FacadeStyle {
  const styles = STYLES_OF[facadeFamilyOf(material)]
  return styles[hashOf(name) % styles.length] ?? styles[0]!
}

/**
 * How a wall is divided into columns of windows and floors, each as near the drawn size as a
 * whole number of them can be, so that no window is cut off at a corner or under the roof.
 */
export function facadeTilesOf(widthM: number, heightM: number): { readonly columns: number; readonly floors: number; readonly columnM: number; readonly floorM: number } {
  const columns = Math.max(1, Math.round(widthM / WINDOW_COLUMN_M))
  const floors = Math.max(1, Math.round(heightM / FLOOR_HEIGHT_M))
  return { columns, floors, columnM: widthM / columns, floorM: heightM / floors }
}

/** What the painter asks of a drawing: the part of a canvas's context it uses. */
export interface FacadeDrawing {
  fillStyle: string | CanvasGradient | CanvasPattern
  strokeStyle: string | CanvasGradient | CanvasPattern
  lineWidth: number
  fillRect(x: number, y: number, width: number, height: number): void
  strokeRect(x: number, y: number, width: number, height: number): void
}

interface FacadeLook {
  readonly wall: string
  readonly band: string
  /** Where the window lies in the tile, as shares of its width and its height from the top. */
  readonly window: readonly [fromX: number, toX: number, fromY: number, toY: number]
  readonly glass: readonly [string, string]
  readonly mullion: string
  /** The width of a mullion, as a share of the tile. */
  readonly mullionShare: number
}

const LOOKS: Readonly<Record<FacadeStyle, FacadeLook>> = {
  // A tower of glass: the wall is nearly all window, divided by thin mullions.
  glass: { wall: "#3d4f60", band: "#33424f", window: [0.04, 0.96, 0.04, 0.92], glass: ["#8fb3c9", "#5d829c"], mullion: "#c9d6df", mullionShare: 0.035 },
  "glass-light": { wall: "#7d93a2", band: "#6d8392", window: [0.06, 0.94, 0.08, 0.9], glass: ["#b4d0df", "#7ea3ba"], mullion: "#e6edf1", mullionShare: 0.04 },
  // Sheet metal panels between long windows.
  metal: { wall: "#b7bcc0", band: "#9aa1a6", window: [0.06, 0.94, 0.34, 0.74], glass: ["#86a6b8", "#5a7d92"], mullion: "#d5dadd", mullionShare: 0.03 },
  "metal-dark": { wall: "#7c858b", band: "#666f75", window: [0.06, 0.94, 0.3, 0.72], glass: ["#9dbbc9", "#6a8fa3"], mullion: "#c3cbd0", mullionShare: 0.03 },
  // Concrete, with a window set into each column of each floor.
  concrete: { wall: "#d6d3cb", band: "#c3c0b7", window: [0.2, 0.8, 0.3, 0.78], glass: ["#8aa9bd", "#5f8399"], mullion: "#eef1f3", mullionShare: 0.05 },
  "concrete-warm": { wall: "#dccfb8", band: "#c8bba3", window: [0.18, 0.82, 0.28, 0.76], glass: ["#93aec0", "#688b9f"], mullion: "#f3efe6", mullionShare: 0.05 },
  // Concrete with a long window across each floor.
  "concrete-band": { wall: "#cfcdc6", band: "#b9b7af", window: [0.06, 0.94, 0.36, 0.72], glass: ["#8fabbd", "#62879c"], mullion: "#e4e6e7", mullionShare: 0.03 },
  // Timber boards and a tall window.
  wood: { wall: "#b98d62", band: "#a17a53", window: [0.16, 0.84, 0.22, 0.8], glass: ["#9db7c5", "#7194a7"], mullion: "#efe5d6", mullionShare: 0.05 },
}

/** The window's share of one tile of a facade: how much of the wall is glass. */
export function windowShareOf(style: FacadeStyle): number {
  const [fromX, toX, fromY, toY] = LOOKS[style].window
  return (toX - fromX) * (toY - fromY)
}

/**
 * Paints one tile of a facade into `drawing`: a square of `pixels` a side, one column wide and
 * one floor high. A wall repeats it along its width by its columns and up its height by its
 * floors.
 */
export function paintFacade(drawing: FacadeDrawing, style: FacadeStyle, pixels: number = 256, colours: PlaceColours = PLACE_COLOURS): void {
  const look = LOOKS[style]
  drawing.fillStyle = look.wall
  drawing.fillRect(0, 0, pixels, pixels)
  // Boards or panels: a line every eighth of the tile, so the wall is not one flat colour.
  drawing.fillStyle = look.band
  for (let row = 0; row < 8; row += 1) {
    if (row % 2 === 1) {
      drawing.fillRect(0, (row * pixels) / 8, pixels, Math.max(1, pixels / 64))
    }
  }
  const [fromX, toX, fromY, toY] = look.window
  const x = fromX * pixels
  const y = fromY * pixels
  const width = (toX - fromX) * pixels
  const height = (toY - fromY) * pixels
  // The glass: lighter towards the sky, as glass reflects it.
  drawing.fillStyle = look.glass[0]
  drawing.fillRect(x, y, width, height)
  drawing.fillStyle = look.glass[1]
  drawing.fillRect(x, y + height / 2, width, height / 2)
  // The mullions divide the glass, and the frame holds it.
  drawing.fillStyle = look.mullion
  const mullion = look.mullionShare * pixels
  drawing.fillRect(x + width / 2 - mullion / 2, y, mullion, height)
  drawing.fillRect(x, y + height / 2 - mullion / 2, width, mullion)
  drawing.strokeStyle = look.mullion
  drawing.lineWidth = Math.max(1, pixels / 128)
  drawing.strokeRect(x, y, width, height)
  // The floor line: a shadowed joint where one storey meets the next.
  drawing.fillStyle = colours.shadowInk
  drawing.fillRect(0, pixels - Math.max(2, pixels / 64), pixels, Math.max(2, pixels / 64))
}

/** Paints one tile of a roof: pale gravel, with a darker grain so that it is not one flat colour. */
export function paintRoof(drawing: FacadeDrawing, pixels: number = 256, colours: PlaceColours = PLACE_COLOURS): void {
  drawing.fillStyle = colours.roof
  drawing.fillRect(0, 0, pixels, pixels)
  drawing.fillStyle = "#c1beb4"
  const grain = Math.max(2, pixels / 64)
  for (let row = 0; row < 16; row += 1) {
    for (let column = 0; column < 16; column += 1) {
      if ((row * 7 + column * 13) % 5 === 0) {
        drawing.fillRect((column * pixels) / 16 + grain, (row * pixels) / 16 + grain, grain, grain)
      }
    }
  }
}
