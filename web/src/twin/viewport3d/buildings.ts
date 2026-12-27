/**
 * The buildings of the place as the scene draws them: solid walls with a facade that repeats
 * floor by floor and column by column, a roof slab, and what stands on the roof. The walls of
 * every building that shares a look are merged into one drawing, so that the park's 312
 * buildings cost as few drawings as it has looks, and its roofs and their furniture one each.
 *
 * Each building's walls carry their own measure in their texture coordinates — so many columns
 * across, so many floors up, each whole — and the picture of one tile is repeated along them.
 * Nothing is transparent: a building is a body.
 */

import { BoxGeometry, BufferGeometry, CylinderGeometry, ExtrudeGeometry, Float32BufferAttribute, Matrix4, Mesh, MeshLambertMaterial, Quaternion, Shape, ShapeGeometry, Vector3 } from "three"
import type { Object3D, Texture } from "three"
import { mergeGeometries } from "three/examples/jsm/utils/BufferGeometryUtils.js"
import type { SceneObstacle } from "../shared/twinScene"
import { FLOOR_HEIGHT_M, WINDOW_COLUMN_M, facadeStyleOf, facadeTilesOf, hashOf } from "./facades"
import type { FacadeStyle } from "./facades"
import { PLACE_COLOURS } from "./placeColours"
import type { PlaceColours } from "./placeColours"

/** The pictures the walls and roofs are drawn from, where a canvas could be painted; none where one could not. */
export interface BuildingTextures {
  readonly facades: Readonly<Partial<Record<FacadeStyle, Texture>>>
  readonly roof: Texture | null
}

/** The plain colours a wall falls back on where its picture could not be painted: the wall of each look. */
const WALL_COLOURS: Readonly<Record<FacadeStyle, string>> = {
  glass: "#3d4f60",
  "glass-light": "#7d93a2",
  metal: "#b7bcc0",
  "metal-dark": "#7c858b",
  concrete: "#d6d3cb",
  "concrete-warm": "#dccfb8",
  "concrete-band": "#cfcdc6",
  wood: "#b98d62",
}

/** No pictures to draw the walls from: they are drawn in their plain colours. */
const NO_TEXTURES: BuildingTextures = { facades: {}, roof: null }

/** What the scene built of the place's buildings. */
export interface BuiltBuildings {
  /** The walls of every building, one mesh for each look they were given. */
  readonly facades: Mesh[]
  /** Every roof, in one mesh. */
  readonly roofs: Mesh | null
  /** What stands on the roofs, in one mesh. */
  readonly roofFurniture: Mesh | null
  /** The bodies that are neither boxes nor polygons — poles and silos — in one mesh. */
  readonly solids: Mesh | null
  /** The look each building's walls were given, by the building's id. */
  readonly styleOf: ReadonlyMap<string, FacadeStyle>
  /** How many buildings were built. */
  readonly count: number
}

/** Everything the scene built of the buildings, in the order a caller may add them to a scene. */
export function builtObjects(built: BuiltBuildings): Object3D[] {
  return [...built.facades, built.roofs, built.roofFurniture, built.solids].filter((object): object is Mesh => object !== null)
}

/**
 * The four walls of a box of `width`, `height` and `depth`, standing on the ground and centred
 * where it is: each with as many columns of windows across it and as many floors up it as make
 * whole ones at the drawn size.
 */
function wallGeometry(width: number, height: number, depth: number): BufferGeometry {
  const w = width / 2
  const d = depth / 2
  const acrossWidth = facadeTilesOf(width, height)
  const acrossDepth = facadeTilesOf(depth, height)
  // Each wall's corners from the ground up, counter-clockwise as seen from outside.
  const walls = [
    { corners: [[w, 0, d], [w, 0, -d], [w, height, -d], [w, height, d]], normal: [1, 0, 0], tiles: acrossDepth },
    { corners: [[-w, 0, -d], [-w, 0, d], [-w, height, d], [-w, height, -d]], normal: [-1, 0, 0], tiles: acrossDepth },
    { corners: [[-w, 0, d], [w, 0, d], [w, height, d], [-w, height, d]], normal: [0, 0, 1], tiles: acrossWidth },
    { corners: [[w, 0, -d], [-w, 0, -d], [-w, height, -d], [w, height, -d]], normal: [0, 0, -1], tiles: acrossWidth },
  ] as const
  const positions: number[] = []
  const normals: number[] = []
  const uvs: number[] = []
  const indices: number[] = []
  walls.forEach((wall, wallIndex) => {
    const base = wallIndex * 4
    for (const corner of wall.corners) {
      positions.push(...corner)
      normals.push(...wall.normal)
    }
    // The picture of a tile is read once for each column across and each floor up.
    uvs.push(0, 0, wall.tiles.columns, 0, wall.tiles.columns, wall.tiles.floors, 0, wall.tiles.floors)
    indices.push(base, base + 1, base + 2, base, base + 2, base + 3)
  })
  const geometry = new BufferGeometry()
  geometry.setAttribute("position", new Float32BufferAttribute(positions, 3))
  geometry.setAttribute("normal", new Float32BufferAttribute(normals, 3))
  geometry.setAttribute("uv", new Float32BufferAttribute(uvs, 2))
  geometry.setIndex(indices)
  return geometry
}

