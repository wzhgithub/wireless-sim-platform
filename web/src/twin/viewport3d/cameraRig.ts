/**
 * Where the camera of the 3D viewport stands, as arithmetic on a place (features 8, 9 and 10).
 *
 * A view of the place is a pose: where the camera is, and which point of the place it looks at.
 * Each of the four named views is a pose worked out from the place's bounds, so that it frames
 * the whole place whatever its size — a room or a corridor thirteen kilometres long. A flight
 * from one pose to another is the same pose worked out again and again along the way. Nothing
 * here knows Three.js: the scene turns a pose into its own camera.
 */

import type { CameraPresetId } from "../shared/cameraPresets"
import type { SceneBounds } from "../shared/twinScene"
import type { Vec3 } from "../api/types"

/** A view of the place: where the camera stands, and the point of the place it looks at, both in the venue's metres. */
export interface CameraPose {
  readonly position: Vec3
  readonly target: Vec3
}

/** How long a flight from one view to another takes, in seconds. */
export const FLIGHT_SECONDS = 1.2

/** The longer of a place's two sides on the ground. */
export const reachOf = (bounds: SceneBounds): number =>
  Math.max(bounds.maxX - bounds.minX, bounds.maxY - bounds.minY, 1e-6)

/** The middle of a place: its centre on the ground and halfway up. */
function centreOf(bounds: SceneBounds): Vec3 {
  return [
    (bounds.minX + bounds.maxX) / 2,
    (bounds.minY + bounds.maxY) / 2,
    (bounds.minZ + bounds.maxZ) / 2,
  ]
}

/** How far the camera stands from a node it follows: near enough to read it by, and never far. */
function followDistance(bounds: SceneBounds): number {
  return Math.min(40, Math.max(6, reachOf(bounds) * 0.08))
}

/** The pose that looks at one node from behind and above it, with the place's north away from the camera. */
export function followPose(node: Vec3, bounds: SceneBounds): CameraPose {
  const distance = followDistance(bounds)
  return {
    position: [node[0], node[1] - distance * 0.8, node[2] + distance * 0.6],
    target: node,
  }
}

/** The pose that comes close to one node to show a person where it is. */
export function focusPose(node: Vec3, bounds: SceneBounds): CameraPose {
  const distance = Math.min(12, Math.max(4, reachOf(bounds) * 0.05))
  // From the south-east and above: three faces of a mark are seen at once.
  const along = [0.5, -0.8, 0.5] as const
  const length = Math.hypot(along[0], along[1], along[2])
  return {
    position: [
      node[0] + (distance * along[0]) / length,
      node[1] + (distance * along[1]) / length,
      node[2] + (distance * along[2]) / length,
    ],
    target: node,
  }
}

/** The pose of one of the named views of a place. The follow view needs the node to follow. */
export function poseForPreset(preset: CameraPresetId, bounds: SceneBounds, followed: Vec3 | null = null): CameraPose {
  const centre = centreOf(bounds)
  const reach = reachOf(bounds)
  switch (preset) {
    case "top-down":
      return { position: [centre[0], centre[1], bounds.maxZ + reach * 0.9], target: [centre[0], centre[1], bounds.minZ] }
    case "follow":
      return followPose(followed ?? centre, bounds)
    case "corner":
      return {
        position: [bounds.minX - reach * 0.12, bounds.minY - reach * 0.12, bounds.maxZ + reach * 0.3],
        target: centre,
      }
    default:
      return { position: [centre[0], centre[1] - reach * 0.85, bounds.maxZ + reach * 0.7], target: centre }
  }
}

/** The share of the way between 0 and 1 a flight has gone: it starts and ends at rest, and does not jump. */
export function easeOfFlight(t: number): number {
  return t * t * (3 - 2 * t)
}

/** The pose a flight has reached `t` of the way from one pose to another, with 0 at the start and 1 at the end. */
export function interpolatePose(from: CameraPose, to: CameraPose, t: number): CameraPose {
  const eased = easeOfFlight(Math.min(1, Math.max(0, t)))
  const between = (start: Vec3, end: Vec3): Vec3 => [
    start[0] + (end[0] - start[0]) * eased,
    start[1] + (end[1] - start[1]) * eased,
    start[2] + (end[2] - start[2]) * eased,
  ]
  return { position: between(from.position, to.position), target: between(from.target, to.target) }
}

/**
 * Where a view is looking, as a compass reads it: the degrees clockwise from the place's north
 * (its larger y), so that 0 looks north and 90 east.
 */
export function azimuthOf(pose: CameraPose): number {
  const alongX = pose.target[0] - pose.position[0]
  const alongY = pose.target[1] - pose.position[1]
  if (alongX === 0 && alongY === 0) {
    return 0
  }
  return ((Math.atan2(alongX, alongY) * 180) / Math.PI + 360) % 360
}
