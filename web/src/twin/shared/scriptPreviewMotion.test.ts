import { describe, expect, it } from "vitest"
import type { Vec3 } from "../api/types"
import { advancePreviewPositions, interpolateRoutePose, pickDefaultFollowNodeId, SCRIPT_PREVIEW_LABEL } from "./scriptPreviewMotion"

/** A square of side 10 m walked from its south-west corner: north, east, south, west. */
const SQUARE: readonly Vec3[] = [
  [0, 0, 0],
  [0, 10, 0],
  [10, 10, 0],
  [10, 0, 0],
]
const SQUARE_LOOP: readonly Vec3[] = [...SQUARE, [0, 0, 0]]

const candidate = (id: string, kind: string, terminalType: string) => ({ id, kind, terminalType })

describe("the words a preview is shown under", () => {
  it("say that the scene is a preview of its script, and that nothing of the radio is computed", () => {
    expect(SCRIPT_PREVIEW_LABEL).toBe("脚本预览，无射频计算")
  })
})

describe("the terminal a view follows by default", () => {
  it("is the first pedestrian, wherever it stands among the others", () => {
    const nodes = [candidate("car-1", "terminal", "vehicle"), candidate("uav-1", "terminal", "uav"), candidate("ue-7", "terminal", "pedestrian"), candidate("ue-2", "terminal", "pedestrian")]
    expect(pickDefaultFollowNodeId(nodes)).toBe("ue-7")
  })

  it("is the first of the other terminals that move where there is no pedestrian", () => {
    expect(pickDefaultFollowNodeId([candidate("fixed-1", "terminal", "fixed_camera"), candidate("uav-1", "terminal", "uav"), candidate("dog-1", "terminal", "robot_dog")])).toBe("uav-1")
    for (const terminalType of ["vehicle", "uav", "robot_dog", "agv", "forklift"]) {
      expect(pickDefaultFollowNodeId([candidate("fixed-1", "terminal", "fixed"), candidate(`m-1`, "terminal", terminalType)])).toBe("m-1")
    }
  })

  it("is none where only stations, gateways and terminals that stand still are in the scene", () => {
    expect(pickDefaultFollowNodeId([candidate("gnb-01", "station", ""), candidate("core", "core", "core_gateway"), candidate("cam-1", "terminal", "fixed_camera"), candidate("desk-1", "terminal", "fixed_terminal")])).toBeNull()
    // A station is never followed, whatever type it is said to have; nor a jammer or a monitor.
    expect(pickDefaultFollowNodeId([candidate("gnb-01", "station", "pedestrian"), candidate("jam-1", "jammer", "pedestrian"), candidate("mon-1", "monitor", "vehicle")])).toBeNull()
    expect(pickDefaultFollowNodeId([])).toBeNull()
    // A type the console does not know to move is not followed.
    expect(pickDefaultFollowNodeId([candidate("x-1", "terminal", "balloon")])).toBeNull()
  })
})

