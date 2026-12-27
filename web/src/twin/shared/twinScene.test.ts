import { describe, expect, it } from "vitest"
import { HANDOVER, OCCLUSION, playbackFrameFixture, playbackMetaFixture, stationId, terminalId, terminalSampleFixture, venueFixture } from "../api/twinFixtures"
import { buildTwinScene, describeSceneNode, linkTrafficOf, linksOf, nodeKindWord, trafficFlowsOf } from "./twinScene"
import { nodeColour, stationOrderOf } from "./nodeGlyphs"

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

describe("a core gateway: a station no terminal is linked to", () => {
  const twoStations = playbackMetaFixture({ stationCount: 2, terminalCount: 4 })
  const terminals = twoStations.nodes.filter((node) => node.role === "terminal").map((node) => node.node_id)
  // Every terminal is linked to the first station alone, and the second is joined to the first by
  // a backhaul: the shape the park has, with its five stations and the core they hand on to.
  const links = [...terminals.map((id) => ({ from: id, to: stationId(1) })), { from: stationId(1), to: stationId(2) }]
  /** The same cast with the second station typed as the park's core is: the gateway lists a run's node with the type its scenario gives it. */
  const castWithACore = (): typeof twoStations => ({
    ...twoStations,
    nodes: twoStations.nodes.map((node) => (node.node_id === stationId(2) ? { ...node, terminal_type: "core_gateway" } : node)),
  })

  it("is drawn as a core apart from the stations when the page passes the scenario's links, and takes no station's colour", () => {
    const scene = buildTwinScene({ venue, meta: twoStations, frame: null, selectedNodeId: null, links })

    expect(scene.nodes.find((node) => node.id === stationId(2))?.kind).toBe("core")
    expect(scene.nodes.find((node) => node.id === stationId(1))?.kind).toBe("station")
    // The stations keep their colours among themselves: the core is not one of them.
    expect(stationOrderOf(scene)).toEqual([stationId(1)])
    expect(nodeKindWord("core")).toBe("核心网关")
    expect(nodeColour(scene.nodes.find((node) => node.id === stationId(2)) ?? scene.nodes[0]!, { palette: ["#111111", "#222222"], primary: "#000000", error: "#ff0000" } as never)).not.toBe("#111111")
  })

  it("is named in a line of its own, and is not a station", () => {
    const scene = buildTwinScene({ venue, meta: twoStations, frame: null, selectedNodeId: null, links })
    const core = scene.nodes.find((node) => node.id === stationId(2))

    expect(core === undefined ? "" : describeSceneNode(core)).toContain("核心网关")
    expect(core === undefined ? "" : describeSceneNode(core)).not.toContain("基站")
  })

  it("is told by the type the cast gives it where a page passes no links, as the playback of a run does", () => {
    // A run's cast names the park's core by its type, and the playback knows no links: the scene
    // reads the core off the cast alone, and draws it as the links would have told it.
    const scene = buildTwinScene({ venue, meta: castWithACore(), frame: null, selectedNodeId: null })

    expect(scene.nodes.find((node) => node.id === stationId(2))?.kind).toBe("core")
    expect(scene.nodes.find((node) => node.id === stationId(1))?.kind).toBe("station")
    expect(stationOrderOf(scene)).toEqual([stationId(1)])
    const core = scene.nodes.find((node) => node.id === stationId(2))
    expect(core === undefined ? "" : describeSceneNode(core)).toContain("核心网关")

    // Where the links are passed as well, they and the type say the same of the park's core.
    const byBoth = buildTwinScene({ venue, meta: castWithACore(), frame: null, selectedNodeId: null, links })
    expect(byBoth.nodes.filter((node) => node.kind === "core").map((node) => node.id)).toEqual([stationId(2)])
  })

  it("is none where the page passes no links, or links that join no terminal to any station", () => {
    // Without the scenario's links the scene cannot tell a core from a station another terminal is linked to,
    // unless the cast types it as one.
    expect(buildTwinScene({ venue, meta: twoStations, frame: null, selectedNodeId: null }).nodes.find((node) => node.id === stationId(2))?.kind).toBe("station")
    expect(buildTwinScene({ venue, meta: twoStations, frame: null, selectedNodeId: null, links: [] }).nodes.find((node) => node.id === stationId(2))?.kind).toBe("station")
    // A backhaul alone says nothing of access: with no terminal linked, no station is a core.
    expect(buildTwinScene({ venue, meta: twoStations, frame: null, selectedNodeId: null, links: [{ from: stationId(1), to: stationId(2) }] }).nodes.every((node) => node.kind !== "core")).toBe(true)
  })

  it("reads the scenario's Logical Links as the scene needs them, and passes over what is not a link", () => {
    const table = {
      "ue-1-up": { src_node_id: "ue-1", dst_node_id: "gnb-1", role: "access" },
      "gnb-1-core": { src_node_id: "gnb-1", dst_node_id: "core", role: "backbone" },
      broken: { src_node_id: "ue-2" },
    }
    expect(linksOf(table)).toEqual([
      { from: "ue-1", to: "gnb-1" },
      { from: "gnb-1", to: "core" },
    ])
    expect(linksOf(undefined)).toEqual([])
  })
})

