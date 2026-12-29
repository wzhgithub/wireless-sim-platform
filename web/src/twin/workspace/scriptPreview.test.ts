import { describe, expect, it } from "vitest"
import type { Vec3 } from "../api/types"
import { buildTwinScene } from "../shared/twinScene"
import type { TwinScene } from "../shared/twinScene"
import { SCRIPT_PREVIEW_LABEL, interpolateRoutePose } from "../shared/scriptPreviewMotion"
import type { PreviewRoute } from "../shared/scriptPreviewMotion"
import { DOG, workbenchBundleFixture, workbenchVenueFixture } from "../workbench/workbenchFixtures"
import { previewPlanOf } from "./scriptPreview"
import { sceneAtTime } from "./scriptPreview"
import { startDistanceOnRoute } from "./scriptPreview"
import { scriptedSceneOf } from "./scriptedScene"
import { WALK_PEDESTRIAN, WALK_ROUTE_ID, WALK_STATION, walkBundleFixture, walkVenueFixture } from "./workspaceFixtures"

/** The scene of a scene's script as the workspace draws it before any run: nothing on it was computed. */
function drawnScript(bundle = walkBundleFixture(), venue = walkVenueFixture()): TwinScene {
  const scripted = scriptedSceneOf(bundle, venue)
  const meta = {
    run_id: "",
    scenario_id: scripted.scenarioId,
    duration_s: scripted.durationS,
    window_ms: 0,
    frame_count: 0,
    engine_backend: "python_ref",
    confidence_level: "model_assumption",
    nodes: scripted.cast,
    events: [],
  } as const
  return buildTwinScene({ venue, meta, frame: null, selectedNodeId: null })
}

/** The scene with its pedestrian standing at `at`, and carrying `metadata`. */
function walkWith(pedestrian: { readonly at?: readonly [number, number, number]; readonly metadata?: unknown } = {}): ReturnType<typeof walkBundleFixture> {
  const bundle = walkBundleFixture()
  const nodes: Record<string, Record<string, unknown>> = { ...(bundle.scenario.nodes as Record<string, Record<string, unknown>>) }
  const walker: Record<string, unknown> = Object.assign({}, nodes[WALK_PEDESTRIAN])
  if (pedestrian.at !== undefined) {
    walker["position_m"] = pedestrian.at
  }
  // A test that names no metadata leaves the node's own; one that names it undefined takes it away.
  if ("metadata" in pedestrian) {
    if (pedestrian.metadata === undefined) {
      delete walker["metadata"]
    } else {
      walker["metadata"] = pedestrian.metadata
    }
  }
  nodes[WALK_PEDESTRIAN] = walker
  return { ...bundle, scenario: { ...bundle.scenario, nodes } as unknown as typeof bundle.scenario }
}

/** Whether a position is the one expected, to a millimetre in nine decimals. */
function expectPosition(position: Vec3 | undefined, expected: readonly [number, number, number], how: string): void {
  if (position === undefined) {
    throw new Error(`no position for ${how}`)
  }
  expected.forEach((value, axis) => expect(position[axis], `${how}: axis ${String(axis)}`).toBeCloseTo(value, 9))
}

/** The route of the walking campus, as a preview reads it. */
const WALK_ROUTE: PreviewRoute = { id: WALK_ROUTE_ID, points: walkVenueFixture().routes[0]!.waypoints_m, closedLoop: true }

