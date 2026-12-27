/**
 * The layer over the scene where a node is known: its mark, and the tag that names it. A mark
 * is drawn at a size in pixels, whatever its distance from the camera, so that a pedestrian is a
 * readable dot and a vehicle a square from across the park as from the street it stands in; a
 * station's tag names it in a pill of a size in pixels too. The layer is drawn last and is not
 * hidden by anything in the place: a mark behind a building is still seen, as in the reference
 * pages. Near by, the scene also draws a body under a mark; far off, the mark is the node.
 *
 * What a mark looks like by its kind is `glyphOf`'s, the same shape the plan draws. Each mark is
 * two drawings: a white outline, so that it reads on any ground, and the node's colour inside
 * it. The pictures of the marks and of the tags are painted here by the console's own script;
 * nothing is loaded.
 */

import { BufferAttribute, BufferGeometry, Color, Group, Points, PointsMaterial, Sprite, SpriteMaterial, Vector3 } from "three"
import type { PerspectiveCamera, Texture } from "three"
import type { NodeGlyphShape } from "../shared/nodeGlyphs"

/** The marks a terminal, a monitor, a jammer or a core gateway takes; a station's is its mast and its tag. */
export type ShapeGlyph = Exclude<NodeGlyphShape, "mast">

export const SHAPE_GLYPHS: readonly ShapeGlyph[] = ["dot", "square", "diamond", "lens", "ring", "burst", "cabinet"]

/**
 * How wide a mark is, in pixels of the page, whatever the camera's distance and whatever the
 * screen's device pixels to a pixel: the renderer scales a point's size by the screen's ratio
 * itself, so the size is given here in the page's pixels and nowhere else.
 */
export const MARK_PX: Readonly<Record<ShapeGlyph, number>> = { dot: 9, square: 10, diamond: 11, lens: 11, ring: 11, burst: 12, cabinet: 12 }

/** How wide the white outline around a mark is, in pixels of the page. */
export const MARK_OUTLINE_PX = 1.5

/** How wide the dots of traffic on an access line are, in pixels of the page. */
export const TRAFFIC_DOT_PX = 4

/** What the painters here ask of a drawing. */
export interface MarkDrawing {
  fillStyle: string | CanvasGradient | CanvasPattern
  strokeStyle: string | CanvasGradient | CanvasPattern
  lineWidth: number
  font: string
  textBaseline: CanvasTextBaseline
  clearRect(x: number, y: number, width: number, height: number): void
  beginPath(): void
  closePath(): void
  arc(x: number, y: number, radius: number, from: number, to: number): void
  moveTo(x: number, y: number): void
  lineTo(x: number, y: number): void
  rect(x: number, y: number, width: number, height: number): void
  roundRect(x: number, y: number, width: number, height: number, radius: number): void
  fill(): void
  stroke(): void
  fillText(text: string, x: number, y: number): void
  measureText(text: string): { readonly width: number }
}

/** The outline of a mark's shape on a square picture, by its middle and radius. */
function traceShape(drawing: MarkDrawing, glyph: ShapeGlyph, middle: number, radius: number): void {
  drawing.beginPath()
  if (glyph === "square" || glyph === "lens") {
    drawing.rect(middle - radius, middle - radius, 2 * radius, 2 * radius)
  } else if (glyph === "cabinet") {
    // A core gateway's mark: a cabinet, wider than it is tall, with a door.
    drawing.roundRect(middle - radius, middle - radius * 0.75, 2 * radius, 1.5 * radius, radius * 0.2)
  } else if (glyph === "diamond") {
    drawing.moveTo(middle, middle - radius)
    drawing.lineTo(middle + radius, middle)
    drawing.lineTo(middle, middle + radius)
    drawing.lineTo(middle - radius, middle)
    drawing.closePath()
  } else if (glyph === "burst") {
    // Eight spikes round a centre: a star that says something is jamming.
    for (let spike = 0; spike < 16; spike += 1) {
      const reach = spike % 2 === 0 ? radius : radius * 0.62
      const angle = (spike / 16) * Math.PI * 2
      const x = middle + Math.cos(angle) * reach
      const y = middle + Math.sin(angle) * reach
      if (spike === 0) {
        drawing.moveTo(x, y)
      } else {
        drawing.lineTo(x, y)
      }
    }
    drawing.closePath()
  } else {
    drawing.arc(middle, middle, radius, 0, Math.PI * 2)
  }
}

