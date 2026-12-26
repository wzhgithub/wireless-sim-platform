import { describe, expect, it } from "vitest"
import { factoryDemoBundleFixture, factoryScenesFixture, highSpeedPresetFixture } from "./highspeedFixtures"
import { castMetaOf, nodeMixOf, withLivePositions } from "./nodeMix"
import { FACTORY_DEMO_IDS, FACTORY_DEMO_NAMES } from "./highspeedFixtures"
import { factoryDemosOf, stationsOf, timelineRowsOf, withStationOutage } from "./factoryDemos"
import { contextSummary, isTwinPagePath, scrollYOf, subpageContextOf, subpageEntryPath, subpageReturnPath } from "./subpageContext"

/**
 * What the high-speed workbench, the demonstration library and the subpages work out before they
 * draw: the preset's breakdown, a demonstration's script with a disturbance added, and the way a
 * subpage carries the workbench's context in and out of its address.
 */

const params = (query: string): URLSearchParams => new URLSearchParams(query)

describe("what the high-speed heterogeneous preset holds", () => {
  it("is counted from the preset itself: twenty base stations, a thousand terminals and eighty in support, for sixty seconds", () => {
    const mix = nodeMixOf(highSpeedPresetFixture().bundle)
    expect(mix.stations).toBe(20)
    expect(mix.terminals).toBe(1000)
    expect(mix.support).toBe(80)
    expect(mix.total).toBe(1100)
    expect(mix.durationS).toBe(60)
    expect(mix.rows.map((row) => [row.label, row.count])).toEqual([
      ["基站", 20],
      ["步行终端", 300],
      ["车载终端", 500],
      ["无人机", 100],
      ["固定摄像头", 100],
      ["双接口中继", 40],
      ["被动监测节点", 30],
      ["干扰机", 10],
    ])
    // The vehicles are told apart as the preset's metadata tells them: aboard trains and in cars.
    expect(mix.rows.find((row) => row.label === "车载终端")?.note).toContain("列车 200")
    expect(mix.rows.find((row) => row.label === "车载终端")?.note).toContain("汽车 300")
  })

  it("gives another breakdown for a preset of another shape, counting nothing it does not hold", () => {
    const mix = nodeMixOf(highSpeedPresetFixture({ stations: 3, pedestrians: 12, trains: 2, cars: 4, uavs: 2, cameras: 5, relays: 2, monitors: 1, jammers: 1 }).bundle)
    expect([mix.stations, mix.terminals, mix.support, mix.total]).toEqual([3, 25, 4, 32])
    expect(mix.rows.find((row) => row.label === "车载终端")?.note).toContain("列车 2")
    expect(mix.rows.find((row) => row.label === "车载终端")?.note).toContain("汽车 4")
  })

  it("lists its nodes as a cast the viewports can draw before any run, each with its role and where it starts", () => {
    const cast = castMetaOf(highSpeedPresetFixture({ stations: 2, pedestrians: 3, relays: 1, jammers: 1, trains: 0, cars: 0, uavs: 0, cameras: 0, monitors: 0 }).bundle)
    expect(cast.frame_count).toBe(0)
    expect(cast.nodes).toHaveLength(7)
    expect(cast.nodes.map((node) => [node.node_id, node.role, node.terminal_type])).toEqual([
      ["bs-01", "gateway", "base_station"],
      ["bs-02", "gateway", "base_station"],
      ["relay-01", "relay", "relay"],
      ["jam-01", "jammer", "jammer"],
      ["ue-ped-000", "terminal", "pedestrian"],
      ["ue-ped-001", "terminal", "pedestrian"],
      ["ue-ped-002", "terminal", "pedestrian"],
    ])
    expect(cast.nodes[0]?.position_m).toEqual([0, 40, 25])
    // An access link says which station serves a terminal.
    expect(cast.nodes[4]?.serving_node_id).toBe("bs-01")
    expect(cast.nodes[5]?.serving_node_id).toBe("bs-02")
  })

  it("moves only the nodes a stream reported on, to where their newest reports put them", () => {
    const scene = { nodes: [{ id: "ue-veh-000", position: [0, 0, 0] as const }, { id: "ue-uav-000", position: [1, 1, 1] as const }] }
    const moved = withLivePositions(scene as never, [
      { nodeId: "ue-veh-000", positionM: [1200, 0, 3], interfaceId: null, key: "", status: "live", lastSeq: 1, lastEventTimestampUtc: null, lastIngestedAtUtc: null, velocityMps: null, payloads: {} },
    ])
    expect(moved.nodes.map((node) => node.position)).toEqual([[1200, 0, 3], [1, 1, 1]])
    // The scene the page had is not written into.
    expect(scene.nodes[0]?.position).toEqual([0, 0, 0])
  })
})

