/**
 * The ground of the place, painted once into a picture from the venue's own scenery: its roads
 * with their markings, the pavements beside them, its greens, its water and the routes a node
 * may follow. The 3D viewport lays the picture under the place; nothing of it is loaded — the
 * console's own script draws it, as the gateway's security policy allows. The shadows of what
 * stands on the ground are not painted here: the sun casts them at run time, and a shadow
 * painted under a shadow cast reads as two.
 *
 * The painter is given the drawing it paints on, so that it can be asked to paint on any canvas
 * a browser offers — and, where none can be had, not at all. It knows the scene and the colours
 * of the place and nothing of Three.js.
 */

import type { SceneBounds, SceneScenery, TwinScene } from "../shared/twinScene"
import type { PlaceColours } from "./placeColours"

/** What the painter asks of a drawing: the part of a canvas's context it uses. */
export interface GroundDrawing {
  fillStyle: string | CanvasGradient | CanvasPattern
  strokeStyle: string | CanvasGradient | CanvasPattern
  lineWidth: number
  globalAlpha: number
  font: string
  textAlign: CanvasTextAlign
  fillRect(x: number, y: number, width: number, height: number): void
  strokeRect(x: number, y: number, width: number, height: number): void
  beginPath(): void
  closePath(): void
  moveTo(x: number, y: number): void
  lineTo(x: number, y: number): void
  ellipse(x: number, y: number, radiusX: number, radiusY: number, rotation: number, startAngle: number, endAngle: number): void
  fill(): void
  stroke(): void
  save(): void
  restore(): void
  translate(x: number, y: number): void
  rotate(angle: number): void
  setLineDash(segments: readonly number[]): void
  fillText(text: string, x: number, y: number): void
}

/** A pavement is this wide on either side of a carriageway. */
export const PAVEMENT_WIDTH_M = 4

/**
 * How far the ground's picture reaches beyond the venue's bounds on every side, as a share of
 * the place's longer side. A place seen from above does not end at a line: the ground goes on
 * past its last building, and a street or a stretch of water that runs the width of the place
 * runs on to the edge of the picture, as a city's streets do.
 */
export const GROUND_APRON_SHARE = 0.15

/** The longest side the picture of the ground is made: no more than an ordinary graphics card keeps comfortably. */
const MOST_PICTURE_PX = 6144

/** The ground the picture is painted over: the venue's bounds grown by {@link GROUND_APRON_SHARE} of the place's longer side on every side. */
export function groundRegionOf(bounds: SceneBounds): SceneBounds {
  const apron = Math.max(bounds.maxX - bounds.minX, bounds.maxY - bounds.minY, 1e-6) * GROUND_APRON_SHARE
  return { minX: bounds.minX - apron, maxX: bounds.maxX + apron, minY: bounds.minY - apron, maxY: bounds.maxY + apron, minZ: bounds.minZ, maxZ: bounds.maxZ }
}

/**
 * The size of the ground's picture: enough pixels that a street close up is crisp, and no more
 * than an ordinary graphics card keeps comfortably. The picture covers the ground beyond the
 * bounds too ({@link groundRegionOf}), at the same pixels to the metre as the place itself.
 */
export function groundTextureSize(bounds: SceneBounds): { readonly width: number; readonly height: number } {
  const region = groundRegionOf(bounds)
  const reach = Math.max(bounds.maxX - bounds.minX, bounds.maxY - bounds.minY, 1)
  const pixelsPerMetre = Math.min(MOST_PICTURE_PX / (reach * (1 + 2 * GROUND_APRON_SHARE)), (reach > 600 ? 4096 : 2048) / reach)
  const side = (metres: number): number => Math.max(64, Math.round(metres * pixelsPerMetre))
  return { width: side(region.maxX - region.minX), height: side(region.maxY - region.minY) }
}

