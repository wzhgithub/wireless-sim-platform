/**
 * Where the camera of the 3D viewport stands, as arithmetic on a place (features 8, 9 and 10).
 *
 * A view of the place is a pose: where the camera is, and which point of the place it looks at.
 * Each of the named views is a pose worked out from the place's bounds — and, for the street
 * and the water, from where the place has them — so that it frames the place whatever its size:
 * a room or a corridor thirteen kilometres long. The point looked at is kept inside the place,
 * and each view keeps the camera within a distance of it. A flight from one pose to another is
 * the same pose worked out again and again along the way. Nothing here knows Three.js: the
 * scene turns a pose into its own camera.
 */

import type { CameraPresetId, CameraView } from "../shared/cameraPresets"
export type { CameraView }
import type { SceneBounds, TwinScene } from "../shared/twinScene"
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

/** What a place offers to look at beyond its bounds: where its streets and its water are. */
export interface SceneLandmarks {
  /** The middle of a street of the place and the way the street runs, for the street view; null where it has none. */
  readonly street: { readonly centre: Vec3; readonly along: readonly [number, number] } | null
  /** The middle of the place's water and half of how far it runs across, for the river view; null where there is none. */
  readonly river: { readonly centre: Vec3; readonly halfAcross: number } | null
}

const NO_LANDMARKS: SceneLandmarks = { street: null, river: null }

/** The landmarks of a scene, from its scenery: the first street it lists and its water. */
export function landmarksOf(scene: TwinScene): SceneLandmarks {
  const items = scene.scenery
  const road = items.find((item) => item.kind === "road")
  const water = items.find((item) => item.kind === "river")
  const middleOf = (item: (typeof items)[number]): Vec3 => {
    if (item.size[0] > 0 || item.size[1] > 0) {
      return item.position
    }
    const points = item.points
    const middle = points[Math.floor(points.length / 2)] ?? points[0]
    return middle === undefined ? item.position : [middle[0], middle[1], item.position[2]]
  }
  // The way a street runs: along its longer side where the venue gives it as a rectangle, along
  // its first stretch where it gives it as a line.
  const runsAlong = (item: (typeof items)[number]): readonly [number, number] => {
    const first = item.points[0]
    const second = item.points[1]
    if (!(item.size[0] > 0 || item.size[1] > 0) && first !== undefined && second !== undefined) {
      const length = Math.hypot(second[0] - first[0], second[1] - first[1]) || 1
      return [(second[0] - first[0]) / length, (second[1] - first[1]) / length]
    }
    return item.size[0] >= item.size[1] ? [1, 0] : [0, 1]
  }
  return {
    street: road === undefined ? null : { centre: middleOf(road), along: runsAlong(road) },
    river: water === undefined ? null : { centre: middleOf(water), halfAcross: water.size[1] / 2 },
  }
}

/** The point of the place nearest to one that may lie outside it: the camera never looks past the place. */
export function clampTarget(bounds: SceneBounds, point: Vec3): Vec3 {
  return [
    Math.min(bounds.maxX, Math.max(bounds.minX, point[0])),
    Math.min(bounds.maxY, Math.max(bounds.minY, point[1])),
    Math.min(bounds.maxZ, Math.max(bounds.minZ, point[2])),
  ]
}

/**
 * How far the camera stands from the middle of the place to show the whole of it. A room is
 * shown whole from a little further than its longer side. A great park is shown from much
 * nearer than its whole extent, as the reference pages show theirs: its core fills the view,
 * and the backdrop around it fades into the sky.
 */
export function overviewDistance(reach: number): number {
  const near = 300
  const far = 1200
  if (reach <= near) {
    return reach * 1.1
  }
  if (reach >= far) {
    return reach * 0.42
  }
  const share = (reach - near) / (far - near)
  return reach * (1.1 + (0.42 - 1.1) * share)
}

/** How near and how far the camera stands from what it looks at in a view, in metres. */
export function distanceRangeOf(view: CameraView, reach: number): readonly [number, number] {
  switch (view) {
    case "top-down":
      return [reach * 0.5, reach * 1.8]
    case "follow":
      return [4, 12]
    case "street":
      return [30, 140]
    case "riverside":
      // Its least is the water's own breadth away: a narrow stream in a small place is looked at from near.
      return [8, 560]
    case "corner":
      return [reach * 0.5, reach * 2]
    case "focus":
      return [4, 12]
    default:
      return [overviewDistance(reach) * 0.7, reach * 2.4]
  }
}

const between = (value: number, low: number, high: number): number => Math.min(high, Math.max(low, value))

