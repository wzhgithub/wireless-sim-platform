import { describe, expect, it } from "vitest"
import { HANDOVER, OCCLUSION, playbackFrameFixture, playbackMetaFixture, stationId, terminalId, venueFixture } from "../api/twinFixtures"
import { buildTwinScene } from "./twinScene"

const venue = venueFixture()
const meta = playbackMetaFixture({ stationCount: 2, terminalCount: 4 })

describe("the scene the viewports draw", () => {
  it("takes its nodes from the run's cast before the first frame: what each is and where it starts", () => {
    const scene = buildTwinScene({ venue, meta, frame: null, selectedNodeId: null })

    const stations = scene.nodes.filter((node) => node.kind === "station").map((node) => node.id)
    const terminals = scene.nodes.filter((node) => node.kind === "terminal").map((node) => node.id)
    expect(stations).toEqual([stationId(1), stationId(2)])
    expect(terminals).toEqual([terminalId(1), terminalId(2), terminalId(3), terminalId(4)])
    expect(scene.nodes.find((node) => node.id === terminalId(1))?.servingId).toBe(stationId(1))
    expect(scene.nodes.find((node) => node.id === terminalId(1))?.terminalType).toBe("pedestrian")
  })

  it("moves its nodes and reads their measurements from the window being shown", () => {
    const scene = buildTwinScene({ venue, meta, frame: playbackFrameFixture(120, { stationCount: 2, terminalCount: 4 }), selectedNodeId: null })
    const moved = scene.nodes.find((node) => node.id === terminalId(2))

    expect(moved?.position[0]).toBeGreaterThan(3.5)
    // Terminal 4 hands over to the second station in window 120.
    expect(scene.nodes.find((node) => node.id === HANDOVER.terminal)?.servingId).toBe(HANDOVER.to)
    expect(moved?.rsrpDbm).toBeTypeOf("number")
    expect(scene.accessLines).toContainEqual(expect.objectContaining({ terminalId: terminalId(1), stationId: stationId(1), active: true }))
  })

  it("says of each access line which way its traffic runs and how much of it carries", () => {
    // The run's windows say how much a terminal carried, but not which way: the line is then
    // drawn as the plan has always drawn it, towards the station, at that rate.
    const scene = buildTwinScene({ venue, meta, frame: playbackFrameFixture(0, { stationCount: 2, terminalCount: 4 }), selectedNodeId: null })
    const first = scene.nodes.find((node) => node.id === terminalId(1))
    if (first === undefined) {
      throw new Error("no terminal")
    }
    expect(scene.accessLines[0]).toEqual({
      terminalId: terminalId(1),
      stationId: stationId(1),
      active: true,
      direction: "uplink",
      uplinkMbps: first.throughputMbps,
      downlinkMbps: 0,
    })

    // A page that knows the flows of the scenario says which way each terminal's traffic runs.
    const both = buildTwinScene({
      venue,
      meta,
      frame: playbackFrameFixture(0, { stationCount: 2, terminalCount: 4 }),
      selectedNodeId: null,
      linkTraffic: { [terminalId(1)]: { uplinkMbps: 0, downlinkMbps: 2.5 }, [terminalId(2)]: { uplinkMbps: 1, downlinkMbps: 4 } },
    })
    expect(both.accessLines[0]).toMatchObject({ direction: "downlink", uplinkMbps: 0, downlinkMbps: 2.5 })
    // Where both ways carry something, the line is drawn by the way that carries more.
    expect(both.accessLines[1]).toMatchObject({ direction: "downlink", uplinkMbps: 1, downlinkMbps: 4 })
    expect(both.accessLines[2]).toMatchObject({ terminalId: terminalId(3), direction: "uplink" })
  })

  it("carries what a building is made of, and the turn and the attributes of what is drawn in the place", () => {
    const scene = buildTwinScene({ venue, meta, frame: null, selectedNodeId: null })

    expect(scene.obstacles.map((obstacle) => [obstacle.id, obstacle.material])).toEqual([
      ["bldg-a", "concrete"],
      ["bldg-b", "metal"],
      ["rru-pole", "steel"],
    ])
    expect(scene.scenery.find((item) => item.id === "road-1")).toMatchObject({ kind: "road", rotationDeg: [0, 0, 0], attributes: {} })
  })

  it("carries the routes of the venue and the time of the window being shown", () => {
    const routes = [
      { route_id: "walk-1", name: "步行环线 1", waypoints_m: [[1, 1, 0], [9, 1, 0], [9, 5, 0]] as const, closed_loop: true, default_speed_mps: 1.2 },
    ]
    const withRoutes = buildTwinScene({ venue: venueFixture({ routes }), meta, frame: null, selectedNodeId: null })
    expect(withRoutes.routes).toEqual([{ id: "walk-1", name: "步行环线 1", points: [[1, 1, 0], [9, 1, 0], [9, 5, 0]], closedLoop: true }])

    expect(withRoutes.simTimeS).toBeNull()
    expect(buildTwinScene({ venue, meta, frame: playbackFrameFixture(120, { stationCount: 2, terminalCount: 4 }), selectedNodeId: null }).simTimeS).toBeCloseTo(12.1, 6)
  })

  it("draws a line from each terminal to the station serving it, and marks the ones carrying traffic", () => {
    const scene = buildTwinScene({ venue, meta, frame: playbackFrameFixture(0, { stationCount: 2, terminalCount: 4 }), selectedNodeId: null })

    expect(scene.accessLines).toHaveLength(4)
    expect(scene.accessLines.every((line) => line.active)).toBe(true)
  })

  it("marks a station that is off in the window being shown", () => {
    // In the fixture the second station is off from window 300 to 360.
    const scene = buildTwinScene({ venue, meta, frame: playbackFrameFixture(320, { stationCount: 2, terminalCount: 4 }), selectedNodeId: null })

    expect(scene.nodes.find((node) => node.id === stationId(2))?.online).toBe(false)
    expect(scene.nodes.find((node) => node.id === stationId(1))?.online).toBe(true)
  })

  it("marks what belongs to the Live Site, which is looked at and never changed", () => {
    const scene = buildTwinScene({
      venue: venueFixture({ site_boundary: { ...venue.site_boundary, locked_node_ids: [stationId(1)] } }),
      meta,
      frame: null,
      selectedNodeId: null,
    })

    expect(scene.nodes.find((node) => node.id === stationId(1))?.siteLocked).toBe(true)
    expect(scene.nodes.find((node) => node.id === stationId(2))?.siteLocked).toBe(false)
    expect(scene.obstacles.filter((obstacle) => obstacle.siteLocked).map((obstacle) => obstacle.id)).toEqual(["rru-pole"])
  })

  it("draws the ray from a selected terminal through the buildings that block it, and names them", () => {
    const cast = playbackMetaFixture({ stationCount: 2, terminalCount: 6 })
    const scene = buildTwinScene({
      venue,
      meta: cast,
      frame: playbackFrameFixture(OCCLUSION.fromWindow + 5, { stationCount: 2, terminalCount: 6 }),
      selectedNodeId: OCCLUSION.terminal,
    })

    expect(scene.propagationRays).toEqual([
      { fromId: OCCLUSION.terminal, toId: stationId(1), throughObstacleIds: [OCCLUSION.obstacleId] },
    ])
    expect(scene.highlightedObstacleIds).toEqual([OCCLUSION.obstacleId])
  })

  it("draws no ray for a selected terminal whose way is clear, or for none selected", () => {
    const cast = playbackMetaFixture({ stationCount: 2, terminalCount: 6 })
    const clear = buildTwinScene({ venue, meta: cast, frame: playbackFrameFixture(5, { stationCount: 2, terminalCount: 6 }), selectedNodeId: terminalId(5) })
    const unselected = buildTwinScene({ venue, meta: cast, frame: playbackFrameFixture(OCCLUSION.fromWindow + 5, { stationCount: 2, terminalCount: 6 }), selectedNodeId: null })

    expect(clear.propagationRays).toEqual([])
    expect(unselected.propagationRays).toEqual([])
  })

  it("pulses at a terminal in the window it hands over in", () => {
    const scene = buildTwinScene({
      venue,
      meta: playbackMetaFixture({ stationCount: 2, terminalCount: 6 }),
      frame: playbackFrameFixture(HANDOVER.windowIndex, { stationCount: 2, terminalCount: 6 }),
      selectedNodeId: null,
    })

    expect(scene.handoverPulses).toEqual([
      { nodeId: HANDOVER.terminal, fromId: HANDOVER.from, toId: HANDOVER.to, simTimeS: 12 },
    ])
  })

  it("is bounded by the venue, and by its nodes when the run had no venue", () => {
    expect(buildTwinScene({ venue, meta, frame: null, selectedNodeId: null }).bounds).toEqual({
      minX: 0, maxX: 40, minY: 0, maxY: 24, minZ: 0, maxZ: 4,
    })

    const bare = buildTwinScene({ venue: null, meta, frame: null, selectedNodeId: null })
    const xs = bare.nodes.map((node) => node.position[0])
    expect(bare.bounds.minX).toBeLessThan(Math.min(...xs))
    expect(bare.bounds.maxX).toBeGreaterThan(Math.max(...xs))
  })
})