/** Where a shape's edge lies on a picture of `pixels` for a mark `markPx` wide: the mark fills the picture less its outline and a clear margin. */
function radiusOf(pixels: number, markPx: number): number {
  return pixels / 2 - (pixels / markPx) * (MARK_OUTLINE_PX + 0.75)
}

/** Paints the inside of a mark, white: the scene colours it by the node. A ring is a ring; a camera's lens has a dark eye, that it reads as a lens and not a square. */
export function paintMarkFill(drawing: MarkDrawing, glyph: ShapeGlyph, pixels = 64): void {
  const middle = pixels / 2
  const radius = radiusOf(pixels, MARK_PX[glyph])
  drawing.clearRect(0, 0, pixels, pixels)
  drawing.fillStyle = "#ffffff"
  traceShape(drawing, glyph, middle, radius)
  drawing.fill()
  if (glyph === "ring") {
    drawing.clearRect(middle - radius * 0.5, middle - radius * 0.5, radius, radius)
  } else if (glyph === "cabinet") {
    // The door, left white: multiplied by the node's colour it reads as a lighter panel.
  } else if (glyph === "lens") {
    // Multiplied by the node's colour with the rest, the eye stays the darkest of it.
    drawing.fillStyle = "#1a2430"
    drawing.beginPath()
    drawing.arc(middle, middle, radius * 0.24, 0, Math.PI * 2)
    drawing.fill()
  }
}

/** Paints a mark's white outline on the same picture as its inside, so that it reads on any ground. */
export function paintMarkOutline(drawing: MarkDrawing, glyph: ShapeGlyph, pixels = 64): void {
  const middle = pixels / 2
  const radius = radiusOf(pixels, MARK_PX[glyph]) + (pixels / MARK_PX[glyph]) * MARK_OUTLINE_PX
  drawing.clearRect(0, 0, pixels, pixels)
  drawing.fillStyle = "#ffffff"
  traceShape(drawing, glyph, middle, radius)
  drawing.fill()
}

/** A picture of a round dot, white: for the traffic on a line, coloured by the node's station. */
export function paintDot(drawing: MarkDrawing, pixels = 32): void {
  const middle = pixels / 2
  drawing.clearRect(0, 0, pixels, pixels)
  drawing.fillStyle = "#ffffff"
  drawing.beginPath()
  drawing.arc(middle, middle, middle - 1, 0, Math.PI * 2)
  drawing.fill()
}

/** What a tag says and how it reads. */
export interface TagLook {
  readonly text: string
  /** The colour of what the tag names: a station's own, or the colour of what went wrong. */
  readonly colour: string
  /** A station's tag is dark with its name in white; a terminal's is white with its name in ink; the mark of what happened is in its colour. */
  readonly kind: "station" | "terminal" | "event"
  /** Whether what the tag names is the one chosen on the page. */
  readonly selected?: boolean
}

/** The colours a tag is drawn with, beside its own. */
const TAG_INK = { dark: "#1b2b3a", white: "#ffffff", text: "#142844" } as const

/** How high a tag is drawn, in pixels of the page. */
export const TAG_HEIGHT_PX = 24

/**
 * Paints a tag into a picture `height` pixels high: its text, a mast's mark for a station and a
 * dot for a terminal, in the colour of what it names. The picture's width follows its text; the
 * picture's size is returned, so that the tag can be drawn at a size in pixels.
 */