describe("the factory's demonstrations", () => {
  it("are the scenes of the factory hall, five of them, each named as the library names it", () => {
    const demos = factoryDemosOf(factoryScenesFixture().bundles)
    expect(demos.map((demo) => demo.bundle_id)).toEqual([...FACTORY_DEMO_IDS])
    expect(demos.map((demo) => demo.name)).toEqual(FACTORY_DEMO_IDS.map((id) => FACTORY_DEMO_NAMES[id]))
  })

  it("leave out the scenes of other places", () => {
    const listing = factoryScenesFixture().bundles
    expect(factoryDemosOf([...listing, { ...listing[0]!, bundle_id: "campus-scene", venue_id: "campus-binjiang" }])).toHaveLength(5)
  })

  it("offer a demonstration's base stations as the ones a disturbance may take off the air", () => {
    expect(stationsOf(factoryDemoBundleFixture("factory-demo-agv-inspection").bundle)).toEqual(["bs-1", "bs-2"])
  })

  it("add a disturbance to a copy of the script as the platform would write it: the station off at one moment and on later", () => {
    const bundle = factoryDemoBundleFixture("factory-demo-agv-inspection").bundle
    const disturbed = withStationOutage(bundle, { stationId: "bs-2", atS: 12.5, durationS: 10 })

    expect(disturbed.timeline_actions.map((action) => [action.action_id, action.at_s, action.target_id, action.params["on"]])).toEqual([
      ["move-agv-01-10", 10, "agv-01", undefined],
      ["disturbance-bs-2-off", 12.5, "bs-2", false],
      ["disturbance-bs-2-on", 22.5, "bs-2", true],
      ["move-agv-02-25", 25, "agv-02", undefined],
    ])
    // The demonstration the platform ships is not written into.
    expect(bundle.timeline_actions).toHaveLength(2)
  })

  it("replace a disturbance added before, and keep the times inside the run", () => {
    const bundle = factoryDemoBundleFixture("factory-demo-agv-inspection").bundle
    const twice = withStationOutage(withStationOutage(bundle, { stationId: "bs-1", atS: 5, durationS: 5 }), { stationId: "bs-2", atS: 58, durationS: 30 })
    expect(twice.timeline_actions.filter((action) => action.action_id.startsWith("disturbance-")).map((action) => action.action_id)).toEqual(["disturbance-bs-2-off", "disturbance-bs-2-on"])
    expect(twice.timeline_actions.at(-1)?.at_s).toBe(60)
    expect(withStationOutage(bundle, { stationId: "bs-2", atS: -4, durationS: 3 }).timeline_actions.find((action) => action.action_id === "disturbance-bs-2-off")?.at_s).toBe(0)
  })

  it("list a script in the order it runs, naming what each action does and which a person added", () => {
    const rows = timelineRowsOf(withStationOutage(factoryDemoBundleFixture("factory-demo-bs-coordination").bundle, { stationId: "bs-1", atS: 30, durationS: 5 }))
    expect(rows.map((row) => [row.actionId, row.word, row.targetId, row.detail, row.disturbance])).toEqual([
      ["bs-2-off-20", "基站启停", "bs-2", "关闭基站", false],
      ["disturbance-bs-1-off", "基站启停", "bs-1", "关闭基站", true],
      ["disturbance-bs-1-on", "基站启停", "bs-1", "开启基站", true],
      ["bs-2-on-40", "基站启停", "bs-2", "开启基站", false],
    ])
    expect(timelineRowsOf(factoryDemoBundleFixture("factory-demo-agv-inspection").bundle)[0]?.detail).toBe("沿路线 agv-patrol-1")
    expect(timelineRowsOf(factoryDemoBundleFixture("factory-demo-field-reconstruction").bundle)[0]?.detail).toBe("采样 rsrp_dbm")
  })
})

