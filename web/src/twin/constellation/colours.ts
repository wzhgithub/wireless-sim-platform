/**
 * The colours of the Constellation View, every one of them the value of a design token of the
 * console (`src/index.css`), read by the token's name when the view is drawn. The view defines
 * no colour of its own, so it follows the console's light and dark schemes as every page does.
 *
 * The orbital shells take their colours in turn from the tokens a state is drawn in, so that
 * satellites of one shell, its orbits and its beams read alike and two shells never share a
 * colour where the tokens give enough.
 */

import { Color } from "three"

/** The tokens the shells take their colours from, in order, and again beyond the fifth shell. */
export const SHELL_COLOUR_TOKENS: readonly string[] = [
  "--info",
  "--control",
  "--success",
  "--warning",
  "--destructive",
]

/** The tokens of what is not a satellite: the ground, the stations, the park, a mark's outline. */
export const GROUND_COLOUR_TOKENS = {
  earthOcean: "--muted",
  earthLand: "--muted-foreground",
  station: "--success",
  park: "--warning",
  outline: "--background",
  limb: "--muted-foreground",
} as const

export interface ConstellationColours {
  /** One colour to a shell, in the order the constellation lists its shells. */
  readonly shells: readonly Color[]
  /** The Earth's ocean and land, as the texture is painted with them. */
  readonly earthOcean: string
  readonly earthLand: string
  readonly station: Color
  readonly park: Color
  /** The ring about a mark that lets it read over anything. */
  readonly outline: Color
  /** The limb of the Earth. */
  readonly limb: Color
}

/** The token a shell of ``index`` is drawn in. */
export const shellColourToken = (index: number): string =>
  SHELL_COLOUR_TOKENS[index % SHELL_COLOUR_TOKENS.length] ?? "--info"

/**
 * The colours of the view, read through ``read`` — a function that answers a token's value by
 * its name, or null when the console's stylesheet is not there to ask. The stylesheet is absent
 * only where nothing is drawn, as in a test; a token that cannot be read there leaves the
 * renderer's own default in its place, and no colour of this component's.
 */
export function coloursFromTokens(read: (token: string) => string | null): ConstellationColours {
  const colourOf = (token: string): Color => {
    const value = read(token)
    return value === null || value === "" ? new Color() : new Color(value)
  }
  const textOf = (token: string): string => read(token) ?? ""
  return {
    shells: SHELL_COLOUR_TOKENS.map((token) => colourOf(token)),
    earthOcean: textOf(GROUND_COLOUR_TOKENS.earthOcean),
    earthLand: textOf(GROUND_COLOUR_TOKENS.earthLand),
    station: colourOf(GROUND_COLOUR_TOKENS.station),
    park: colourOf(GROUND_COLOUR_TOKENS.park),
    outline: colourOf(GROUND_COLOUR_TOKENS.outline),
    limb: colourOf(GROUND_COLOUR_TOKENS.limb),
  }
}

/** Reads a design token of the page as its computed value, or null when it is not defined. */
export function readDocumentToken(token: string): string | null {
  if (typeof document === "undefined") {
    return null
  }
  const value = getComputedStyle(document.documentElement).getPropertyValue(token).trim()
  return value === "" ? null : value
}

/** The colours of the view as the page defines them now. */
export const coloursOfTheDocument = (): ConstellationColours => coloursFromTokens(readDocumentToken)