/** The top of a box, where the roof's picture is read in tiles eight metres square. */
function capGeometry(width: number, height: number, depth: number): BufferGeometry {
  const w = width / 2
  const d = depth / 2
  const positions = [-w, height, d, w, height, d, w, height, -d, -w, height, -d]
  const uvs = [0, 0, width / 8, 0, width / 8, depth / 8, 0, depth / 8]
  const geometry = new BufferGeometry()
  geometry.setAttribute("position", new Float32BufferAttribute(positions, 3))
  geometry.setAttribute("normal", new Float32BufferAttribute([0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1, 0], 3))
  geometry.setAttribute("uv", new Float32BufferAttribute(uvs, 2))
  // Corner by corner from the south-west, round counter-clockwise as seen from above.
  geometry.setIndex([0, 1, 2, 0, 2, 3])
  return geometry
}

/** The walls of a polygon building risen from the ground by its height, with the picture of a tile read along its outline and up its height, in metres. */
function polygonWalls(obstacle: SceneObstacle, height: number): BufferGeometry | null {
  const footprint = obstacle.footprint
  if (footprint === null || footprint.length < 3) {
    return null
  }
  // Three's extrusion runs along z; the place's height is the scene's y, and its north the scene's −z.
  const geometry = new ExtrudeGeometry(shapeOf(obstacle), { depth: height, bevelEnabled: false })
  geometry.rotateX(-Math.PI / 2)
  const uv = geometry.getAttribute("uv") as Float32BufferAttribute
  for (let index = 0; index < uv.count; index += 1) {
    uv.setXY(index, uv.getX(index) / WINDOW_COLUMN_M, uv.getY(index) / FLOOR_HEIGHT_M)
  }
  return geometry
}

/** The body of a polygon building — its walls risen from the ground and its roof — as one geometry, for a ray to be asked about; its walls read the picture of a tile in metres. */
export function polygonBody(obstacle: SceneObstacle): BufferGeometry | null {
  const height = obstacle.size[2]
  const walls = polygonWalls(obstacle, height)
  if (walls === null) {
    return null
  }
  const cap = new ShapeGeometry(shapeOf(obstacle))
  cap.rotateX(-Math.PI / 2)
  cap.translate(0, height, 0)
  const roof = cap.toNonIndexed()
  cap.dispose()
  return mergeGeometries([walls, roof], false)
}

/** The outline of a polygon body, as a shape Three extrudes. */
function shapeOf(obstacle: SceneObstacle): Shape {
  const shape = new Shape()
  ;(obstacle.footprint ?? []).forEach(([x, y], index) => (index === 0 ? shape.moveTo(x, y) : shape.lineTo(x, y)))
  shape.closePath()
  return shape
}

/** Where a body stands and how it is turned, as the scene places it. */
export function placementOf(obstacle: SceneObstacle, lift = 0): Matrix4 {
  const [x, y, z] = obstacle.position
  return new Matrix4().compose(
    new Vector3(x, z + lift, -y),
    new Quaternion().setFromAxisAngle(new Vector3(0, 1, 0), (obstacle.yawDeg * Math.PI) / 180),
    new Vector3(1, 1, 1),
  )
}

/** What stands on one roof, by the building's own name: one to three boxes of plant, never at its edge. */
export function roofFurnitureOf(obstacle: SceneObstacle): { readonly at: readonly [number, number, number]; readonly size: readonly [number, number, number] }[] {
  const [width, depth, height] = obstacle.size
  if (Math.min(width, depth) < 9 || height < 3) {
    return []
  }
  const hash = hashOf(obstacle.id)
  return Array.from({ length: 1 + (hash % 3) }, (_, index) => {
    const bits = hashOf(`${obstacle.id}/${index}`)
    const across = 2 + (bits % 31) / 10
    const along = 2 + ((bits >>> 5) % 31) / 10
    const tall = 1.2 + ((bits >>> 10) % 17) / 10
    const roomX = Math.max(0, width - across - 6)
    const roomZ = Math.max(0, depth - along - 6)
    return {
      at: [(((bits >>> 15) % 1000) / 1000) * roomX - roomX / 2, height + tall / 2, (((bits >>> 20) % 1000) / 1000) * roomZ - roomZ / 2],
      size: [across, tall, along],
    }
  })
}

