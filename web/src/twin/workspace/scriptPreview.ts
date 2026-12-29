/**
 * The preview of a scene's script: the scene as its script sets it out, with the nodes the script
 * binds to routes of the place carried along them, and nothing else worked out.
 *
 * The workspace opens on a place before anything has been computed in it (the record's Q9, as it
 * was settled): while no run of the scene is on screen, what may move is where each mover's route
 * takes it. The arithmetic of a point along a route is `../shared/scriptPreviewMotion`; what this
 * module adds is the reading of a scene — which node follows which route of the place, how fast,
 * and from where it sets out — and the way a scene is redrawn at a moment of its script.
 *
 * No power, quality, rate or load is ever made up here: a node that was not computed is a node
 * that was not computed, and a page that shows this motion says so beside it, in
 * `SCRIPT_PREVIEW_LABEL`. Everything is arithmetic on what it is given: no clock is read, nothing
 * is kept between calls, and the same scene at the same time is drawn the same way.
 */

import type { TwinSceneBundleJson, TwinVenueJson, Vec3 } from "../api/types"
import { advancePreviewPositions } from "../shared/scriptPreviewMotion"
import type { PreviewMover, PreviewRoute } from "../shared/scriptPreviewMotion"
import type { TwinScene } from "../shared/twinScene"

/** What moves in a scene's script: the routes of the place it names, and the nodes bound to each. */
export interface PreviewPlan {
  readonly routes: readonly PreviewRoute[]
  readonly movers: readonly PreviewMover[]
}

/** A positive, finite number, written as a number or as the text of one; undefined for anything else. */
function positiveNumber(value: unknown): number | undefined {
  if (typeof value !== "number" && typeof value !== "string") {
    return undefined
  }
  const number = Number(value)
  return Number.isFinite(number) && number > 0 ? number : undefined
}

/** A value as a record, where it is one — and neither null nor an array; undefined where it is none. */
function recordOf(value: unknown): Record<string, unknown> | undefined {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : undefined
}

/**
 * What moves in the preview of a scene: every node the scene binds to a route of the place, with
 * the speed it is given and the point of the route it sets out from.
 *
 * The binding is written in the node's own metadata, where every scene the engine runs writes it
 * (`route_id`, with `speed_mps` as the text of a number). A node whose speed is not a number a
 * thing can travel by takes the route's own. A node that names a route the place does not have, a
 * node with no binding, and one whose metadata is no record are not movers: they stand where the
 * scene put them. A mover sets out from the point of its route nearest to where the scene put it,
 * so that a scene that deals several terminals along one route shows them spread along it from the
 * first moment, as the engine runs them.
 */
export function previewPlanOf(bundle: TwinSceneBundleJson, venue: TwinVenueJson): PreviewPlan {
  const routes: PreviewRoute[] = venue.routes.map((route) => ({ id: route.route_id, points: route.waypoints_m, closedLoop: route.closed_loop }))
  const routeOf = new Map(routes.map((route) => [route.id, route] as const))
  const speedOf = new Map(venue.routes.map((route) => [route.route_id, route.default_speed_mps] as const))
  const movers: PreviewMover[] = []
  for (const [nodeId, node] of Object.entries(bundle.scenario.nodes as Record<string, unknown>)) {
    const metadata = recordOf(recordOf(node)?.["metadata"])
    const routeId = metadata?.["route_id"]
    const position = recordOf(node)?.["position_m"]
    if (metadata === undefined || typeof routeId !== "string" || !Array.isArray(position)) {
      continue
    }
    const route = routeOf.get(routeId)
    if (route === undefined) {
      continue
    }
    movers.push({
      nodeId,
      routeId,
      speedMps: positiveNumber(metadata["speed_mps"]) ?? positiveNumber(speedOf.get(routeId)) ?? 0,
      startDistanceM: startDistanceOnRoute(route, position as unknown as Vec3),
    })
  }
  return { routes, movers }
}

/**
 * How far along a route the point nearest to `position` stands, in metres: where a node the scene
 * put at that position sets out on the route. The nearest point is taken on each stretch of the
 * route as a straight line — the stretch that closes a loop included — and the answer is the
 * distance along the route to the nearest of them. A route with fewer than two waypoints, or a
 * position that is not a point, answers nothing: its start.
 */
export function startDistanceOnRoute(route: PreviewRoute, position: Vec3): number {
  const points = route.points
  if (points.length < 2 || !position.every(Number.isFinite)) {
    return 0
  }
  const stretches = route.closedLoop ? points.length : points.length - 1
  let along = 0
  let nearest = Number.POSITIVE_INFINITY
  let distanceOfNearest = 0
  for (let index = 0; index < stretches; index += 1) {
    const from = points[index]
    const to = points[(index + 1) % points.length]
    if (from === undefined || to === undefined) {
      continue
    }
    const across = Math.hypot(to[0] - from[0], to[1] - from[1], to[2] - from[2])
    if (across > 0) {
      // How far along the stretch the foot of the perpendicular is, kept to the stretch itself.
      const dot = (position[0] - from[0]) * (to[0] - from[0]) + (position[1] - from[1]) * (to[1] - from[1]) + (position[2] - from[2]) * (to[2] - from[2])
      const share = Math.min(1, Math.max(0, dot / (across * across)))
      const gap: number[] = [0, 1, 2].map((axis) => (from[axis] ?? 0) + share * ((to[axis] ?? 0) - (from[axis] ?? 0)) - (position[axis] ?? 0))
      const distance = Math.hypot(gap[0] ?? 0, gap[1] ?? 0, gap[2] ?? 0)
      if (distance < nearest) {
        nearest = distance
        distanceOfNearest = along + share * across
      }
    }
    along += across
  }
  return distanceOfNearest
}

/**
 * The scene `elapsedS` into the preview of its script: each mover stands where its route has
 * carried it, and every other node is the very node it was. Nothing of the radio is added: a scene
 * drawn this way carries no more than the scene it is drawn from. A time that is not a number, or
 * that runs backwards, is the scene's first moment.
 */
export function sceneAtTime(scene: TwinScene, plan: PreviewPlan, elapsedS: number): TwinScene {
  if (plan.movers.length === 0) {
    return scene
  }
  const poses = advancePreviewPositions(
    scene.nodes.map((node) => ({ id: node.id, position: node.position })),
    plan.routes,
    plan.movers,
    elapsedS,
  )
  let moved = false
  const nodes = scene.nodes.map((node) => {
    const position = poses[node.id]?.position
    if (position === undefined || position === node.position) {
      return node
    }
    moved = true
    return { ...node, position }
  })
  return moved ? { ...scene, nodes } : scene
}
