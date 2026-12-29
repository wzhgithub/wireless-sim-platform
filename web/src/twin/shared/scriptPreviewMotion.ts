/**
 * The motion of a scene's script, drawn as geometry alone while no run of the scene is on screen.
 *
 * A workspace opens on a place before anything has been computed in it. What may then move on
 * screen is where each node's route takes it: a walker along the waypoints the venue names, at the
 * speed the scene gives. Nothing else is worked out. A place, a speed and a time give a position
 * and a heading, and no power, quality or rate is ever made up for a scene that has not been run;
 * a page that shows this motion says so beside it, in {@link SCRIPT_PREVIEW_LABEL}.
 *
 * Everything here is arithmetic on what it is given. It keeps nothing between calls, reads no
 * clock and throws no die, so the same scene at the same time is drawn the same way.
 */

import type { Vec3 } from "../api/types"

/** What a page says beside a scene moved by this module: it is the script's own motion, and nothing of the radio was computed for it. */
export const SCRIPT_PREVIEW_LABEL = "脚本预览，无射频计算"

/** The types of terminal that move by themselves, beyond a pedestrian. */
export const MOBILE_TERMINAL_TYPES: readonly string[] = ["vehicle", "uav", "robot_dog", "agv", "forklift"]

/** A node as the choice of a node to follow reads it. */
export interface FollowCandidate {
  readonly id: string
  readonly kind: string
  /** A terminal's type in its own words, as `pedestrian` or `agv`; empty for anything else. */
  readonly terminalType: string
}

/**
 * The terminal a view follows before a person chooses one: the first pedestrian of the scene,
 * and where there is none, the first of the other terminals that move. Null where the scene has
 * only stations, gateways and terminals that stand still, so that nothing is followed and no
 * second view is opened for it. "First" is the order the scene lists its nodes in.
 */
export function pickDefaultFollowNodeId(nodes: readonly FollowCandidate[]): string | null {
  const movers = nodes.filter((node) => node.kind === "terminal")
  return (
    movers.find((node) => node.terminalType === "pedestrian")?.id ?? movers.find((node) => MOBILE_TERMINAL_TYPES.includes(node.terminalType))?.id ?? null
  )
}

/** Where a mover stands on its route, and which way it faces: the degrees clockwise from the place's north, from 0 round to below 360. */
export interface RoutePose {
  readonly position: Vec3
  readonly headingDeg: number
}

/** How long a step from one point to another is, counting its rise as well as its way across the ground. */
const lengthOf = (from: Vec3, to: Vec3): number => Math.hypot(to[0] - from[0], to[1] - from[1], to[2] - from[2])

/** Which way a step across the ground faces, as the compass reads a view: 0 north (the larger y), 90 east. */
const headingOf = (from: Vec3, to: Vec3): number => ((Math.atan2(to[0] - from[0], to[1] - from[1]) * 180) / Math.PI + 360) % 360

/**
 * The point a route reaches at a distance along it, and the way the route runs there.
 *
 * The distance is measured along the route's own stretches, each taken as a straight line from
 * one waypoint to the next, so the point is exact to the arithmetic. A route that closes
 * (`closedLoop`) runs from its last waypoint back to its first and goes round for as often as the
 * distance carries it, from whatever distance it is given; one that does not stops at its two
 * ends. The heading is that of the stretch the point is on: where the distance lands on a corner,
 * the way the route is about to turn.
 *
 * A route with fewer than two waypoints, or none of any length, has only one place to be: the
 * point is its first waypoint — the origin where it has none — and the heading is north. The
 * same is answered for a distance that is not a number.
 */