/** The pose that stands `distance` from a point, back along a direction and up from the ground. */
function poseFrom(target: Vec3, distance: number, along: readonly [number, number, number], ground: number): CameraPose {
  const length = Math.hypot(along[0], along[1], along[2])
  return {
    position: [
      target[0] + (distance * along[0]) / length,
      target[1] + (distance * along[1]) / length,
      Math.max(target[2], ground) + (distance * along[2]) / length,
    ],
    target,
  }
}

/** The middle of a place: its centre on the ground and halfway up. */
function centreOf(bounds: SceneBounds): Vec3 {
  return [
    (bounds.minX + bounds.maxX) / 2,
    (bounds.minY + bounds.maxY) / 2,
    (bounds.minZ + bounds.maxZ) / 2,
  ]
}

/** How far the camera stands from a node it follows: near enough to see the body under its mark, as the reference pages follow a walker, and never far. */
function followDistance(bounds: SceneBounds): number {
  return between(reachOf(bounds) * 0.02, 5, 12)
}

/** The pose that looks at one node from behind and above it, with the place's north away from the camera. */
function followPoseBehind(node: Vec3, bounds: SceneBounds): CameraPose {
  return poseFrom(clampTarget(bounds, node), followDistance(bounds), [0, -0.8, 0.6], bounds.minZ)
}

/**
 * How a camera stands about the one node it looks at. The camera, the node and the point looked
 * at lie on one line across the ground, along the compass bearing {@link TrailingStance.bearingDeg};
 * heights are measured from where the node is reported, which for a terminal is the height of its
 * antenna — a walker's phone, a car's roof.
 */
export interface TrailingStance {
  /** Which way the camera looks, in degrees clockwise from the place's north; it stands behind the node on that line. */
  readonly bearingDeg: number
  /** How far behind the node the camera stands, across the ground. */
  readonly behindM: number
  /** How far over the node's reported place the camera is. */
  readonly overM: number
  /** How far ahead of the node the point looked at is, across the ground; nothing where the camera looks at the node itself. */
  readonly aheadM: number
  /** How far over the node's reported place the point looked at is. */
  readonly liftM: number
}

/** How far a chase camera stands from the node it follows, as the reference page's walk camera stands from its walker. */
export const CHASE_DISTANCE_M = 6

/** How far the chase camera's line of sight falls from the horizon towards the walker's torso: about eleven degrees. */
const CHASE_FALL_RAD = 0.194

/** How far ahead of the node the chase camera looks, so that the walker stands a little below the middle of the view and the way onward fills the rest. */
const CHASE_AHEAD_M = 1.5

/** How far a walker's phone — where the node is reported — is held over the torso. */
const PHONE_OVER_TORSO_M = 0.5

const toRadians = (degrees: number): number => (degrees * Math.PI) / 180

/**
 * The pose of a camera that stands `behindM` behind a node on the bearing it looks along, `overM`
 * over where the node is reported, and looks at a point `aheadM` ahead of the node and `liftM`
 * over it. The node is taken to be inside the place, and the point looked at is kept there.
 */
export function trailingPose(node: Vec3, bounds: SceneBounds, stance: TrailingStance): CameraPose {
  const at = clampTarget(bounds, node)
  const along = (metres: number): readonly [number, number] => [at[0] + metres * Math.sin(toRadians(stance.bearingDeg)), at[1] + metres * Math.cos(toRadians(stance.bearingDeg))]
  const [lookX, lookY] = along(stance.aheadM)
  const [standX, standY] = along(-stance.behindM)
  return {
    position: [standX, standY, at[2] + stance.overM],
    target: clampTarget(bounds, [lookX, lookY, at[2] + stance.liftM]),
  }
}

/** How a pose stands about a node, read back as a stance: for a camera that looks at the node from behind it. */
export function trailingStanceOf(pose: CameraPose, node: Vec3): TrailingStance {
  const bearing = toRadians(azimuthOf(pose))
  const across = pose.position[0] - node[0]
  const onward = pose.position[1] - node[1]
  const ahead = pose.target[0] - node[0]
  const forward = pose.target[1] - node[1]
  return {
    bearingDeg: azimuthOf(pose),
    behindM: -(across * Math.sin(bearing) + onward * Math.cos(bearing)),
    overM: pose.position[2] - node[2],
    aheadM: ahead * Math.sin(bearing) + forward * Math.cos(bearing),
    liftM: pose.target[2] - node[2],
  }
}

/**
 * The stance the chase camera takes for a node going `headingDeg`: six metres behind it, a little
 * over two metres above the ground for a walker, looking a little way ahead at the height of its
 * torso. The torso is taken to be under where the node is reported, and never under the place's
 * floor, so the camera too stays above the floor; a node reported high up — a drone — is chased
 * at its own height.
 */