describe("the traffic of a scenario's flows on the access lines", () => {
  const table = {
    "cam-00-up": { src_node_id: terminalId(1), dst_node_id: stationId(1), model: { type: "traffic.cbr.v1", params: { rate_pps: 4 } }, packet_size_bytes: 64 },
    // A flow the station sends, and one whose packet size the scenario leaves to the contract's default.
    "ped-01-down": { src_node_id: stationId(1), dst_node_id: terminalId(2), model: { type: "traffic.cbr.v1", params: { rate_pps: 2 } }, packet_size_bytes: 1000 },
    "veh-01-both": { src_node_id: terminalId(3), dst_node_id: stationId(2), model: { type: "traffic.poisson.v1", params: { rate_pps: 250 } } },
    // Not a flow the scene can read: no rate, and a rate that is not a number.
    broken: { src_node_id: terminalId(4), dst_node_id: stationId(1), model: { type: "traffic.cbr.v1", params: {} } },
    worse: { src_node_id: terminalId(4), dst_node_id: stationId(1), model: { type: "traffic.cbr.v1", params: { rate_pps: "many" } } },
  }

  it("reads each flow's way and rate, and passes over a flow that says neither", () => {
    expect(trafficFlowsOf(table)).toEqual([
      { from: terminalId(1), to: stationId(1), mbps: (4 * 64 * 8) / 1e6 },
      { from: stationId(1), to: terminalId(2), mbps: (2 * 1000 * 8) / 1e6 },
      // The contract's packet size, 512 bytes, where the scenario names none.
      { from: terminalId(3), to: stationId(2), mbps: (250 * 512 * 8) / 1e6 },
    ])
    expect(trafficFlowsOf(undefined)).toEqual([])
    expect(trafficFlowsOf([])).toEqual([])
  })

  it("says which way each terminal's traffic runs, at the rates the scenario gives, before any window is read", () => {
    const flows = trafficFlowsOf(table)
    const terminals = [terminalId(1), terminalId(2), terminalId(3), terminalId(4)]

    expect(linkTrafficOf(flows, terminals, null)).toEqual({
      [terminalId(1)]: { uplinkMbps: (4 * 64 * 8) / 1e6, downlinkMbps: 0 },
      [terminalId(2)]: { uplinkMbps: 0, downlinkMbps: (2 * 1000 * 8) / 1e6 },
      [terminalId(3)]: { uplinkMbps: (250 * 512 * 8) / 1e6, downlinkMbps: 0 },
    })

    const scene = buildTwinScene({ venue, meta, frame: null, selectedNodeId: null, linkTraffic: linkTrafficOf(flows, terminals, null) })
    expect(scene.accessLines.find((line) => line.terminalId === terminalId(2))).toMatchObject({ direction: "downlink", active: true })
  })

  it("follows what the window says each terminal carried, sharing it between the two ways as the scenario's rates share it", () => {
    const flows = trafficFlowsOf(table)
    const frame = playbackFrameFixture(0, { stationCount: 2, terminalCount: 4 })
    const carried = (id: string): number => frame.terminals.find((sample) => sample.node_id === id)?.effective_throughput_mbps ?? -1
    const traffic = linkTrafficOf(flows, [terminalId(1), terminalId(2), terminalId(3), terminalId(4)], frame)

    // Terminal 1 only sends: the window's rate runs uplink, as it did before a page knew the flows.
    expect(traffic[terminalId(1)]).toEqual({ uplinkMbps: carried(terminalId(1)), downlinkMbps: 0 })
    // Terminal 2 only receives.
    expect(traffic[terminalId(2)]).toEqual({ uplinkMbps: 0, downlinkMbps: carried(terminalId(2)) })
    // A terminal the scenario gives no readable flow is left to the scene's own reading of the window.
    expect(traffic[terminalId(4)]).toBeUndefined()
    expect(carried(terminalId(1))).toBeGreaterThan(0)
  })

  it("shares a window's rate between a terminal's two ways as the scenario's rates share it, and stills a line the window says carried nothing", () => {
    const both = trafficFlowsOf([
      { src_node_id: terminalId(1), dst_node_id: stationId(1), model: { params: { rate_pps: 1 } }, packet_size_bytes: 125_000 },
      { src_node_id: stationId(1), dst_node_id: terminalId(1), model: { params: { rate_pps: 3 } }, packet_size_bytes: 125_000 },
    ])
    // 1 Mbit/s up and 3 Mbit/s down in the scenario: a quarter of what the window says goes up.
    expect(both.map((flow) => flow.mbps)).toEqual([1, 3])
    const frame = {
      ...playbackFrameFixture(0, { stationCount: 2, terminalCount: 4 }),
      terminals: [
        { ...terminalSampleFixture(1, 0, 2), effective_throughput_mbps: 8 },
        { ...terminalSampleFixture(2, 0, 2), effective_throughput_mbps: 0 },
      ],
    }
    const traffic = linkTrafficOf(both, [terminalId(1), terminalId(2)], frame)
    expect(traffic[terminalId(1)]).toEqual({ uplinkMbps: 2, downlinkMbps: 6 })
    // The window says the second terminal carried nothing: its line carries nothing, whatever the scenario scripts.
    expect(linkTrafficOf(trafficFlowsOf(table), [terminalId(1), terminalId(2)], frame)[terminalId(2)]).toEqual({ uplinkMbps: 0, downlinkMbps: 0 })
  })
})