describe("a point along a route", () => {
  it("is the route's own point, facing north, where the route has less than two points or no length", () => {
    expect(interpolateRoutePose([], 12, false)).toEqual({ position: [0, 0, 0], headingDeg: 0 })
    expect(interpolateRoutePose([], 12, true)).toEqual({ position: [0, 0, 0], headingDeg: 0 })
    expect(interpolateRoutePose([[3, 4, 1.5]], 12, false)).toEqual({ position: [3, 4, 1.5], headingDeg: 0 })
    expect(interpolateRoutePose([[3, 4, 1.5], [3, 4, 1.5], [3, 4, 1.5]], 12, true)).toEqual({ position: [3, 4, 1.5], headingDeg: 0 })
  })

  it("is measured along the route, to the millimetre, and faces the way that stretch runs", () => {
    expect(interpolateRoutePose(SQUARE, 0, false)).toEqual({ position: [0, 0, 0], headingDeg: 0 })
    expect(interpolateRoutePose(SQUARE, 5, false)).toEqual({ position: [0, 5, 0], headingDeg: 0 })
    expect(interpolateRoutePose(SQUARE, 15, false)).toEqual({ position: [5, 10, 0], headingDeg: 90 })
    // The diagonal counts as its own length.
    const slope: readonly Vec3[] = [
      [0, 0, 0],
      [3, 0, 4],
    ]
    expect(interpolateRoutePose(slope, 2.5, false).position).toEqual([1.5, 0, 2])
  })

  it("faces exactly north, east, south and west on a route that turns those four ways", () => {
    expect(interpolateRoutePose(SQUARE_LOOP, 1, false).headingDeg).toBe(0)
    expect(interpolateRoutePose(SQUARE_LOOP, 11, false).headingDeg).toBe(90)
    expect(interpolateRoutePose(SQUARE_LOOP, 21, false).headingDeg).toBe(180)
    expect(interpolateRoutePose(SQUARE_LOOP, 31, false).headingDeg).toBe(270)
  })

  it("stops at the two ends of a route that does not close, facing the way its last stretch runs", () => {
    expect(interpolateRoutePose(SQUARE_LOOP, -3, false)).toEqual({ position: [0, 0, 0], headingDeg: 0 })
    expect(interpolateRoutePose(SQUARE_LOOP, 40, false)).toEqual({ position: [0, 0, 0], headingDeg: 270 })
    expect(interpolateRoutePose(SQUARE_LOOP, 4000, false)).toEqual({ position: [0, 0, 0], headingDeg: 270 })
    // A route of three sides ends at its third corner, having come south.
    expect(interpolateRoutePose(SQUARE, 4000, false)).toEqual({ position: [10, 0, 0], headingDeg: 180 })
  })

  it("goes round and round a route that closes, from any distance", () => {
    const once = interpolateRoutePose(SQUARE, 15, true)
    expect(once.headingDeg).toBe(90)
    // The loop is 40 m; a distance past its end is one further round.
    expect(interpolateRoutePose(SQUARE, 55, true)).toEqual(once)
    expect(interpolateRoutePose(SQUARE, 135, true)).toEqual(once)
    // A distance before its start is the same place on the round before.
    expect(interpolateRoutePose(SQUARE, -25, true)).toEqual(once)
    // The closing stretch runs west along the south side, back to the start.
    expect(interpolateRoutePose(SQUARE, 35, true)).toEqual({ position: [5, 0, 0], headingDeg: 270 })
    expect(interpolateRoutePose(SQUARE, 40, true)).toEqual({ position: [0, 0, 0], headingDeg: 0 })
    expect(interpolateRoutePose(SQUARE, -5, true)).toEqual({ position: [5, 0, 0], headingDeg: 270 })
  })

  it("is not misled by a route that already ends where it starts", () => {
    expect(interpolateRoutePose(SQUARE_LOOP, 35, true)).toEqual({ position: [5, 0, 0], headingDeg: 270 })
    expect(interpolateRoutePose(SQUARE_LOOP, 45, true)).toEqual({ position: [0, 5, 0], headingDeg: 0 })
  })

  it("takes the way it is about to go where the distance lands on a corner", () => {
    expect(interpolateRoutePose(SQUARE, 10, false)).toEqual({ position: [0, 10, 0], headingDeg: 90 })
    expect(interpolateRoutePose(SQUARE, 20, false)).toEqual({ position: [10, 10, 0], headingDeg: 180 })
  })

  it("passes over a point that is written twice", () => {
    const doubled: readonly Vec3[] = [
      [0, 0, 0],
      [0, 10, 0],
      [0, 10, 0],
      [10, 10, 0],
    ]
    expect(interpolateRoutePose(doubled, 10, false)).toEqual({ position: [0, 10, 0], headingDeg: 90 })
    expect(interpolateRoutePose(doubled, 10, true)).toEqual({ position: [0, 10, 0], headingDeg: 90 })
    expect(interpolateRoutePose(doubled, 15, false)).toEqual({ position: [5, 10, 0], headingDeg: 90 })
  })
})

