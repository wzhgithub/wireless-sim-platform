/**
 * The colours of the place itself: the ground, the water, the greens, the roads and their
 * markings, the facades and the roofs, the sky and the distance. They are quiet architectural
 * colours, chosen so that the few bright colours of the stations and their terminals stand out
 * against them, as in the reference pages.
 *
 * The scene is drawn for a light scheme: its shadows, textures and the fade into the sky are
 * tuned for one ground. Where the page is drawn in the dark scheme the place keeps these
 * colours and the marks keep the theme's, so that a station reads the same in both.
 */

export interface PlaceColours {
  /** The ground where nothing else is drawn: the paved lots and the pavements. */
  readonly paving: string
  /** The ground far outside the place, which the distance fades into the sky. */
  readonly beyond: string
  readonly pavement: string
  readonly asphalt: string
  /** The kerb at the edge of a carriageway. */
  readonly kerb: string
  /** A marking that divides traffic going the same way, and an edge line. */
  readonly marking: string
  /** The line down the middle of a street, between traffic going opposite ways. */
  readonly centreLine: string
  readonly lawn: string
  /** The darker green of a mass of trees, as the ground shows it under them. */
  readonly grove: string
  readonly water: string
  /** The bank of the water, a lighter line where it meets the land. */
  readonly bank: string
  /** A path in a park, and the route a walker or a vehicle is told to follow. */
  readonly path: string
  /** The shadow something standing casts on the ground: its ink and how much of it. */
  readonly shadowInk: string
  readonly shadowShare: number
  readonly roof: string
  readonly roofFurniture: string
  /** The sky at the horizon, which is also the colour the distance fades into. */
  readonly horizon: string
  /** The sky overhead. */
  readonly zenith: string
  /** The sun's light, and the light the sky and the ground give from every side. */
  readonly sun: string
  readonly skyLight: string
  readonly groundLight: string
}

export const PLACE_COLOURS: PlaceColours = {
  paving: "#dcdcd4",
  beyond: "#cfd6cf",
  pavement: "#e6e3da",
  asphalt: "#5c6066",
  kerb: "#c9c6bc",
  marking: "#f2f1ea",
  centreLine: "#e2c25a",
  lawn: "#9dbf85",
  grove: "#7fa66f",
  water: "#6ea3ad",
  bank: "#cfd9cf",
  path: "#d9d2bd",
  shadowInk: "#2a3a55",
  shadowShare: 0.34,
  roof: "#d3d0c6",
  roofFurniture: "#e3e1d9",
  horizon: "#dde8f1",
  zenith: "#a6c8e8",
  sun: "#fff3dc",
  skyLight: "#cfe2f4",
  groundLight: "#b9b3a4",
}

/** Where the sun stands: its bearing from the place's north, clockwise, and its height above the horizon, in degrees. */
export const SUN = { bearingDeg: 225, elevationDeg: 52 } as const

/**
 * The way a shadow falls on the ground for each metre of height: towards the north-east when
 * the sun is in the south-west. `x` runs east and `y` north, as in the venue.
 */
export function shadowStepPerMetre(bearingDeg: number = SUN.bearingDeg, elevationDeg: number = SUN.elevationDeg): readonly [number, number] {
  // The sun's bearing points from the place towards the sun; a shadow falls the opposite way.
  const away = ((bearingDeg + 180) * Math.PI) / 180
  const reach = 1 / Math.tan((elevationDeg * Math.PI) / 180)
  return [Math.sin(away) * reach, Math.cos(away) * reach]
}
