/**
 * How a point of the venue becomes a point of the scene, and back. The venue's x runs east, its
 * y north and its z up; the scene's y is up and its z runs south, so that north runs away from a
 * camera that stands south of the place and looks at it.
 */

import { Vector3 } from "three"
import type { Vec3 } from "../api/types"

/** A point of the venue in the scene's axes. */
export function worldOf(point: Vec3): Vector3 {
  return new Vector3(point[0], point[2], -point[1])
}

/** A point of the scene's axes back in the venue's. */
export function venueOf(point: Vector3): Vec3 {
  return [point.x, -point.z, point.y]
}