/** Merges geometries into one mesh with the material given, and lets the single ones go; null where there were none. */
function merged(geometries: readonly BufferGeometry[], material: MeshLambertMaterial, name: string): Mesh | null {
  if (geometries.length === 0) {
    return null
  }
  const merged = geometries.length === 1 ? geometries[0]! : mergeGeometries([...geometries], false)
  if (geometries.length > 1) {
    for (const geometry of geometries) {
      geometry.dispose()
    }
  }
  const mesh = new Mesh(merged, material)
  mesh.name = name
  mesh.castShadow = true
  mesh.receiveShadow = true
  return mesh
}

/**
 * Builds every body of the place: its buildings with their walls, roofs and what stands on the
 * roofs, and the poles and silos among them. The walls are merged by look.
 */
export function buildBuildings(obstacles: readonly SceneObstacle[], textures: BuildingTextures = NO_TEXTURES, colours: PlaceColours = PLACE_COLOURS): BuiltBuildings {
  const styleOf = new Map<string, FacadeStyle>()
  const wallsByStyle = new Map<FacadeStyle, BufferGeometry[]>()
  const caps: BufferGeometry[] = []
  const slabs: BufferGeometry[] = []
  const furniture: BufferGeometry[] = []
  const solids: BufferGeometry[] = []
  let count = 0

  for (const obstacle of obstacles) {
    // A body's size is the venue's: its extent east to west, north to south, and its height.
    const [width, depth, height] = obstacle.size
    if (!(width > 0 && height > 0 && depth > 0)) {
      continue
    }
    const style = facadeStyleOf(obstacle.material, obstacle.id)
    styleOf.set(obstacle.id, style)
    count += 1
    const place = placementOf(obstacle)
    if (obstacle.shape === "polygon") {
      const walls = polygonWalls(obstacle, height)
      if (walls !== null) {
        wallsByStyle.set(style, [...(wallsByStyle.get(style) ?? []), walls.applyMatrix4(place)])
      }
      continue
    }
    if (obstacle.shape === "cylinder") {
      solids.push(new CylinderGeometry(width / 2, width / 2, height, 16).applyMatrix4(place))
      continue
    }
    // The walls of a polygon come unindexed; the box's walls are made the same, so that both merge.
    wallsByStyle.set(style, [...(wallsByStyle.get(style) ?? []), wallGeometry(width, height, depth).applyMatrix4(place).toNonIndexed()])
    // The roof: the top of the walls in gravel, and a slab set on it a little above them, short of its edge.
    caps.push(capGeometry(width, height, depth).applyMatrix4(place))
    const slabHeight = 0.4
    const slab = new BoxGeometry(Math.max(width - 1.2, 0.2), slabHeight, Math.max(depth - 1.2, 0.2))
    slab.translate(0, height + slabHeight / 2, 0)
    slabs.push(slab.applyMatrix4(place))
    for (const item of roofFurnitureOf(obstacle)) {
      const box = new BoxGeometry(...item.size)
      box.translate(...item.at)
      furniture.push(box.applyMatrix4(place))
    }
  }

  const roofMaterial = (): MeshLambertMaterial => new MeshLambertMaterial({ color: textures.roof === null ? colours.roof : "#ffffff", map: textures.roof ?? null })
  return {
    facades: [...wallsByStyle].map(([style, walls]) => {
      const texture = textures.facades[style]
      const material = new MeshLambertMaterial({ color: texture === undefined ? WALL_COLOURS[style] : "#ffffff", map: texture ?? null })
      return merged(walls, material, `walls-${style}`) ?? new Mesh(new BufferGeometry(), material)
    }),
    roofs: merged([...caps, ...slabs], roofMaterial(), "roofs"),
    roofFurniture: merged(furniture, new MeshLambertMaterial({ color: colours.roofFurniture }), "roof-furniture"),
    solids: merged(solids, new MeshLambertMaterial({ color: WALL_COLOURS.metal }), "solids"),
    styleOf,
    count,
  }
}