export function paintTag(drawing: MarkDrawing, look: TagLook, height = 72): { readonly width: number; readonly height: number } {
  drawing.font = `600 ${Math.round(height * 0.46)}px "Inter", system-ui, sans-serif`
  drawing.textBaseline = "middle"
  const icon = look.kind === "station" ? height * 0.95 : look.kind === "terminal" ? height * 0.6 : 0
  const pad = height * 0.5
  const textWidth = drawing.measureText(look.text).width
  const width = Math.ceil(pad + icon + textWidth + pad)
  drawing.clearRect(0, 0, width, height)
  const dark = look.kind === "station" || look.kind === "event"
  drawing.fillStyle = look.kind === "event" ? look.colour : dark ? TAG_INK.dark : TAG_INK.white
  drawing.beginPath()
  drawing.roundRect(1, 1, width - 2, height - 2, height / 2)
  drawing.fill()
  const cy = height / 2
  if (look.kind === "terminal") {
    drawing.fillStyle = look.colour
    drawing.beginPath()
    drawing.arc(pad + height * 0.3, cy, height * 0.2, 0, Math.PI * 2)
    drawing.fill()
    if (look.selected === true) {
      drawing.strokeStyle = look.colour
      drawing.lineWidth = height * 0.09
      drawing.beginPath()
      drawing.roundRect(2, 2, width - 4, height - 4, height / 2)
      drawing.stroke()
    }
  } else if (look.kind === "station") {
    // The mark of a mast: arcs reaching out from a dot, and the station's colour under its name.
    const cx = pad + icon * 0.45
    drawing.strokeStyle = look.colour
    drawing.fillStyle = look.colour
    drawing.lineWidth = Math.max(2, height * 0.07)
    for (const reach of [0.26, 0.4]) {
      drawing.beginPath()
      drawing.arc(cx, cy - height * 0.04, icon * reach, -Math.PI * 0.78, -Math.PI * 0.22)
      drawing.stroke()
    }
    drawing.beginPath()
    drawing.arc(cx, cy + icon * 0.14, icon * 0.09, 0, Math.PI * 2)
    drawing.fill()
    drawing.beginPath()
    drawing.roundRect(pad + icon, height * 0.87, textWidth, height * 0.06, height * 0.03)
    drawing.fill()
    if (look.selected === true) {
      drawing.strokeStyle = look.colour
      drawing.lineWidth = height * 0.09
      drawing.beginPath()
      drawing.roundRect(2, 2, width - 4, height - 4, height / 2)
      drawing.stroke()
    }
  }
  drawing.fillStyle = dark ? TAG_INK.white : TAG_INK.text
  drawing.fillText(look.text, pad + icon, cy)
  return { width, height }
}

/** A mark to draw: what kind, where in the scene, in what colour, and whether it is shown at all. */
export interface MarkEntry {
  readonly glyph: ShapeGlyph
  readonly at: Vector3
  readonly colour: { readonly r: number; readonly g: number; readonly b: number }
  readonly shown: boolean
}

function pointMaterial(texture: Texture | null, sizePx: number, coloured: boolean): PointsMaterial {
  return new PointsMaterial({
    size: sizePx,
    sizeAttenuation: false,
    vertexColors: coloured,
    color: coloured ? "#ffffff" : "#ffffff",
    transparent: true,
    // Drawn over everything the place shows, and never hiding anything else in its turn.
    depthTest: false,
    depthWrite: false,
    map: texture,
    alphaTest: 0.02,
    fog: false,
  })
}

/** How many points a drawing of points holds to begin with; it is made again, to hold twice as many, when more are wanted. */
const LEAST_POINTS = 64

/** A drawing of points' buffers: where each point stands and what colour it is, as the drawing holds them. */
interface PointBuffers {
  readonly positions: Float32Array
  readonly colours: Float32Array
  readonly position: BufferAttribute
  /** Null for a drawing that is not coloured. */
  readonly colour: BufferAttribute | null
}

/** The buffers of a drawing of points, made again where they hold fewer than `wanted` points. */
function buffersOf(geometry: BufferGeometry, wanted: number, coloured: boolean): PointBuffers {
  const held = geometry.getAttribute("position") as BufferAttribute | undefined
  if (held !== undefined && held.array.length >= wanted * 3) {
    const colour = (geometry.getAttribute("color") as BufferAttribute | undefined) ?? null
    return { positions: held.array as Float32Array, colours: (colour?.array as Float32Array | undefined) ?? new Float32Array(0), position: held, colour }
  }
  // Made again, to hold what is wanted and twice what it held, and the least to begin with.
  const count = Math.max(wanted, LEAST_POINTS, ((held?.array.length ?? 0) / 3) * 2)
  const positions = new Float32Array(count * 3)
  const colours = new Float32Array(count * 3)
  const position = new BufferAttribute(positions, 3)
  geometry.setAttribute("position", position)
  const colour = coloured ? new BufferAttribute(colours, 3) : null
  if (colour !== null) {
    geometry.setAttribute("color", colour)
  }
  return { positions, colours, position, colour }
}

/**
 * Fills a drawing of points with the marks given, each a position and, where coloured, a colour.
 * The drawing keeps one buffer for where its points stand and one for their colours, and they are
 * written into again from one frame to the next: only where more points are wanted than they
 * hold are they made again.
 */