export function chaseStanceFor(node: Vec3, bounds: SceneBounds, headingDeg: number): TrailingStance {
  const at = clampTarget(bounds, node)
  const lift = Math.max(bounds.minZ - at[2], -PHONE_OVER_TORSO_M)
  return {
    bearingDeg: headingDeg,
    behindM: CHASE_DISTANCE_M * Math.cos(CHASE_FALL_RAD),
    overM: lift + CHASE_DISTANCE_M * Math.sin(CHASE_FALL_RAD),
    aheadM: CHASE_AHEAD_M,
    liftM: lift,
  }
}

/**
 * The pose that follows one node. Given the way the node is going — its heading, in degrees
 * clockwise from the place's north — the camera trails it: behind the node on the way it goes, low
 * and close, as the reference page's camera walks behind its pedestrian ({@link chaseStanceFor}).
 * Without a heading, or with one that is not a number, the camera keeps to the view it always
 * took: behind and above the node, with the place's north away from it.
 */
export function followPose(node: Vec3, bounds: SceneBounds, headingDeg?: number): CameraPose {
  if (headingDeg === undefined || !Number.isFinite(headingDeg)) {
    return followPoseBehind(node, bounds)
  }
  return trailingPose(node, bounds, chaseStanceFor(node, bounds, headingDeg))
}

/** The pose that comes close to one node to show a person where it is. */
export function focusPose(node: Vec3, bounds: SceneBounds): CameraPose {
  const distance = between(reachOf(bounds) * 0.05, 4, 12)
  // From the south-east and above: three faces of a mark are seen at once.
  return poseFrom(clampTarget(bounds, node), distance, [0.5, -0.8, 0.5], bounds.minZ)
}

/**
 * The pose of one of the named views of a place. The follow view needs the node to follow; the
 * street and river views need the place's {@link landmarks}, and fall back on the whole place
 * where it has neither.
 */
export function poseForPreset(
  preset: CameraPresetId,
  bounds: SceneBounds,
  followed: Vec3 | null = null,
  landmarks: SceneLandmarks = NO_LANDMARKS,
): CameraPose {
  const centre = centreOf(bounds)
  const reach = reachOf(bounds)
  switch (preset) {
    case "top-down": {
      const target: Vec3 = [centre[0], centre[1], bounds.minZ]
      return poseFrom(target, between(reach * 0.9, ...distanceRangeOf("top-down", reach)), [0, 0, 1], bounds.minZ)
    }
    case "follow":
      return followPose(followed ?? centre, bounds)
    case "street": {
      const street = landmarks.street
      const target = clampTarget(bounds, street?.centre ?? centre)
      // The camera stands back along the street, a little to one side, and looks down it.
      const [ax, ay] = street?.along ?? [0, 1]
      const along: [number, number, number] = [-ax * 0.92 - ay * 0.2, -ay * 0.92 + ax * 0.2, 0.55]
      return poseFrom(target, between(reach * 0.09, ...distanceRangeOf("street", reach)), along, bounds.minZ)
    }
    case "riverside": {
      // Low over the water by its near bank, a little to one side of its middle, looking across
      // and along it at the place behind: the water fills the foreground and the place rises
      // beyond it, as the reference page shows its river.
      const river = landmarks.river
      const distance = between(reach * 0.3, ...distanceRangeOf("riverside", reach))
      if (river === null) {
        const target: Vec3 = [centre[0], bounds.minY + (bounds.maxY - bounds.minY) / 3, bounds.minZ]
        return poseFrom(clampTarget(bounds, target), distance, [0.22, -0.9, 0.42], bounds.minZ)
      }
      const [cx, cy] = river.centre
      const farBank = cy + river.halfAcross
      const height = Math.max(3, distance * 0.1)
      const position: Vec3 = [cx - distance * 0.22, cy - river.halfAcross * 0.75, bounds.minZ + height]
      const target = clampTarget(bounds, [cx + distance * 0.1, farBank + distance * 0.42, bounds.minZ + Math.max(2, distance * 0.04)])
      return { position, target }
    }
    case "corner": {
      const target = centre
      return poseFrom(target, reach * 0.95, [-0.67, -0.67, 0.32], bounds.maxZ)
    }
    default:
      return poseFrom(centre, overviewDistance(reach), [0, -0.77, 0.64], bounds.maxZ)
  }
}

/** The pose of any view a viewport can be asked for: one of the named views, or the close view of one node. */
export function poseForView(view: CameraView, bounds: SceneBounds, node: Vec3 | null = null, landmarks: SceneLandmarks = NO_LANDMARKS): CameraPose {
  return view === "focus" ? focusPose(node ?? centreOf(bounds), bounds) : poseForPreset(view, bounds, node, landmarks)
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