describe("what moves in the preview of a scene's script", () => {
  it("is each node the scene binds to a route of the place, carried at the speed the scene gives it", () => {
    const plan = previewPlanOf(walkBundleFixture({ scheduler: "rr" }), walkVenueFixture())
    expect(plan.routes).toEqual([WALK_ROUTE])
    expect(plan.movers).toEqual([{ nodeId: WALK_PEDESTRIAN, routeId: WALK_ROUTE_ID, speedMps: 1.6, startDistanceM: 0 }])
  })

  it("takes the route's own speed where the node names none, or names one that is not a speed", () => {
    const venue = walkVenueFixture()
    for (const speed of [undefined, "", "fast", "0", "-1.6", "NaN", null, ["1.6"]]) {
      const plan = previewPlanOf(walkWith({ metadata: { terminal_type: "pedestrian", route_id: WALK_ROUTE_ID, speed_mps: speed } }), venue)
      expect(plan.movers[0]?.speedMps, String(speed)).toBe(1.6)
    }
    // A number written as a number is read as well as one written as text.
    expect(previewPlanOf(walkWith({ metadata: { route_id: WALK_ROUTE_ID, speed_mps: 2.5 } }), venue).movers[0]?.speedMps).toBe(2.5)
  })

  it("starts a mover where the scene sets it out along its route, and not at the route's first waypoint", () => {
    const venue = walkVenueFixture()
    // The pedestrian is set out half-way along the first stretch of its walk, as a scene deals its movers along a route.
    const bundle = walkWith({ at: [-40, -75, 1.5] })
    const plan = previewPlanOf(bundle, venue)

    expect(plan.movers[0]?.startDistanceM).toBeCloseTo(5, 9)
    expectPosition(sceneAtTime(drawnScript(bundle, venue), plan, 0).nodes.find((node) => node.id === WALK_PEDESTRIAN)?.position, [-40, -75, 1.5], "the pedestrian as it sets out")
  })

  it("is no node where the scene binds none, binds one to a route the place does not have, or writes its binding another way", () => {
    const venue = walkVenueFixture()
    for (const metadata of [undefined, null, "walk", [], { terminal_type: "pedestrian" }, { route_id: "" }, { route_id: 7 }, { route_id: "no-such-route" }]) {
      const plan = previewPlanOf(walkWith({ metadata }), venue)
      expect(plan.movers, JSON.stringify(metadata)).toEqual([])
    }
  })

  it("is read of the laboratory's own scene as its builder wrote it: the first dog patrols, the second and the jammer stand still", () => {
    const plan = previewPlanOf(workbenchBundleFixture(), workbenchVenueFixture())
    expect(plan.movers).toEqual([{ nodeId: DOG, routeId: "dog-01-patrol", speedMps: 1, startDistanceM: 0 }])
  })
})

describe("where a point stands along a route", () => {
  const route: PreviewRoute = {
    id: "r",
    points: [
      [0, 0, 0],
      [0, 10, 0],
      [10, 10, 0],
    ],
    closedLoop: false,
  }

  it("is the distance along the route of the point nearest to it", () => {
    expect(startDistanceOnRoute(route, [0, 4, 0])).toBeCloseTo(4, 9)
    // Beside a stretch, not on it: the foot of the perpendicular.
    expect(startDistanceOnRoute(route, [3, 5, 0])).toBeCloseTo(5, 9)
    // On the second stretch.
    expect(startDistanceOnRoute(route, [4, 12, 0])).toBeCloseTo(14, 9)
    // Past an end: the end itself.
    expect(startDistanceOnRoute(route, [40, 40, 0])).toBeCloseTo(20, 9)
    expect(startDistanceOnRoute(route, [-5, -5, 0])).toBeCloseTo(0, 9)
  })

  it("is measured round a route that closes, over the stretch that turns back to its start", () => {
    const loop: PreviewRoute = { ...route, closedLoop: true }
    // From the last point the route turns back diagonally to its first: [6, 6] stands two fifths of that stretch along it.
    expect(startDistanceOnRoute(loop, [6, 6, 0])).toBeCloseTo(20 + Math.SQRT2 * 10 * 0.4, 9)
  })

  it("is nowhere — the route's start — where the route has fewer than two points, or where the place asked of it is not a point", () => {
    expect(startDistanceOnRoute({ ...route, points: [[3, 4, 1]] }, [90, 90, 0])).toBe(0)
    expect(startDistanceOnRoute({ ...route, points: [] }, [90, 90, 0])).toBe(0)
    expect(startDistanceOnRoute(route, [Number.NaN, 0, 0])).toBe(0)
  })
})

