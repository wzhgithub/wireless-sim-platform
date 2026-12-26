import { describe, expect, it } from "vitest"
import { playbackMetaFixture, venueFixture } from "../api/twinFixtures"
import { buildTwinScene } from "../shared/twinScene"
import type { TwinScene } from "../shared/twinScene"
import { convexHull, greenFeatureOf, groundTextureSize, paintGround } from "./groundTexture"
import type { GroundDrawing } from "./groundTexture"
import { PLACE_COLOURS, shadowStepPerMetre } from "./placeColours"

/** A drawing that keeps what was painted on it, in pixels, instead of showing it. */
class Recording implements GroundDrawing {
  fillStyle = ""
  strokeStyle = ""
  lineWidth = 1
  globalAlpha = 1
  font = ""
  textAlign: CanvasTextAlign = "start"
  readonly rects: { readonly x: number; readonly y: number; readonly width: number; readonly height: number; readonly style: string; readonly alpha: number }[] = []
  readonly shapes: { readonly points: readonly (readonly [number, number])[]; readonly style: string; readonly alpha: number; readonly kind: "fill" | "stroke" }[] = []
  readonly texts: { readonly text: string; readonly x: number; readonly y: number }[] = []
  readonly #stack: { fill: string; alpha: number; at: readonly [number, number] }[] = []
  #points: [number, number][] = []
  #at: [number, number] = [0, 0]
  fillRect(x: number, y: number, width: number, height: number): void {
    this.rects.push({ x: x + this.#at[0], y: y + this.#at[1], width, height, style: this.fillStyle, alpha: this.globalAlpha })
  }
  strokeRect(): void {}
  beginPath(): void {
    this.#points = []
  }
  closePath(): void {}
  moveTo(x: number, y: number): void {
    this.#points.push([x, y])
  }
  lineTo(x: number, y: number): void {
    this.#points.push([x, y])
  }
  ellipse(): void {}
  fill(): void {
    this.shapes.push({ points: [...this.#points], style: this.fillStyle, alpha: this.globalAlpha, kind: "fill" })
  }
  stroke(): void {
    this.shapes.push({ points: [...this.#points], style: this.strokeStyle, alpha: this.globalAlpha, kind: "stroke" })
  }
  save(): void {
    this.#stack.push({ fill: this.fillStyle, alpha: this.globalAlpha, at: this.#at })
  }
  restore(): void {
    const top = this.#stack.pop()
    if (top !== undefined) {
      this.fillStyle = top.fill
      this.globalAlpha = top.alpha
      this.#at = [...top.at] as [number, number]
    }
  }
  translate(x: number, y: number): void {
    this.#at = [this.#at[0] + x, this.#at[1] + y]
  }
  rotate(): void {}
  setLineDash(): void {}
  fillText(text: string, x: number, y: number): void {
    this.texts.push({ text, x, y })
  }
}

const SIZE = { width: 400, height: 240 }
const scale = 10

/** A place 40 m by 24 m with a street across it, a lawn, a river and a building. */
function sceneOf(overrides: Partial<Parameters<typeof venueFixture>[0]> = {}): TwinScene {
  const venue = venueFixture({
    scenery: [
      { scenery_id: "road-1", kind: "road", name: "大街", position_m: [20, 12, 0], size_m: [40, 10, 0], rotation_deg: [0, 0, 0], points_m: [], attributes: { lanes: "4" } },
      { scenery_id: "green-1", kind: "green", name: "草坪", position_m: [6, 4, 0], size_m: [8, 4, 0], rotation_deg: [0, 0, 0], points_m: [], attributes: {} },
      { scenery_id: "tree-1", kind: "tree", name: "树", position_m: [32, 4, 0], size_m: [4, 4, 8], rotation_deg: [0, 0, 0], points_m: [], attributes: {} },
    ],
    ...overrides,
  })
  return buildTwinScene({ venue, meta: playbackMetaFixture({ stationCount: 1, terminalCount: 1 }), frame: null, selectedNodeId: null })
}

/** The middle of a rectangle painted, back in the place's metres. */
const centreOf = (rect: { readonly x: number; readonly y: number; readonly width: number; readonly height: number }): readonly [number, number] => [
  rect.x / scale + rect.width / scale / 2,
  24 - (rect.y / scale + rect.height / scale / 2),
]

function painted(scene: TwinScene): Recording {
  const drawing = new Recording()
  paintGround(drawing, scene, PLACE_COLOURS, SIZE)
  return drawing
}

describe("the ground of a place, painted from its scenery", () => {
  it("lays the paved ground under everything, and paints each thing of the scenery over it in its own colour", () => {
    const drawing = painted(sceneOf())

    expect(drawing.rects[0]).toMatchObject({ x: 0, y: 0, width: 400, height: 240, style: PLACE_COLOURS.paving })
    const carriageway = drawing.rects.find((rect) => rect.style === PLACE_COLOURS.asphalt)
    expect(carriageway).toBeDefined()
    expect(centreOf(carriageway!)).toEqual([20, 12])
    expect(carriageway?.width).toBe(400)
    expect(carriageway?.height).toBeCloseTo(100, 6)
    // The lawn lies where the venue puts it, north being at the top of the picture.
    const lawn = drawing.rects.find((rect) => rect.style === PLACE_COLOURS.lawn)
    expect(centreOf(lawn!)).toEqual([6, 4])
  })

  it("lays a pavement beside the carriageway, a kerb at its edge, and its markings on it", () => {
    const drawing = painted(sceneOf())
    const pavement = drawing.rects.find((rect) => rect.style === PLACE_COLOURS.pavement)
    const kerb = drawing.rects.find((rect) => rect.style === PLACE_COLOURS.kerb)
    const carriageway = drawing.rects.find((rect) => rect.style === PLACE_COLOURS.asphalt)!
    expect(pavement?.width).toBeCloseTo(carriageway.width + 2 * 4 * scale, 6)
    expect(kerb).toBeDefined()

    // A street of four lanes has a yellow line down its middle and white ones between the lanes.
    const strokes = drawing.shapes.filter((shape) => shape.kind === "stroke")
    expect(strokes.some((shape) => shape.style === PLACE_COLOURS.centreLine)).toBe(true)
    expect(strokes.some((shape) => shape.style === PLACE_COLOURS.marking)).toBe(true)
  })

  it("paints water where the venue has water, with a bank around it", () => {
    const drawing = painted(
      sceneOf({
        scenery: [
          { scenery_id: "river", kind: "river", name: "滨江", position_m: [20, 3, 0], size_m: [40, 6, 0], rotation_deg: [0, 0, 0], points_m: [], attributes: {} },
        ],
      }),
    )
    const water = drawing.rects.find((rect) => rect.style === PLACE_COLOURS.water)
    const bank = drawing.rects.find((rect) => rect.style === PLACE_COLOURS.bank)
    expect(centreOf(water!)).toEqual([20, 3])
    expect(bank?.width).toBeCloseTo(400 + 2 * 2 * scale, 6)
    expect(drawing.rects.indexOf(bank!)).toBeLessThan(drawing.rects.indexOf(water!))
  })

  it("gives a green what its name says it holds: water, a pitch or a plaza, and nothing more for a lawn", () => {
    expect(greenFeatureOf("湖面公园")).toBe("pond")
    expect(greenFeatureOf("球场公园")).toBe("pitch")
    expect(greenFeatureOf("广场公园")).toBe("plaza")
    expect(greenFeatureOf("草坪")).toBe("lawn")

    const lawn = painted(sceneOf()).rects.filter((rect) => rect.style === PLACE_COLOURS.lawn).length
    const pond = painted(
      sceneOf({
        scenery: [{ scenery_id: "park", kind: "green", name: "湖面公园", position_m: [20, 12, 0], size_m: [40, 24, 0], rotation_deg: [0, 0, 0], points_m: [], attributes: {} }],
      }),
    )
    expect(pond.rects.filter((rect) => rect.style === PLACE_COLOURS.lawn)).toHaveLength(lawn)
    // The pond itself is painted on top of the lawn.
    expect(pond.shapes.some((shape) => shape.kind === "fill" && shape.style === PLACE_COLOURS.water)).toBe(true)
  })

  it("casts the shadow of what stands on the ground the way the sun makes it fall: towards the north-east, as far as its height", () => {
    const [stepX, stepY] = shadowStepPerMetre()
    const drawing = painted(sceneOf())
    // The laboratory's first building stands at (12, 8), 8 m by 6 m, 3 m high.
    const shadow = drawing.shapes.find((shape) => shape.kind === "fill" && shape.style === PLACE_COLOURS.shadowInk)
    expect(shadow).toBeDefined()
    const xs = shadow!.points.map(([x]) => x / scale)
    const ys = shadow!.points.map(([, y]) => 24 - y / scale)
    expect(Math.max(...xs)).toBeCloseTo(12 + 4 + stepX * 3, 3)
    expect(Math.max(...ys)).toBeCloseTo(8 + 3 + stepY * 3, 3)
    expect(Math.min(...xs)).toBeCloseTo(12 - 4, 3)
    expect(shadow?.alpha).toBeLessThan(1)
  })

  it("keeps the order of things on the ground: a shadow over a pavement, as the sun would have it", () => {
    const drawing = painted(sceneOf())
    const lastMarking = drawing.shapes.length - 1 - [...drawing.shapes].reverse().findIndex((shape) => shape.kind === "stroke")
    const firstShadow = drawing.shapes.findIndex((shape) => shape.kind === "fill" && shape.style === PLACE_COLOURS.shadowInk)
    expect(firstShadow).toBeGreaterThan(lastMarking)
  })

  it("draws the routes of the venue as dashed paths, and the names the venue gives to places", () => {
    const scene = sceneOf({
      routes: [{ route_id: "walk-1", name: "步行环线", waypoints_m: [[2, 2, 0], [10, 2, 0]], closed_loop: false, default_speed_mps: 1 }],
      scenery: [
        { scenery_id: "label-1", kind: "label", name: "控制室", position_m: [30, 20, 1], size_m: [0, 0, 0], rotation_deg: [0, 0, 0], points_m: [], attributes: {} },
      ],
    })
    const drawing = painted(scene)

    const path = drawing.shapes.find((shape) => shape.kind === "stroke" && shape.style === PLACE_COLOURS.path)
    expect(path?.points).toEqual([
      [20, 220],
      [100, 220],
    ])
    expect(drawing.texts).toEqual([{ text: "控制室", x: 300, y: 40 }])
  })
})

describe("the picture the ground is painted into", () => {
  it("is large enough that a street of a great park is crisp, and no larger than a room needs", () => {
    const park = { minX: -896, maxX: 896, minY: -768, maxY: 768, minZ: 0, maxZ: 128 }
    expect(groundTextureSize(park)).toEqual({ width: 4096, height: 3511 })
    expect(groundTextureSize({ minX: 0, maxX: 40, minY: 0, maxY: 24, minZ: 0, maxZ: 4 })).toEqual({ width: 2048, height: 1229 })
  })

  it("takes in the points furthest out and lets the rest go", () => {
    const hull = convexHull([
      [0, 0],
      [4, 0],
      [4, 3],
      [0, 3],
      [2, 1],
      [2, 2],
    ])
    expect(hull).toHaveLength(4)
    expect(hull).toEqual(
      expect.arrayContaining([
        [0, 0],
        [4, 3],
      ]),
    )
  })
})
