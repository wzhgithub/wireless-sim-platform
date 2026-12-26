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

/** The long side of the ground's picture, by the size of the place: enough pixels that a street close up is crisp, and no more than an ordinary graphics card keeps comfortably. */
export function groundTextureSize(bounds: SceneBounds): { readonly width: number; readonly height: number } {
  const reach = Math.max(bounds.maxX - bounds.minX, bounds.maxY - bounds.minY, 1)
  const long = reach > 600 ? 4096 : 2048
  const share = (side: number): number => Math.max(64, Math.round((long * Math.min(side, reach)) / reach))
  return { width: share(bounds.maxX - bounds.minX), height: share(bounds.maxY - bounds.minY) }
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
 * Paints the ground of a place into `drawing`, which is `size` pixels over the place's bounds:
 * north at the top, as a map is drawn. What the place stands on is painted first and what lies
 * on top last, so that a shadow falls over a pavement and a marking over a carriageway.
 */
export function paintGround(drawing: GroundDrawing, scene: TwinScene, colours: PlaceColours, size: { readonly width: number; readonly height: number }): void {
  const { minX, maxX, maxY } = scene.bounds
  const width = Math.max(maxX - minX, 1e-6)
  const scale = size.width / width
  const px = (x: number): number => (x - minX) * scale
  const py = (y: number): number => (maxY - y) * scale
  const metres = (value: number): number => value * scale
  const rect = (item: SceneScenery): void => {
    const [across, along] = item.size[0] > 0 || item.size[1] > 0 ? [item.size[0], item.size[1]] : [1, 1]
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
    drawing.save()
    drawing.translate(px(item.position[0]), py(item.position[1]))
    const bank = metres(PAVEMENT_WIDTH_M / 2)
    drawing.fillRect(-metres(item.size[0]) / 2 - bank, -metres(item.size[1]) / 2 - bank, metres(item.size[0]) + 2 * bank, metres(item.size[1]) + 2 * bank)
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
    const [across, along] = item.size
    if (across <= 0 || along <= 0) {
      continue
    }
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
    // The markings run along the street's longer side.
    const runsNorthSouth = along >= across
    const run = metres(Math.max(across, along))
    const acrossPx = metres(across)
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
      const offset = (acrossPx / 2) * (lane / eachWay)
      line(offset, 0.25, [3, 4])
      line(-offset, 0.25, [3, 4])
    }
    line(acrossPx / 2 - Math.max(1.5, metres(0.6)), 0.2, null)
    line(-(acrossPx / 2) + Math.max(1.5, metres(0.6)), 0.2, null)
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