describe("the scene of a script as time passes, before any run of it", () => {
  const venue = walkVenueFixture()
  const bundle = walkBundleFixture({ scheduler: "rr" })
  const plan = previewPlanOf(bundle, venue)
  const scripted = drawnScript(bundle, venue)
  const positionOf = (scene: TwinScene, nodeId: string): Vec3 | undefined => scene.nodes.find((node) => node.id === nodeId)?.position

  it("carries the mover along its route and leaves every other node exactly where the scene put it", () => {
    // Nothing has moved before the first second.
    expect(sceneAtTime(scripted, plan, 0)).toEqual(scripted)
    // At 1.6 m/s, after five seconds the pedestrian has walked 8 m of the first stretch, north...
    const later = sceneAtTime(scripted, plan, 5)
    expectPosition(positionOf(later, WALK_PEDESTRIAN), [-40, -72, 1.5], "the pedestrian at 5 s")
    // ...the same point the route's own arithmetic gives.
    expectPosition(positionOf(later, WALK_PEDESTRIAN), interpolateRoutePose(WALK_ROUTE.points, 1.6 * 5, true).position, "the pedestrian at 5 s, as the route gives it")
    // A quarter of the loop later it has reached the first corner, and then it turns east.
    expectPosition(positionOf(sceneAtTime(scripted, plan, 6.25), WALK_PEDESTRIAN), [-40, -70, 1.5], "the pedestrian at its first corner")
    expectPosition(positionOf(sceneAtTime(scripted, plan, 12), WALK_PEDESTRIAN), [-30.8, -70, 1.5], "the pedestrian walking east")

    for (const still of [WALK_STATION, "fixed-terminal-b"]) {
      expect(later.nodes.find((node) => node.id === still)).toBe(scripted.nodes.find((node) => node.id === still))
    }
    expect(later.obstacles).toBe(scripted.obstacles)
    expect(later.routes).toBe(scripted.routes)
    expect(later.bounds).toBe(scripted.bounds)
    expect(later.accessLines).toBe(scripted.accessLines)
  })

  it("computes nothing of the radio: no power, quality, rate or load is on the scene, whatever time it is", () => {
    for (const elapsedS of [0, 3, 17.5, 400]) {
      const scene = sceneAtTime(scripted, plan, elapsedS)
      for (const node of scene.nodes) {
        expect(node.rsrpDbm, `${node.id} at ${String(elapsedS)} s`).toBeNull()
        expect(node.sinrDb, `${node.id} at ${String(elapsedS)} s`).toBeNull()
        expect(node.throughputMbps, `${node.id} at ${String(elapsedS)} s`).toBe(0)
        expect(node.prbUtilization, `${node.id} at ${String(elapsedS)} s`).toBeNull()
        expect(node.occluded, `${node.id} at ${String(elapsedS)} s`).toBe(false)
      }
      expect(scene.simTimeS).toBeNull()
      expect(scene.handoverPulses).toEqual([])
      expect(scene.propagationRays).toEqual([])
    }
  })

  it("is worked out from the scene alone, the same way each time, and changes nothing it is given", () => {
    const frozen = JSON.stringify(scripted)
    for (const elapsedS of [0, 1, 2.5, 40, 41.25]) {
      expect(sceneAtTime(scripted, plan, elapsedS)).toEqual(sceneAtTime(scripted, plan, elapsedS))
    }
    // A time that runs backwards, or is not a number, is the scene's first moment.
    expect(sceneAtTime(scripted, plan, -5)).toEqual(scripted)
    expect(sceneAtTime(scripted, plan, Number.NaN)).toEqual(scripted)
    expect(JSON.stringify(scripted)).toBe(frozen)
    expect(plan.movers[0]?.startDistanceM).toBe(0)
  })

  it("is the scene as it stands where nothing in it moves", () => {
    expect(sceneAtTime(scripted, { routes: plan.routes, movers: [] }, 9)).toBe(scripted)
  })
})

describe("the words a preview is shown under", () => {
  it("say that it is the script's own preview and that nothing of the radio was computed for it", () => {
    expect(SCRIPT_PREVIEW_LABEL).toBe("脚本预览，无射频计算")
  })
})