function fillPoints(geometry: BufferGeometry, marks: readonly MarkEntry[], coloured: boolean): void {
  const { positions, colours, position, colour } = buffersOf(geometry, Math.max(marks.length, 1), coloured)
  marks.forEach((mark, index) => {
    const at = index * 3
    positions[at] = mark.at.x
    positions[at + 1] = mark.at.y
    positions[at + 2] = mark.at.z
    colours[at] = mark.colour.r
    colours[at + 1] = mark.colour.g
    colours[at + 2] = mark.colour.b
  })
  position.needsUpdate = true
  if (colour !== null) {
    colour.needsUpdate = true
  }
  geometry.setDrawRange(0, marks.length)
}

/**
 * The marks of the nodes: for each kind of mark one drawing of its outlines and one of its
 * insides, so that every node of the place costs a dozen drawings whatever their number.
 */
export class MarkLayer {
  readonly group = new Group()
  readonly #layers = new Map<ShapeGlyph, { readonly outline: Points; readonly fill: Points; readonly outlineGeometry: BufferGeometry; readonly fillGeometry: BufferGeometry; readonly outlineMaterial: PointsMaterial; readonly fillMaterial: PointsMaterial }>()

  constructor(outlineOf: (glyph: ShapeGlyph) => Texture | null, fillOf: (glyph: ShapeGlyph) => Texture | null) {
    this.group.name = "marks"
    for (const glyph of SHAPE_GLYPHS) {
      const outlineGeometry = new BufferGeometry()
      const fillGeometry = new BufferGeometry()
      const outlineMaterial = pointMaterial(outlineOf(glyph), MARK_PX[glyph] + 2 * MARK_OUTLINE_PX, false)
      const fillMaterial = pointMaterial(fillOf(glyph), MARK_PX[glyph], true)
      const outline = new Points(outlineGeometry, outlineMaterial)
      const fill = new Points(fillGeometry, fillMaterial)
      for (const points of [outline, fill]) {
        points.frustumCulled = false
        points.renderOrder = 20
      }
      outline.name = `mark-outline-${glyph}`
      fill.name = `mark-${glyph}`
      this.#layers.set(glyph, { outline, fill, outlineGeometry, fillGeometry, outlineMaterial, fillMaterial })
      this.group.add(outline, fill)
    }
  }

  /** Draws one mark for each node given, where it stands and in its colour; none anywhere else. */
  set(marks: readonly MarkEntry[]): void {
    for (const [glyph, layer] of this.#layers) {
      const marksOf = marks.filter((mark) => mark.glyph === glyph && mark.shown)
      fillPoints(layer.outlineGeometry, marksOf, false)
      fillPoints(layer.fillGeometry, marksOf, true)
    }
  }

  /** Lets the pictures and the drawings go. */
  dispose(): void {
    for (const layer of this.#layers.values()) {
      for (const { geometry, material } of [
        { geometry: layer.outlineGeometry, material: layer.outlineMaterial },
        { geometry: layer.fillGeometry, material: layer.fillMaterial },
      ]) {
        geometry.dispose()
        material.map?.dispose()
        material.dispose()
      }
    }
    this.#layers.clear()
    this.group.clear()
  }
}

/** The dots of traffic that run along the access lines, one drawing for all of them. */
export class TrafficLayer {
  readonly points: Points
  readonly geometry = new BufferGeometry()
  readonly material: PointsMaterial
  /** Where the dot being written stands and what colour it is, lent to the writer of each frame. */
  readonly #position = new Vector3()
  readonly #colour = new Color()

  constructor(dot: Texture | null) {
    this.material = pointMaterial(dot, TRAFFIC_DOT_PX, true)
    this.material.opacity = 0.85
    this.points = new Points(this.geometry, this.material)
    this.points.frustumCulled = false
    this.points.renderOrder = 19
    this.points.name = "traffic"
    fillPoints(this.geometry, [], true)
  }

