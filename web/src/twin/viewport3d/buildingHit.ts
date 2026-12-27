/**
 * Which body of the place a line of sight meets first, worked out by arithmetic on the bodies
 * themselves rather than by asking the graphics card. The scene draws the walls of three hundred
 * buildings as a handful of merged drawings, so a ray cast at what is drawn could not say which
 * building it met; this can, and it costs nothing to ask on every movement of the pointer.
 *
 * A box is met by the slab method in its own frame, turned as the body is turned; a cylinder is
 * met as a box as wide as it is round, which is within a hair of the truth for the poles and
 * silos a venue holds. Nothing here knows Three.js beyond its vectors and matrices.
 */

import { Matrix4, Vector3 } from "three"
import type { SceneObstacle } from "../shared/twinScene"
import { worldOf } from "./axes"

/**
 * How far along a ray the body is first met, in metres, or null where the ray passes it by. The
 * ray starts at `origin` and runs in `direction`, a unit vector in the scene's axes.
 */
export function distanceThroughBox(obstacle: SceneObstacle, origin: Vector3, direction: Vector3): number | null {
  // A body's size is the venue's: its extent east to west, north to south, and its height.
  const [width, depth, height] = obstacle.size
  if (!(width > 0 && height > 0 && depth > 0)) {
    return null
  }
  const [x, y, z] = obstacle.position
  const centre = new Vector3(x, z + height / 2, -y)
  const turn = new Matrix4().makeRotationY(-(obstacle.yawDeg * Math.PI) / 180)
  const start = origin.clone().sub(centre).applyMatrix4(turn)
  const along = direction.clone().applyMatrix4(new Matrix4().copy(turn).extractRotation(turn))
  const half = [width / 2, height / 2, depth / 2]
  const axes: readonly (readonly [number, number])[] = [
    [start.x, along.x],
    [start.y, along.y],
    [start.z, along.z],
  ]
  let near = -Infinity
  let far = Infinity
  axes.forEach(([at, step], index) => {
    const reach = half[index] ?? 0
    if (Math.abs(step) < 1e-9) {
      // The ray runs parallel to this pair of faces: it must already lie between them.
      if (at < -reach || at > reach) {
        near = Infinity
      }
      return
    }
    const first = (-reach - at) / step
    const second = (reach - at) / step
    near = Math.max(near, Math.min(first, second))
    far = Math.min(far, Math.max(first, second))
  })
  if (near > far || far < 0) {
    return null
  }
  return Math.max(near, 0)
}

/**
 * The first body of the place a ray meets, among the boxes and cylinders, by its id: the one
 * met nearest, where it is met before `far` metres along the ray.
 */
export function firstBoxHit(obstacles: readonly SceneObstacle[], origin: Vector3, direction: Vector3, far = Infinity): string | null {
  let best: { readonly id: string; readonly at: number } | null = null
  for (const obstacle of obstacles) {
    if (obstacle.shape === "polygon") {
      continue
    }
    const at = distanceThroughBox(obstacle, origin, direction)
    if (at !== null && at < far && (best === null || at < best.at)) {
      best = { id: obstacle.id, at }
    }
  }
  return best?.id ?? null
}

/** The body a point of the place stands on top of, if any: the highest body whose footprint holds the point and whose top is at or under it. */
export function bodyUnder(obstacles: readonly SceneObstacle[], point: Vector3): SceneObstacle | null {
  let under: { readonly obstacle: SceneObstacle; readonly top: number } | null = null
  for (const obstacle of obstacles) {
    const z = obstacle.position[2]
    const [width, depth, height] = obstacle.size
    if (!(width > 0 && height > 0 && depth > 0) || z + height > point.y + 0.01) {
      continue
    }
    const local = point.clone().sub(worldOf(obstacle.position)).applyMatrix4(new Matrix4().makeRotationY(-(obstacle.yawDeg * Math.PI) / 180))
    const inside =
      obstacle.shape === "polygon"
        ? (obstacle.footprint ?? []).length >= 3 && pointInPolygon([point.x, -point.z], obstacle.footprint ?? [])
        : Math.abs(local.x) <= width / 2 && Math.abs(local.z) <= depth / 2
    if (inside && (under === null || z + height > under.top)) {
      under = { obstacle, top: z + height }
    }
  }
  return under?.obstacle ?? null
}

/** Whether a point lies inside a polygon, by the crossings of a ray cast from it. */
function pointInPolygon(point: readonly [number, number], polygon: ReadonlyArray<readonly [number, number]>): boolean {
  let inside = false
  for (let index = 0, previous = polygon.length - 1; index < polygon.length; previous = index, index += 1) {
    const [xi, yi] = polygon[index]!
    const [xj, yj] = polygon[previous]!
    if (yi! > point[1] !== yj! > point[1] && point[0] < ((xj! - xi!) * (point[1] - yi!)) / (yj! - yi!) + xi!) {
      inside = !inside
    }
  }
  return inside
}