/** Whether a green's name says it holds water, a pitch or a plaza, as the reference park's three parks do. */
export function greenFeatureOf(name: string): "pond" | "pitch" | "plaza" | "lawn" {
  if (name.includes("湖")) {
    return "pond"
  }
  if (name.includes("球场") || name.includes("运动")) {
    return "pitch"
  }
  if (name.includes("广场")) {
    return "plaza"
  }
  return "lawn"
}

/**
 * Paints the ground of a place into `drawing`, which is `size` pixels over `region` — the
 * place's bounds, or the ground beyond them too ({@link groundRegionOf}): north at the top, as
 * a map is drawn. What the place stands on is painted first and what lies on top last, so that
 * a shadow falls over a pavement and a marking over a carriageway. A street, a stretch of water
 * or a green that runs the whole width of the place runs on to the edge of the region as well.
 */
export function paintGround(drawing: GroundDrawing, scene: TwinScene, colours: PlaceColours, size: { readonly width: number; readonly height: number }, region: SceneBounds = scene.bounds): void {
  const { minX, maxX } = scene.bounds
  const width = Math.max(region.maxX - region.minX, 1e-6)
  const scale = size.width / width
  const px = (x: number): number => (x - region.minX) * scale
  const py = (y: number): number => (region.maxY - y) * scale
  const metres = (value: number): number => value * scale
  // How far the region reaches past the place on each axis: a thing that spans the place runs on
  // by as much at each of its ends, to the edge of the ground.
  const beyondX = region.maxX - maxX
  const beyondY = region.maxY - scene.bounds.maxY
  const placeX = maxX - minX
  const placeY = scene.bounds.maxY - scene.bounds.minY
  /**
   * A rectangle's two sides as it is painted: its own, made a metre where the venue gives it
   * none; and where it runs the whole width of the place, or very nearly, its side along that
   * way is made longer by the ground beyond the place at each end, so that it runs on to the
   * edge of the ground as the streets of a city do.
   */
  const sidesOf = (item: SceneScenery): readonly [number, number] => {
    const turn = (item.rotationDeg[2] * Math.PI) / 180
    const sideways = Math.abs(Math.cos(turn))
    const endways = Math.abs(Math.sin(turn))
    const [ownAcross, ownAlong] = item.size[0] > 0 || item.size[1] > 0 ? item.size : [1, 1]
    let across = ownAcross
    let along = ownAlong
    // The rectangle's own across lies along the venue's x where it is not turned much, and along its y otherwise.
    const acrossAlongX = sideways >= endways
    const extentX = ownAcross * sideways + ownAlong * endways
    const extentY = ownAcross * endways + ownAlong * sideways
    if (beyondX > 0 && extentX >= placeX * 0.9) {
      if (acrossAlongX) {
        across += 2 * beyondX
      } else {
        along += 2 * beyondX
      }
    }
    if (beyondY > 0 && extentY >= placeY * 0.9) {
      if (acrossAlongX) {
        along += 2 * beyondY
      } else {
        across += 2 * beyondY
      }
    }
    return [across, along]
  }
  const rect = (item: SceneScenery): void => {
    const [across, along] = sidesOf(item)
    drawing.save()
    drawing.translate(px(item.position[0]), py(item.position[1]))
    drawing.rotate(-((item.rotationDeg[2] * Math.PI) / 180))
    drawing.fillRect(-metres(across) / 2, -metres(along) / 2, metres(across), metres(along))
    drawing.restore()
  }
  const disc = (x: number, y: number, radius: number): void => {
    drawing.beginPath()
    drawing.ellipse(px(x), py(y), metres(radius), metres(radius), 0, 0, Math.PI * 2)
  }
  const polygon = (points: ReadonlyArray<readonly [number, number]>): void => {
    drawing.beginPath()
    points.forEach(([x, y], index) => (index === 0 ? drawing.moveTo(px(x), py(y)) : drawing.lineTo(px(x), py(y))))
    drawing.closePath()
  }

  // The ground everything else is laid on.
  drawing.fillStyle = colours.paving
  drawing.fillRect(0, 0, size.width, size.height)

  // The greens, each with what its name says it holds.
  for (const item of scene.scenery) {
    if (item.kind !== "green") {
      continue
    }
    drawing.fillStyle = colours.lawn
    rect(item)
    const [across, along] = item.size
    const [x, y] = item.position
    const short = Math.min(across, along)
    const feature = greenFeatureOf(item.name)
    if (feature === "pond") {
      const radius = short * 0.3
      disc(x, y, radius * 1.18)
      drawing.fillStyle = colours.bank
      drawing.fill()
      disc(x, y, radius)
      drawing.fillStyle = colours.water
      drawing.fill()
    } else if (feature === "pitch") {
      drawing.strokeStyle = colours.marking
      drawing.lineWidth = Math.max(1, metres(0.3))
      drawing.fillStyle = colours.grove
      drawing.save()
      drawing.translate(px(x), py(y))
      drawing.fillRect(-metres(short * 0.38), -metres(short * 0.26), metres(short * 0.76), metres(short * 0.52))
      drawing.strokeRect(-metres(short * 0.38), -metres(short * 0.26), metres(short * 0.76), metres(short * 0.52))
      drawing.restore()
      drawing.beginPath()
      drawing.moveTo(px(x), py(y - short * 0.26))
      drawing.lineTo(px(x), py(y + short * 0.26))
      drawing.stroke()
    } else if (feature === "plaza") {
      disc(x, y, short * 0.3)
      drawing.fillStyle = colours.paving
      drawing.fill()
      disc(x, y, short * 0.3)
      drawing.strokeStyle = colours.path
      drawing.lineWidth = Math.max(2, metres(2))
      drawing.stroke()
      // Paths run out from the plaza to the edges of the park.
      drawing.strokeStyle = colours.path
      drawing.lineWidth = Math.max(1, metres(3))
      drawing.beginPath()
      drawing.moveTo(px(x - across / 2), py(y))
      drawing.lineTo(px(x + across / 2), py(y))
      drawing.moveTo(px(x), py(y - along / 2))
      drawing.lineTo(px(x), py(y + along / 2))
      drawing.stroke()
    }
  }

  // The water, with its bank.
  for (const item of scene.scenery) {
    if (item.kind !== "river") {
      continue
    }
    if (item.points.length >= 2) {
      drawing.strokeStyle = colours.bank
      drawing.lineWidth = Math.max(2, metres(8))
      polygon(item.points)
      drawing.stroke()
      drawing.strokeStyle = colours.water
      drawing.lineWidth = Math.max(1, metres(5))
      drawing.stroke()
      continue
    }
    drawing.fillStyle = colours.bank
    const [waterAcross, waterAlong] = sidesOf(item)
    drawing.save()
    drawing.translate(px(item.position[0]), py(item.position[1]))
    const bank = metres(PAVEMENT_WIDTH_M / 2)
    drawing.fillRect(-metres(waterAcross) / 2 - bank, -metres(waterAlong) / 2 - bank, metres(waterAcross) + 2 * bank, metres(waterAlong) + 2 * bank)
    drawing.restore()
    drawing.fillStyle = colours.water
    rect(item)
  }

  // The streets: a pavement on either side, the kerb, the carriageway, and its markings.
  for (const item of scene.scenery) {
    if (item.kind !== "road") {
      continue
    }
    if (item.points.length >= 2) {
      drawing.strokeStyle = colours.pavement
      drawing.lineWidth = Math.max(2, metres(PAVEMENT_WIDTH_M))
      polygon(item.points)
      drawing.stroke()
      drawing.strokeStyle = colours.asphalt
      drawing.lineWidth = Math.max(1, metres(3))
      drawing.stroke()
      continue
    }
    if (!(item.size[0] > 0 && item.size[1] > 0)) {
      continue
    }
    // A street that runs the width of the place is painted to the edge of the ground, markings and all.
    const [across, along] = sidesOf(item)
    drawing.fillStyle = colours.pavement
    drawing.save()
    drawing.translate(px(item.position[0]), py(item.position[1]))
    drawing.rotate(-((item.rotationDeg[2] * Math.PI) / 180))
    const band = metres(PAVEMENT_WIDTH_M)
    drawing.fillRect(-metres(across) / 2 - band, -metres(along) / 2 - band, metres(across) + 2 * band, metres(along) + 2 * band)
    drawing.fillStyle = colours.kerb
    drawing.fillRect(-metres(across) / 2 - Math.max(1, metres(0.5)), -metres(along) / 2 - Math.max(1, metres(0.5)), metres(across) + 2 * Math.max(1, metres(0.5)), metres(along) + 2 * Math.max(1, metres(0.5)))
    drawing.fillStyle = colours.asphalt
    drawing.fillRect(-metres(across) / 2, -metres(along) / 2, metres(across), metres(along))
    // The markings run along the street's longer side, and are set off from its middle by its breadth:
    // the breadth is the street's across where it runs north to south, and its along otherwise.
    const runsNorthSouth = along >= across
    const run = metres(Math.max(across, along))
    const breadthPx = metres(runsNorthSouth ? across : along)
    const line = (offset: number, width: number, dash: readonly number[] | null): void => {
      drawing.setLineDash(dash === null ? [] : dash.map(metres))
      drawing.lineWidth = Math.max(1.2, metres(width))
      drawing.beginPath()
      if (runsNorthSouth) {
        drawing.moveTo(offset, -run / 2)
        drawing.lineTo(offset, run / 2)
      } else {
        drawing.moveTo(-run / 2, offset)
        drawing.lineTo(run / 2, offset)
      }
      drawing.stroke()
    }
    const lanes = Number.parseInt(item.attributes["lanes"] ?? "", 10)
    // Each way has half the lanes; the middle divides the two.
    const eachWay = Math.max(1, Math.floor((Number.isFinite(lanes) ? lanes : 4) / 2))
    drawing.strokeStyle = colours.centreLine
    line(Math.max(1.5, metres(0.35)), 0.3, null)
    line(-Math.max(1.5, metres(0.35)), 0.3, null)
    drawing.strokeStyle = colours.marking
    for (let lane = 1; lane < eachWay; lane += 1) {
      const offset = (breadthPx / 2) * (lane / eachWay)
      line(offset, 0.25, [3, 4])
      line(-offset, 0.25, [3, 4])
    }
    line(breadthPx / 2 - Math.max(1.5, metres(0.6)), 0.2, null)
    line(-(breadthPx / 2) + Math.max(1.5, metres(0.6)), 0.2, null)
    drawing.setLineDash([])
    drawing.restore()
  }

  // The routes a node may follow, as a dashed path for the eye.
  drawing.strokeStyle = colours.path
  drawing.lineWidth = Math.max(1, metres(1.5))
  drawing.setLineDash([metres(4), metres(3)].map((value) => Math.max(2, value)))
  for (const route of scene.routes ?? []) {
    if (route.points.length < 2) {
      continue
    }
    polygon([...route.points.map(([x, y]) => [x, y] as const), ...(route.closedLoop ? [([route.points[0]![0], route.points[0]![1]] as const)] : [])])
    drawing.stroke()
  }
  drawing.setLineDash([])

  // What a tree stands on: a little of the grove's green under each.
  drawing.fillStyle = colours.grove
  for (const item of scene.scenery) {
    if (item.kind === "tree") {
      disc(item.position[0], item.position[1], Math.max(item.size[0] / 2, 0.8))
      drawing.fill()
    }
  }

  // The names the venue gives to places, written where it puts them.
  drawing.fillStyle = "#4a5568"
  drawing.font = `${Math.max(10, Math.round(metres(6)))}px sans-serif`
  drawing.textAlign = "center"
  for (const item of scene.scenery) {
    if (item.kind === "label" && item.name !== "") {
      drawing.fillText(item.name, px(item.position[0]), py(item.position[1]))
    }
  }
}