  /** Puts a dot at each place given. */
  set(at: readonly Vector3[], colours: readonly { readonly r: number; readonly g: number; readonly b: number }[]): void {
    this.write(at.length, (index, position, colour) => {
      position.copy(at[index] ?? this.#position)
      const given = colours[index] ?? { r: 1, g: 1, b: 1 }
      colour.setRGB(given.r, given.g, given.b)
    })
  }

  /**
   * Writes `count` dots: the one at each index is placed, and coloured, by `dot` into the two
   * vectors it is given. They are written into the buffers of the frame before, so that a scene
   * with dots running on its lines makes nothing anew from one frame to the next.
   */
  write(count: number, dot: (index: number, position: Vector3, colour: Color) => void): void {
    const { positions, colours, position, colour } = buffersOf(this.geometry, Math.max(count, 1), true)
    for (let index = 0; index < count; index += 1) {
      this.#position.set(0, 0, 0)
      this.#colour.set(1, 1, 1)
      dot(index, this.#position, this.#colour)
      const at = index * 3
      positions[at] = this.#position.x
      positions[at + 1] = this.#position.y
      positions[at + 2] = this.#position.z
      colours[at] = this.#colour.r
      colours[at + 1] = this.#colour.g
      colours[at + 2] = this.#colour.b
    }
    position.needsUpdate = true
    if (colour !== null) {
      colour.needsUpdate = true
    }
    this.geometry.setDrawRange(0, count)
  }

  /** Lets the picture and the drawing go. */
  dispose(): void {
    this.geometry.dispose()
    this.material.map?.dispose()
    this.material.dispose()
  }
}

/** A tag as it is drawn: its picture, where it is anchored in the place, its size in pixels of the page, and where the camera last saw it. */
interface DrawnTag {
  readonly key: string
  readonly sprite: Sprite
  readonly pixels: { readonly width: number; readonly height: number }
  anchor: Vector3
  /** Where its middle lies as the camera last saw it; null before the camera has, and while the tag is behind the camera. */
  onPage: OnPage | null
}

/** A tag to draw. */
export interface TagEntry {
  /** What the tag names; a tag of the same key is drawn again rather than made anew. */
  readonly key: string
  /** The point of the place the tag stands over. */
  readonly anchor: Vector3
  readonly texture: Texture | null
  readonly pixels: { readonly width: number; readonly height: number }
}

/** Where a tag is drawn on the page, in pixels of the page: its top left corner and its size. */
export interface TagRect {
  readonly left: number
  readonly top: number
  readonly width: number
  readonly height: number
}

/** A tag's middle as the camera last saw it: in the renderer's own normalised coordinates, and how far in front of the camera it is. */
interface OnPage {
  readonly x: number
  readonly y: number
  readonly depth: number
}

/** The tags that name what is in the place, each a size in pixels whatever its distance. */
export class TagLayer {
  readonly group = new Group()
  readonly #tags = new Map<string, DrawnTag>()
  /** Two points lent to the layout, so that it makes none from one tag to the next. */
  readonly #seen = new Vector3()
  readonly #projected = new Vector3()

  constructor() {
    this.group.name = "tags"
  }

  /** The tags to draw; a tag whose picture has not changed keeps its drawing. */
  set(tags: readonly TagEntry[]): void {
    const wanted = new Map(tags.map((tag) => [tag.key, tag] as const))
    for (const [key, tag] of this.#tags) {
      if (!wanted.has(key)) {
        this.#release(key, tag)
      }
    }
    for (const tag of tags) {
      const drawn = this.#tags.get(tag.key)
      if (drawn !== undefined && drawn.sprite.material.map === tag.texture) {
        drawn.anchor.copy(tag.anchor)
        continue
      }
      if (drawn !== undefined) {
        this.#release(tag.key, drawn)
      }
      const material = new SpriteMaterial({ map: tag.texture, transparent: true, sizeAttenuation: false, depthTest: false, depthWrite: false, fog: false })
      const sprite = new Sprite(material)
      sprite.name = tag.key
      sprite.renderOrder = 21
      this.group.add(sprite)
      this.#tags.set(tag.key, { key: tag.key, sprite, anchor: tag.anchor.clone(), pixels: tag.pixels, onPage: null })
    }
  }

  /** Takes away every tag whose key begins with `prefix`. */
  without(prefix: string): void {
    for (const [key, tag] of this.#tags) {
      if (key.startsWith(prefix)) {
        this.#release(key, tag)
      }
    }
  }

  #release(key: string, tag: DrawnTag): void {
    this.group.remove(tag.sprite)
    tag.sprite.material.map?.dispose()
    tag.sprite.material.dispose()
    this.#tags.delete(key)
  }

  /** The keys of the tags drawn now. */
  keys(): string[] {
    return [...this.#tags.keys()]
  }

  /** The key of the tag drawn at a point of the scene, or null where none is. */
  keyAt(point: Vector3): string | null {
    for (const [key, tag] of this.#tags) {
      if (tag.sprite.position.distanceTo(point) < 1e-6) {
        return key
      }
    }
    return null
  }

  /**
   * Stands each tag over its anchor by so many pixels, as the camera sees it: a tag is as wide,
   * and as far above its anchor, on the page whether the anchor is near or across the park.
   * Where each tag's middle then lies on the page is kept, so that the tag can be found again
   * by a pixel a person clicks.
   */
  layout(camera: PerspectiveCamera, heightPx: number): void {
    if (heightPx <= 0) {
      return
    }
    // A sprite the camera does not shrink with distance covers, for each unit of its scale, one
    // share of the view's height however far it is: so many units make one pixel of the page.
    const unitsPerPixel = (2 * Math.tan(((camera.fov / 2) * Math.PI) / 180)) / heightPx
    for (const tag of this.#tags.values()) {
      // Its place in the scene is another matter: to stand so many pixels over its anchor, it is
      // lifted by as much of the world as those pixels cover at the anchor's distance.
      const worldPerPixel = (unitsPerPixel * camera.position.distanceTo(tag.anchor)) / 2
      tag.sprite.position.copy(tag.anchor).setY(tag.anchor.y + worldPerPixel * (TAG_HEIGHT_PX + 12))
      tag.sprite.scale.set(unitsPerPixel * tag.pixels.width, unitsPerPixel * tag.pixels.height, 1)
      // In front of the camera, its middle is where the renderer puts it; behind the camera it
      // is on no page, whatever a projection of it may say.
      tag.onPage = null
      this.#seen.copy(tag.sprite.position).applyMatrix4(camera.matrixWorldInverse)
      if (this.#seen.z < 0) {
        this.#projected.copy(tag.sprite.position).project(camera)
        tag.onPage = { x: this.#projected.x, y: this.#projected.y, depth: -this.#seen.z }
      }
    }
  }

  /** The rectangle of a page `widthPx` by `heightPx` a tag is drawn in, as the camera last saw it; null where no tag of that key is drawn in front of the camera. */
  rectOf(key: string, widthPx: number, heightPx: number): TagRect | null {
    const tag = this.#tags.get(key)
    if (tag === undefined || tag.onPage === null) {
      return null
    }
    // The renderer draws the tag as many pixels wide and high as it was made, wherever it stands.
    return {
      left: ((tag.onPage.x + 1) / 2) * widthPx - tag.pixels.width / 2,
      top: ((1 - tag.onPage.y) / 2) * heightPx - tag.pixels.height / 2,
      width: tag.pixels.width,
      height: tag.pixels.height,
    }
  }

  /**
   * How far a pixel of a page lies outside the tag of a key — nothing where it lies inside —
   * in pixels of the page; null where no tag of that key is drawn in front of the camera.
   */
  distanceTo(key: string, pixelX: number, pixelY: number, widthPx: number, heightPx: number): number | null {
    const rect = this.rectOf(key, widthPx, heightPx)
    if (rect === null) {
      return null
    }
    return Math.max(rect.left - pixelX, pixelX - (rect.left + rect.width), rect.top - pixelY, pixelY - (rect.top + rect.height), 0)
  }

  /**
   * The key of the tag drawn at a pixel of a page, or within `marginPx` of one; where several
   * are, the nearest to the camera, which is drawn over the others. Null where none is.
   */
  keyAtPixel(pixelX: number, pixelY: number, widthPx: number, heightPx: number, marginPx = 0): string | null {
    let nearest: { readonly key: string; readonly depth: number } | null = null
    for (const tag of this.#tags.values()) {
      const outside = this.distanceTo(tag.key, pixelX, pixelY, widthPx, heightPx)
      const depth = tag.onPage?.depth ?? 0
      if (outside === null || outside > marginPx || (nearest !== null && nearest.depth <= depth)) {
        continue
      }
      nearest = { key: tag.key, depth }
    }
    return nearest?.key ?? null
  }

  /** Lets the pictures and the drawings go. */
  dispose(): void {
    for (const [key, tag] of this.#tags) {
      this.#release(key, tag)
    }
    this.group.clear()
  }
}