describe("the scene of a script as time passes, before any run of it", () => {
  /** Two routes over the same square: one that closes, and one from the same corner round to it that does not. */
  const routes = [
    { id: "walk-1", name: "步行环线", points: SQUARE, closedLoop: true },
    { id: "lane-1", name: "车道", points: SQUARE_LOOP, closedLoop: false },
  ]
  const baseNodes = [
    { id: "gnb-01", position: [50, 50, 25] as const },
    { id: "ue-001", position: [0, 0, 0] as const },
    { id: "car-1", position: [0, 0, 0] as const },
    { id: "cam-1", position: [7, 7, 4.4] as const },
  ]

  it("carries each mover along its own route at its own speed, and leaves every other node where it stands", () => {
    const moved = advancePreviewPositions(
      baseNodes,
      routes,
      [
        { nodeId: "ue-001", routeId: "walk-1", speedMps: 1.5 },
        { nodeId: "car-1", routeId: "lane-1", speedMps: 5 },
      ],
      10,
    )

    // Fifteen metres along the loop: halfway along its east side, going east.
    expect(moved["ue-001"]).toEqual({ position: [5, 10, 0], headingDeg: 90 })
    // The car has reached the end of a route that does not close, 8 s in, and stops there.
    expect(moved["car-1"]).toEqual({ position: [0, 0, 0], headingDeg: 270 })
    expect(moved["gnb-01"]).toEqual({ position: [50, 50, 25], headingDeg: 0 })
    expect(moved["cam-1"]).toEqual({ position: [7, 7, 4.4], headingDeg: 0 })
    expect(Object.keys(moved).sort()).toEqual(["cam-1", "car-1", "gnb-01", "ue-001"])
  })

  it("starts a mover where it is told to along its route, and faces it the way the route runs before it has moved", () => {
    const binding = { nodeId: "ue-001", routeId: "walk-1", speedMps: 1.6, startDistanceM: 22 }

    expect(advancePreviewPositions(baseNodes, routes, [binding], 0)["ue-001"]).toEqual({ position: [10, 8, 0], headingDeg: 180 })
    // Eight metres further on it has turned the south-east corner, and is on its way back west.
    expect(advancePreviewPositions(baseNodes, routes, [binding], 5)["ue-001"]).toEqual({ position: [10, 0, 0], headingDeg: 270 })
  })

  it("leaves a node where it stands where its route is not in the scene, and where no binding names it", () => {
    const moved = advancePreviewPositions(baseNodes, routes, [{ nodeId: "car-1", routeId: "lane-9", speedMps: 5 }, { nodeId: "ghost-1", routeId: "lane-1", speedMps: 5 }], 10)

    expect(moved["car-1"]).toEqual({ position: [0, 0, 0], headingDeg: 0 })
    expect(moved["ue-001"]).toEqual({ position: [0, 0, 0], headingDeg: 0 })
    expect("ghost-1" in moved).toBe(false)
  })

  it("asks nothing of a speed or a time that is not a number a thing can travel by", () => {
    for (const speedMps of [0, -2, Number.NaN, Number.POSITIVE_INFINITY]) {
      expect(advancePreviewPositions(baseNodes, routes, [{ nodeId: "ue-001", routeId: "walk-1", speedMps }], 10)["ue-001"]).toEqual({ position: [0, 0, 0], headingDeg: 0 })
    }
    for (const elapsedS of [-10, Number.NaN]) {
      expect(advancePreviewPositions(baseNodes, routes, [{ nodeId: "ue-001", routeId: "walk-1", speedMps: 2 }], elapsedS)["ue-001"]).toEqual({ position: [0, 0, 0], headingDeg: 0 })
    }
  })

  it("is worked out from the scene alone, the same way each time, and changes nothing it is given", () => {
    const bindings = [{ nodeId: "ue-001", routeId: "walk-1", speedMps: 2, startDistanceM: 3 }]
    const before = JSON.stringify({ baseNodes, routes, bindings })

    const first = advancePreviewPositions(baseNodes, routes, bindings, 11.25)
    const again = advancePreviewPositions(baseNodes, routes, bindings, 11.25)

    expect(again).toEqual(first)
    expect(JSON.stringify({ baseNodes, routes, bindings })).toBe(before)
    // What a mover is given is only where it stands and which way it faces.
    expect(Object.keys(first["ue-001"] ?? {}).sort()).toEqual(["headingDeg", "position"])
  })

  it("computes nothing of the radio, and reads no clock", () => {
    const [source] = Object.values(
      import.meta.glob<string>("./scriptPreviewMotion.ts", { query: "?raw", import: "default", eager: true }),
    )
    expect(source).toBeDefined()
    for (const forbidden of [/Date\.now/, /Math\.random/, /performance\.now/, /new Date\(/, /rsrp|sinr|throughput|prb|dbm/i]) {
      expect(source).not.toMatch(forbidden)
    }
  })
})