export function interpolateRoutePose(waypoints: readonly Vec3[], distanceM: number, closedLoop: boolean): RoutePose {
  const origin: Vec3 = waypoints[0] ?? [0, 0, 0]
  const onlyPoint: RoutePose = { position: origin, headingDeg: 0 }
  if (waypoints.length < 2 || !Number.isFinite(distanceM)) {
    return onlyPoint
  }
  const last = waypoints[waypoints.length - 1]
  if (last === undefined) {
    return onlyPoint
  }
  // How far along the route each waypoint is, and — for a closing route — how far its end is,
  // which is the start again.
  const along: number[] = [0]
  for (let index = 1; index < waypoints.length; index += 1) {
    const from = waypoints[index - 1]
    const to = waypoints[index]
    if (from !== undefined && to !== undefined) {
      along.push(along[along.length - 1]! + lengthOf(from, to))
    }
  }
  if (closedLoop) {
    along.push(along[along.length - 1]! + lengthOf(last, origin))
  }
  const total = along[along.length - 1]!
  if (!(total > 0)) {
    return onlyPoint
  }
  const distance = closedLoop ? (((distanceM % total) + total) % total) : Math.min(total, Math.max(0, distanceM))
  // A stretch is the way from one waypoint to the next; the last of a closing route turns back to the start.
  const stretches = along.length - 1
  const endOf = (stretch: number): Vec3 => waypoints[stretch + 1] ?? origin
  // The stretch the point is on begins at or before the distance and ends after it, so a waypoint
  // written twice is passed over. At the very end of a route that does not close the point is on
  // the last stretch that has length.
  let stretch = -1
  for (let index = stretches - 1; index >= 0; index -= 1) {
    const from = along[index]
    const to = along[index + 1]
    if (from === undefined || to === undefined || !(to > from)) {
      continue
    }
    if (stretch < 0) {
      stretch = index
    }
    if (from <= distance && distance < to) {
      stretch = index
      break
    }
  }
  const start = waypoints[stretch]
  const end = endOf(stretch)
  const from = along[stretch]
  const to = along[stretch + 1]
  if (start === undefined || end === undefined || from === undefined || to === undefined) {
    return onlyPoint
  }
  const share = (distance - from) / (to - from)
  return {
    position: [start[0] + share * (end[0] - start[0]), start[1] + share * (end[1] - start[1]), start[2] + share * (end[2] - start[2])],
    headingDeg: headingOf(start, end),
  }
}

/** A node as its position is given to a preview: where it stands before the preview moves it. */
export interface PreviewNode {
  readonly id: string
  readonly position: Vec3
}

/** A named path of the place, as a venue gives it. */
export interface PreviewRoute {
  readonly id: string
  readonly points: readonly Vec3[]
  readonly closedLoop: boolean
}

/** A node that follows a route: which route, how fast, and where along it the preview starts it. */
export interface PreviewMover {
  readonly nodeId: string
  readonly routeId: string
  /** Its speed in metres a second. One that is not a positive number leaves it where it starts. */
  readonly speedMps: number
  /** How far along the route it stands when the preview starts, in metres; the route's first waypoint where not given. */
  readonly startDistanceM?: number
}

/**
 * Where each node of a scene stands `elapsedS` into a preview of its script, and which way it
 * faces, from where the scene sets the node out (its base position).
 *
 * A node bound to a route of the scene is carried along it at its speed. A node with no binding,
 * and one whose binding names a route the scene does not have, stands where the scene put it and
 * faces north. Every node of the scene is answered, by its id; nothing given is changed.
 */
export function advancePreviewPositions(
  baseNodes: readonly PreviewNode[],
  routes: readonly PreviewRoute[],
  nodeRouteBindings: readonly PreviewMover[],
  elapsedS: number,
): Readonly<Record<string, RoutePose>> {
  const routeOf = new Map(routes.map((route) => [route.id, route] as const))
  const moverOf = new Map(nodeRouteBindings.map((mover) => [mover.nodeId, mover] as const))
  // Time only runs forwards: before the first second, and where it is not a number, nothing has moved.
  const seconds = Number.isFinite(elapsedS) && elapsedS > 0 ? elapsedS : 0
  const poses: Record<string, RoutePose> = {}
  for (const node of baseNodes) {
    const mover = moverOf.get(node.id)
    const route = mover === undefined ? undefined : routeOf.get(mover.routeId)
    if (mover === undefined || route === undefined) {
      poses[node.id] = { position: node.position, headingDeg: 0 }
      continue
    }
    const start = mover.startDistanceM !== undefined && Number.isFinite(mover.startDistanceM) ? mover.startDistanceM : 0
    const speed = mover.speedMps
    const travelled = speed > 0 && Number.isFinite(speed) ? start + speed * seconds : start
    poses[node.id] = interpolateRoutePose(route.points, travelled, route.closedLoop)
  }
  return poses
}