describe("the way into a subpage and back", () => {
  it("carries the workbench's context into the subpage's address", () => {
    const path = subpageEntryPath("/twin/algorithms", { returnTo: "/twin/workbench?venue=lab-studio", runId: "run-1", simTimeS: "12.3", scrollY: 840 })
    expect(path).toBe("/twin/algorithms?return_to=%2Ftwin%2Fworkbench%3Fvenue%3Dlab-studio&run_id=run-1&sim_time_s=12.3&scroll_y=840")
    expect(subpageEntryPath("/twin/pipeline", { returnTo: "/twin/workbench?venue=lab-studio", sessionId: "session-9", runId: null, simTimeS: undefined })).toBe(
      "/twin/pipeline?return_to=%2Ftwin%2Fworkbench%3Fvenue%3Dlab-studio&session_id=session-9",
    )
  })

  it("leads back to the workbench as it was left, with whatever the subpage was told since written into it", () => {
    const back = subpageReturnPath(params("return_to=%2Ftwin%2Fworkbench%3Fvenue%3Dlab-studio%26run_id%3Drun-old%26sim_time_s%3D5&run_id=run-9&scroll_y=840"))
    expect(back).toBe("/twin/workbench?venue=lab-studio&run_id=run-9&sim_time_s=5&scroll_y=840")
    // With nothing added, the workbench's own address is the way back.
    expect(subpageReturnPath(params("return_to=%2Ftwin%2Fworkbench%3Fvenue%3Dlab-studio"))).toBe("/twin/workbench?venue=lab-studio")
  })

  it("is no way back at all where the address names no twin page to return to", () => {
    expect(subpageReturnPath(params("run_id=run-1"))).toBeNull()
    const foreign = [
      "https://elsewhere.example/twin",
      "//elsewhere.example/twin",
      "javascript:alert(1)",
      // Out of the twin's pages by climbing, written plainly, encoded, or with the other separator.
      "/twin/../../etc",
      "/twin/%2e%2e/%2e%2e/etc/passwd",
      "/twin/.%2E/workbench",
      "/twin\\..\\..\\etc",
      "/twin/%5c..%5cetc",
      "/twin/%2E%2E",
      // Another place of this console that only begins with the same letters.
      "/twinx/workbench",
      "/twin-workbench",
    ]
    for (const path of foreign) {
      expect(isTwinPagePath(path)).toBe(false)
      expect(subpageReturnPath(params(`return_to=${encodeURIComponent(path)}`))).toBeNull()
    }
    expect(isTwinPagePath("/twin")).toBe(true)
    expect(isTwinPagePath("/twin/workbench?venue=lab-studio")).toBe(true)
    // A colon inside what the address carries is no way to another place.
    expect(isTwinPagePath("/twin/workbench?venue=lab-studio&note=a:b")).toBe(true)
  })

  it("reads how far down the workbench was, and says what the page's data comes from", () => {
    expect(scrollYOf(params("scroll_y=840"))).toBe(840)
    expect(scrollYOf(params("scroll_y=-3"))).toBeNull()
    expect(scrollYOf(params(""))).toBeNull()
    expect(contextSummary(params("run_id=run-9&sim_time_s=12.3"))).toBe("来自工作台：运行 run-9 · 仿真时刻 12.3 s")
    expect(contextSummary(params(""))).toBe("")
    expect(subpageContextOf(params("return_to=%2Ftwin%2Fworkbench&session_id=s1"))).toMatchObject({ returnTo: "/twin/workbench", sessionId: "s1", runId: null })
  })
})
