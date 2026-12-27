import { LineSegments, Mesh, Points, Scene, Vector3 } from "three"
import type { PointsMaterial } from "three"
import { afterEach, describe, expect, it, vi } from "vitest"
import { chartThemeFor } from "../../ui/chartTheme"
import type { CoverageFieldResponseJson, PlaybackMetaJson, TerminalWindowSampleJson, TwinVenueJson } from "../api/types"
import { HANDOVER, OCCLUSION, playbackFrameFixture, playbackMetaFixture, stationSampleFixture, terminalId, terminalSampleFixture, venueFixture } from "../api/twinFixtures"
import { buildTwinScene } from "../shared/twinScene"
import type { TwinScene } from "../shared/twinScene"
import { coverageCellsOf, coverageOfDelta, coverageOfField } from "./coverageOverlay"
import { DRONE_FLIGHT_M } from "./bodies"
import { coverageColour } from "../shared/coverageColours"
import { MARK_PX, TRAFFIC_DOT_PX } from "./marks"
import type { TagRect } from "./marks"
import { PLACE_COLOURS } from "./placeColours"
import { SkyAndLight } from "./sky"
import { poseForPreset } from "./cameraRig"
import { sceneColoursOf } from "./TwinScene3D"
import { HANDOVER_RING_SECONDS, TwinScene3D, worldOf } from "./TwinScene3D"

const theme = chartThemeFor("light")

/** A building of the park, as the venue gives it. */
function building(index: number, x: number, y: number, width: number, depth: number, height: number, material = "concrete"): TwinVenueJson["obstacles"][number] {
  return {
    obstacle_id: `bldg-${String(index).padStart(3, "0")}`,
    name: index < 63 ? "核心楼" : "背景楼",
    shape: "box",
    position_m: [x, y, 0],
    size_m: [width, depth, height],
    rotation_deg: [0, 0, 0],
    footprint_m: null,
    material,
    attenuation_db: 14,
    editable: true,
    site_locked: false,
  }
}

/** A rectangle of scenery, as the venue gives it. */
function patch(sceneryId: string, kind: "road" | "green" | "river", name: string, x: number, y: number, across: number, along: number, attributes: Record<string, string> = {}): TwinVenueJson["scenery"][number] {
  return { scenery_id: sceneryId, kind, name, position_m: [x, y, 0], size_m: [across, along, 0], rotation_deg: [0, 0, 0], points_m: [], attributes }
}

/** The park of the reference, in short: 312 buildings on a grid of streets, three parks, a river with two bridges, trees and routes. */
function parkVenue(): TwinVenueJson {
  const base = venueFixture()
  const buildings: TwinVenueJson["obstacles"][number][] = []
  let index = 0
  // The core: 63 buildings in six rows of streets.
  for (let row = 0; row < 5; row += 1) {
    for (let column = 0; column < 13; column += 1) {
      if (buildings.length >= 63) {
        break
      }
      buildings.push(building(index, -360 + column * 60, -230 + row * 115, 34, 26, 14 + ((index * 7) % 9) * 8))
      index += 1
    }
  }
  // The backdrop: 249 buildings around the core.
  for (let ring = 0; buildings.length < 312; ring += 1) {
    for (let step = 0; step < 60 && buildings.length < 312; step += 1) {
      buildings.push(building(index, -850 + ((step * 29 + ring * 37) % 1700), ring % 2 === 0 ? -700 + ring * 12 : 640 - ring * 12, 40, 30, 18 + ((index * 5) % 11) * 7))
      index += 1
    }
  }
  const trees = Array.from({ length: 200 }, (_, tree) => ({
    scenery_id: `tree-${String(tree).padStart(4, "0")}`,
    kind: "tree" as const,
    name: "树",
    position_m: [-400 + ((tree * 53) % 800), -290 + ((tree * 37) % 580), 0] as const,
    size_m: [5, 5, 6] as const,
    rotation_deg: [0, 0, 0] as const,
    points_m: [],
    attributes: {},
  }))
  return {
    ...base,
    venue_id: "campus-binjiang",
    name: "滨江科创园",
    kind: "campus_3d",
    bounds_m: [-896, 896, -768, 768, 0, 128],
    obstacles: buildings,
    scenery: [
      patch("road-east-west-0", "road", "街", 0, 0, 1792, 19, { lanes: "4" }),
      patch("road-north-south-0", "road", "街", 240, 0, 19, 1500, { lanes: "4" }),
      patch("park-0", "green", "湖面公园", -300, 0, 100, 90),
      patch("park-1", "green", "球场公园", 300, 0, 100, 90),
      patch("park-2", "green", "广场公园", 0, 200, 100, 90),
      patch("riverside-green", "green", "滨江绿带", 0, -304, 1792, 13),
      patch("river", "river", "滨江", 0, -408, 1792, 177, { width_m: "177" }),
      patch("bridge-west", "road", "桥", -240, -408, 24, 177, { lanes: "2" }),
      patch("bridge-east", "road", "桥", 240, -408, 24, 177, { lanes: "2" }),
      ...trees,
    ],
    routes: [
      { route_id: "walk-1", name: "步行环线 1", waypoints_m: [[-300, -45, 0], [-200, -45, 0], [-200, 45, 0], [-300, 45, 0]], closed_loop: true, default_speed_mps: 1.2 },
      { route_id: "drive-1", name: "车行环路 1", waypoints_m: [[-880, -9, 0], [880, -9, 0]], closed_loop: false, default_speed_mps: 8 },
    ],
  }
}

const PARK_COUNTS = { stations: 5, pedestrians: 144, vehicles: 32, cameras: 24 }
const TERMINALS = PARK_COUNTS.pedestrians + PARK_COUNTS.vehicles + PARK_COUNTS.cameras

/** The park's cast and one window of its run: five stations on roofs, and its 200 terminals in the reference's mix. */
function parkScene(windowIndex = 0, selectedNodeId: string | null = null): TwinScene {
  const venue = parkVenue()
  const roof = (index: number) => venue.obstacles[index * 12]!
  const stations = Array.from({ length: PARK_COUNTS.stations }, (_, index) => ({
    node_id: `gnb-0${index + 1}`,
    role: "gateway" as const,
    terminal_type: "base_station",
    position_m: [roof(index).position_m[0], roof(index).position_m[1], roof(index).size_m[2] + 4] as const,
    serving_node_id: null,
  }))
  const typeOf = (number: number): string => (number <= PARK_COUNTS.pedestrians ? "pedestrian" : number <= PARK_COUNTS.pedestrians + PARK_COUNTS.vehicles ? "vehicle" : "fixed_camera")
  const meta: PlaybackMetaJson = {
    ...playbackMetaFixture({ stationCount: 1, terminalCount: 1 }),
    nodes: [
      ...stations,
      ...Array.from({ length: TERMINALS }, (_, index) => ({
        node_id: terminalId(index + 1),
        role: "terminal" as const,
        terminal_type: typeOf(index + 1),
        position_m: [-400 + ((index * 61) % 800), -280 + ((index * 43) % 560), 1.5] as const,
        serving_node_id: `gnb-0${(index % 5) + 1}`,
      })),
    ],
    events: [],
  }
  const frame = playbackFrameFixture(windowIndex, { stationCount: 1, terminalCount: 1 })
  const terminals: TerminalWindowSampleJson[] = Array.from({ length: TERMINALS }, (_, index) => {
    const sample = terminalSampleFixture(index + 1, windowIndex, 5)
    const handed = index + 1 === Number(HANDOVER.terminal.slice(3))
    return {
      ...sample,
      position_m: [-400 + ((index * 61) % 800), -280 + ((index * 43) % 560), 1.5],
      serving_node_id: `gnb-0${((handed ? 1 : index) % 5) + 1}`,
      occluded: index + 1 === 5 && windowIndex === OCCLUSION.fromWindow + 5,
      occluding_obstacle_ids: index + 1 === 5 && windowIndex === OCCLUSION.fromWindow + 5 ? ["bldg-005"] : [],
    }
  })
  return buildTwinScene({
    venue,
    meta,
    frame: {
      ...frame,
      stations: stations.map((station, index) => ({ ...stationSampleFixture(station.node_id, index, windowIndex, TERMINALS), online: index !== 4 })),
      terminals,
      handovers: windowIndex === HANDOVER.windowIndex ? [{ sim_time_s: 12, node_id: terminalId(4), previous_station_id: "gnb-02", target_station_id: "gnb-03", reason: "A3" }] : [],
    },
    selectedNodeId,
  })
}

function parkRig(scene: TwinScene = parkScene()): TwinScene3D {
  const rig = new TwinScene3D(scene, sceneColoursOf(theme))
  rig.resize(1440, 900)
  return rig
}

/** A drawing that answers whatever is asked of it, so that the scene can paint its pictures. */
function anyDrawing(): CanvasRenderingContext2D {
  const target: Record<string, unknown> = { measureText: () => ({ width: 100 }) }
  return new Proxy(target, {
    get(item, property: string) {
      if (property in item) {
        return item[property]
      }
      return () => undefined
    },
    set: () => true,
  }) as unknown as CanvasRenderingContext2D
}

const browserGetContext = HTMLCanvasElement.prototype.getContext

afterEach(() => {
  HTMLCanvasElement.prototype.getContext = browserGetContext
  vi.restoreAllMocks()
})

describe("the room the controls leave", () => {
  /** Where a point of the place is drawn, in pixels of a canvas 1440 by 900. */
  const pixelOf = (rig: TwinScene3D, at: readonly [number, number, number]): readonly [number, number] => {
    const projected = worldOf(at).project(rig.camera)
    return [((projected.x + 1) / 2) * 1440, ((1 - projected.y) / 2) * 900]
  }

  it("keeps the point the camera looks at at the centre of the room its controls leave, so that it stands under no control at a corner", () => {
    const whole = parkRig()
    const target = whole.pose().target
    const [x0, y0] = pixelOf(whole, target)
    expect(x0).toBeCloseTo(720, 5)
    expect(y0).toBeCloseTo(450, 5)

    // A playback bar takes the last 300 pixels of the foot of the room, and the column of named
    // views the last 200 of its right: what the camera looks at moves to the middle of what is left.
    const taken = parkRig()
    taken.resize(1440, 900, { top: 0, right: 200, bottom: 300, left: 0 })
    const [x1, y1] = pixelOf(taken, target)
    expect(x1).toBeCloseTo((1440 - 200) / 2, 5)
    expect(y1).toBeCloseTo((900 - 300) / 2, 5)
  })

  it("keeps the tag of every station of the park inside the room the Twin Workspace leaves its scene, in each view of the whole place", () => {
    // The scene's room in the workspace, in a window of 1440 by 900: 824 by 636, with the viewport's
    // own controls over its top and right.
    const rig = parkRig()
    rig.resize(824, 636, { top: 72, right: 104, bottom: 0, left: 0 })
    const inside = (name: string): string[] => {
      // The tags stand where the camera sees them once a frame has laid them out, as before each frame drawn.
      rig.syncOverlay(824, 636)
      const rect = rig.tagRectOf(name, 824, 636)
      if (rect === null) {
        return [`${name}: no tag`]
      }
      const outside: string[] = []
      if (rect.left < 0) outside.push(`${name} starts at ${rect.left.toFixed(0)}`)
      if (rect.left + rect.width > 824 - 104) outside.push(`${name} ends at ${(rect.left + rect.width).toFixed(0)}`)
      if (rect.top < 72) outside.push(`${name} stands at ${rect.top.toFixed(0)}`)
      if (rect.top + rect.height > 636) outside.push(`${name} reaches ${(rect.top + rect.height).toFixed(0)}`)
      return outside
    }
    const stations = ["gnb-01", "gnb-02", "gnb-03", "gnb-04", "gnb-05"]
    expect(stations.flatMap(inside)).toEqual([])

    // A flight asked for before the room is known ends where the room asks, as a canvas that is
    // resized after a view is asked of it shows.
    const flying = parkRig()
    flying.flyToPreset("overview", parkScene(), null)
    flying.resize(824, 636, { top: 72, right: 104, bottom: 0, left: 0 })
    flying.advance(5)
    const landed = (name: string): TagRect | null => {
      flying.syncOverlay(824, 636)
      return flying.tagRectOf(name, 824, 636)
    }
    for (const name of stations) {
      const rect = landed(name)
      expect(rect, name).not.toBeNull()
      expect(rect!.left, name).toBeGreaterThanOrEqual(0)
      expect(rect!.left + rect!.width, name).toBeLessThanOrEqual(824 - 104)
    }

    rig.flyToPreset("top-down", parkScene(), null)
    rig.advance(5)
    expect(stations.flatMap(inside)).toEqual([])
  })

  it("shows in the room its controls leave what it showed in the whole room, and no less", () => {
    const whole = parkRig()
    const taken = parkRig()
    taken.resize(1440, 900, { top: 0, right: 0, bottom: 300, left: 0 })
    const near = (rig: TwinScene3D, x: number, y: number): readonly number[] | null => rig.groundPointAt(x, y, 1440, 900)

    // The top of the room is the same ray as before, and the line the playback bar stands along
    // shows what the foot of the whole room showed: the place is drawn no smaller for the bar.
    const top = near(whole, 720, 0)?.[1] ?? NaN
    expect(Number.isFinite(top)).toBe(true)
    expect(near(taken, 720, 0)?.[1]).toBeCloseTo(top, 5)
    const foot = near(whole, 720, 900)?.[1] ?? NaN
    expect(Number.isFinite(foot)).toBe(true)
    expect(near(taken, 720, 600)?.[1]).toBeCloseTo(foot, 5)
    // Under the bar lies what a room without it never showed.
    const under = near(taken, 720, 890)?.[1] ?? NaN
    expect(Number.isFinite(under)).toBe(true)
    expect(Math.abs(under - foot)).toBeGreaterThan(1)
  })
})

describe("the ground of the place", () => {
  it("carries the streets with their pavements, the greens and what each holds, the water with its bridges, the routes and the shadows", () => {
    const rig = parkRig()

    expect(rig.groundLayers()).toEqual(
      expect.arrayContaining(["ground", "pavement", "road", "green", "pond", "pitch", "plaza", "river", "route"]),
    )
    expect(rig.groundLayers()).not.toContain("shadow")
  })

  it("is painted into one picture where a canvas offers a drawing, and drawn as shapes in the same colours where none does", () => {
    const plain = parkRig()
    expect(plain.hasGroundTexture()).toBe(false)
    expect(plain.groundLayers()).toContain("road")

    HTMLCanvasElement.prototype.getContext = function getContext(this: HTMLCanvasElement, kind: string) {
      return kind === "2d" ? anyDrawing() : null
    } as unknown as HTMLCanvasElement["getContext"]
    const painted = parkRig()
    expect(painted.hasGroundTexture()).toBe(true)
    // What the ground carries is the same either way.
    expect(painted.groundLayers()).toEqual(plain.groundLayers())
  })
})

describe("the buildings of the place", () => {
  it("are solid, and 312 of them are drawn in as many drawings as they have looks", () => {
    const rig = parkRig()

    expect(rig.obstacleIds()).toHaveLength(312)
    expect(rig.buildingsAreSolid()).toBe(true)
    expect(rig.facadeDrawCount()).toBeLessThanOrEqual(3)
    expect(rig.facadeDrawCount()).toBeGreaterThan(0)
  })

  it("wear the material the venue names", () => {
    const scene = parkScene()
    const venue = parkVenue()
    const mixed: TwinScene = {
      ...scene,
      obstacles: [
        { ...scene.obstacles[0]!, material: "glass" },
        { ...scene.obstacles[1]!, material: "metal" },
        { ...scene.obstacles[2]!, material: "wood" },
        { ...scene.obstacles[3]!, material: "concrete" },
      ],
    }
    const rig = new TwinScene3D(mixed, sceneColoursOf(theme))
    expect(venue.obstacles.length).toBe(312)
    expect(rig.facadeStyleOf("bldg-000")).toMatch(/^glass/)
    expect(rig.facadeStyleOf("bldg-001")).toMatch(/^metal/)
    expect(rig.facadeStyleOf("bldg-002")).toBe("wood")
    expect(rig.facadeStyleOf("bldg-003")).toMatch(/^concrete/)
  })
})

describe("the light of the place", () => {
  it("has a sun that casts shadows, and fades with distance into the colour of the sky at its horizon", () => {
    const rig = parkRig()

    expect(rig.sunCastsShadows()).toBe(true)
    expect(rig.fogColourHex()).toBe(PLACE_COLOURS.horizon)
    expect(rig.skyZenithHex()).toBe(PLACE_COLOURS.zenith)
    expect(rig.skyZenithHex()).not.toBe(rig.fogColourHex())
  })

  it("gives a shadow most of the light of the sun, so that the shadowed side of a street keeps its colour and does not read as black", () => {
    const sky = new SkyAndLight(new Scene())

    // The light the sky and the ground give from every side stands to the sun's as two to three at least.
    expect(sky.skylight.intensity).toBeGreaterThanOrEqual(sky.sun.intensity * (2 / 3))
    sky.dispose()
  })

  it("keeps the shadows fine near the camera and over the whole place far from it, drawing them again only when the view moves elsewhere", () => {
    const rig = parkRig()
    rig.focusShadows()
    expect(rig.takeShadowDirty()).toBe(true)
    expect(rig.takeShadowDirty()).toBe(false)

    // The same view: the shadows are not drawn again.
    rig.focusShadows()
    expect(rig.takeShadowDirty()).toBe(false)
  })
})

describe("what tells a node apart", () => {
  /** The material one drawing of points is drawn with. */
  const pointsMaterialOf = (rig: TwinScene3D, name: string): PointsMaterial => {
    const points = rig.scene.getObjectByName(name)
    if (!(points instanceof Points)) {
      throw new Error(`no drawing named ${name}`)
    }
    return points.material as PointsMaterial
  }

  it("is a mark of a size set in pixels of the page, which does not shrink with distance", () => {
    const rig = parkRig()
    // The renderer scales a point's size by the screen's device pixels itself, so the size stays in pixels of the page.
    expect(pointsMaterialOf(rig, "mark-dot").size).toBe(MARK_PX.dot)
    expect(pointsMaterialOf(rig, "mark-square").size).toBe(MARK_PX.square)
    expect(pointsMaterialOf(rig, "mark-lens").size).toBe(MARK_PX.lens)
    expect(pointsMaterialOf(rig, "traffic").size).toBe(TRAFFIC_DOT_PX)
    expect(pointsMaterialOf(rig, "mark-dot").sizeAttenuation).toBe(false)
    expect(pointsMaterialOf(rig, "traffic").sizeAttenuation).toBe(false)
    expect(rig.markDiameterPx(terminalId(1))).toBe(MARK_PX.dot)
    expect(rig.markDiameterPx(terminalId(PARK_COUNTS.pedestrians + 1))).toBe(MARK_PX.square)
    expect(rig.markDiameterPx(terminalId(TERMINALS))).toBe(MARK_PX.lens)

    rig.setPose({ position: [0, -300, 200], target: [0, 0, 0] })
    rig.syncOverlay(1440, 900)
    const atOne = pointsMaterialOf(rig, "mark-dot").size
    rig.setPose({ position: [-398, -278, 2.5], target: [-400, -280, 1.5] })
    rig.syncOverlay(1440, 900)

    expect(pointsMaterialOf(rig, "mark-dot").size).toBe(atOne)
    expect(pointsMaterialOf(rig, "traffic").size).toBe(TRAFFIC_DOT_PX)
  })

  it("draws a terminal in the colour of its station, and a station's tag in the station's own colour", () => {
    const scene = parkScene()
    const rig = parkRig(scene)
    const station = scene.nodes.find((node) => node.id === "gnb-02")
    const terminal = scene.nodes.find((node) => node.id === terminalId(2))
    if (station === undefined || terminal === undefined) {
      throw new Error("no cast")
    }

    expect(terminal.servingId).toBe("gnb-02")
    expect(rig.nodeColourHex(terminal.id)).toBe(rig.nodeColourHex("gnb-02"))
    expect(rig.nodeColourHex("gnb-01")).not.toBe(rig.nodeColourHex("gnb-02"))
    expect(rig.nodeColourHex("gnb-01")).toBe(theme.palette[0])
  })
})

describe("the bodies near the camera", () => {
  it("stand under the marks of the nodes the camera is near, and nowhere else", () => {
    const scene = parkScene()
    const rig = parkRig(scene)
    const walker = scene.nodes.find((node) => node.id === terminalId(1))
    if (walker === undefined) {
      throw new Error("no pedestrian")
    }
    // From across the park, no node is near enough for a body: each is its mark.
    rig.setPose(poseForPreset("top-down", scene.bounds))
    rig.update(scene)
    expect(rig.bodiesShown()).toEqual([])

    // Come to a pedestrian: it and whatever stands within a hundred and twenty metres have bodies.
    rig.setPose({ position: [walker.position[0] + 6, walker.position[1] - 9, walker.position[2] + 6], target: walker.position })
    rig.update(scene)
    expect(rig.bodiesShown()).toContain(walker.id)
    const near = scene.nodes.filter((node) => node.kind === "terminal" && Math.hypot(node.position[0] - walker.position[0], node.position[1] - walker.position[1]) <= 110)
    for (const node of near) {
      expect(rig.bodiesShown()).toContain(node.id)
    }
    // A station is never one of them: it is drawn as a mast.
    expect(rig.bodiesShown().some((id) => id.startsWith("gnb-"))).toBe(false)
  })

  it("stand on the ground under their node, or on the roof it stands on, though a node is reported at the height of its antenna; a drone flies at its node's height", () => {
    const scene = parkScene()
    const walker = scene.nodes.find((node) => node.id === terminalId(1))
    const roof = parkVenue().obstacles[0]
    if (walker === undefined || roof === undefined) {
      throw new Error("no cast")
    }
    // A car in the street beside the walker, a camera fixed to the roof of a building, and a drone
    // flying thirty metres over the walker: each is reported at the height of its antenna.
    const beside = (id: string, terminalType: string, position: readonly [number, number, number]): TwinScene["nodes"][number] => ({ ...walker, id, terminalType, position })
    const car = beside("veh-beside", "vehicle", [walker.position[0] + 2, walker.position[1] + 2, 1.5])
    const onRoof = beside("cam-roof", "fixed_camera", [roof.position_m[0], roof.position_m[1], roof.size_m[2] + 0.5])
    const drone = beside("uav-over", "uav", [walker.position[0] + 3, walker.position[1] + 3, 30])
    const rig = parkRig(scene)
    rig.setPose({ position: [walker.position[0] + 6, walker.position[1] - 9, walker.position[2] + 6], target: walker.position })
    const flown: TwinScene = { ...scene, nodes: [...scene.nodes, car, onRoof, drone] }
    rig.update(flown)
    expect(rig.bodiesShown()).toEqual(expect.arrayContaining([walker.id, car.id, onRoof.id, drone.id]))

    // The walker and the car stand on the pavement under them all the same.
    expect(rig.bodyStandsAt(walker.id)).toEqual([walker.position[0], walker.position[1], 0])
    expect(rig.bodyStandsAt(car.id)).toEqual([car.position[0], car.position[1], 0])
    // The camera's pole stands on the roof it is fixed to.
    expect(rig.bodyStandsAt(onRoof.id)).toEqual([onRoof.position[0], onRoof.position[1], roof.size_m[2]])
    // A drone's figure is built a walker's height over its origin: the origin is that far under the drone.
    expect(rig.bodyStandsAt(drone.id)).toEqual([drone.position[0], drone.position[1], 30 - DRONE_FLIGHT_M])
    // A station has no body: it is a mast.
    expect(rig.bodyStandsAt("gnb-01")).toBeNull()
  })

  it("face the way their node is moving, and keep facing it while it stands still", () => {
    const scene = parkScene()
    const rig = parkRig(scene)
    const walker = scene.nodes.find((node) => node.id === terminalId(1))
    if (walker === undefined) {
      throw new Error("no pedestrian")
    }
    rig.setPose({ position: [walker.position[0] + 6, walker.position[1] - 9, walker.position[2] + 6], target: walker.position })
    rig.update(scene)
    // It has not moved yet: it faces north.
    expect(rig.bodyHeadingDeg(walker.id)).toBe(0)

    const moved: TwinScene = { ...scene, nodes: scene.nodes.map((node) => (node.id === walker.id ? { ...node, position: [node.position[0] + 2, node.position[1], node.position[2]] } : node)) }
    rig.update(moved)
    // It went east: it faces east.
    expect(rig.bodyHeadingDeg(walker.id)).toBeCloseTo(90, 3)
    rig.update(moved)
    expect(rig.bodyHeadingDeg(walker.id)).toBeCloseTo(90, 3)
  })
})

describe("a station", () => {
  it("stands on the roof under it, with a mast, panels and a tag that names it", () => {
    const rig = parkRig()
    const scene = parkScene()

    for (const station of ["gnb-01", "gnb-02", "gnb-03", "gnb-04"]) {
      expect(rig.stationStandsOn(station)).not.toBeNull()
      expect(rig.stationParts(station)).toEqual(["mast", "panels", "tag"])
      expect(rig.stationTagText(station)).toBe(station)
    }
    // The mast stands on the building the venue put under the station.
    const under = scene.obstacles.find((obstacle) => obstacle.id === rig.stationStandsOn("gnb-01"))
    const first = scene.nodes.find((node) => node.id === "gnb-01")
    expect(first?.position[2]).toBe((under?.size[2] ?? -1) + 4)
  })

  it("stands on the ground where no building is under it", () => {
    const scene = buildTwinScene({ venue: venueFixture(), meta: playbackMetaFixture({ stationCount: 2, terminalCount: 6 }), frame: null, selectedNodeId: null })
    const rig = new TwinScene3D(scene, sceneColoursOf(theme))
    // The laboratory's stations stand at (8, 22) and (20, 22), over open floor.
    expect(rig.stationStandsOn("gnb-01")).toBeNull()
    expect(rig.stationParts("gnb-01")).toEqual(["mast", "panels", "tag"])
  })
})

describe("the lines and what happens on them", () => {
  it("are drawn in the colour of each terminal's station, with as many dots as the traffic's rate, running the way it ran", () => {
    const rig = parkRig()
    const lines = rig.accessLines()
    expect(lines).toHaveLength(TERMINALS)
    expect(lines.every((line) => line.colour === rig.nodeColourHex(line.stationId))).toBe(true)
    const first = lines[0]!
    expect(first.dots).toBeGreaterThanOrEqual(1)
    expect(first.direction).toBe("uplink")
    expect(rig.trafficDotsOf(first.terminalId)).toEqual({ dots: first.dots, direction: "uplink" })
  })

  it("are drawn bright for the station chosen on the page, and for a terminal chosen on the page", () => {
    const rig = parkRig()
    expect(rig.accessLines().some((line) => line.emphasised)).toBe(false)

    rig.update(parkScene(), "gnb-03")
    const emphasised = rig.accessLines().filter((line) => line.emphasised)
    expect(emphasised.length).toBeGreaterThan(0)
    expect(emphasised.every((line) => line.stationId === "gnb-03")).toBe(true)
  })

  it("are stilled when a page stills the traffic, and the scene then stops moving of its own accord", () => {
    const rig = parkRig()
    expect(rig.isAnimating()).toBe(true)

    rig.setTrafficFlowing(false)

    expect(rig.isAnimating()).toBe(false)
  })
})

describe("the mark of a handover and the mark of a blockage", () => {
  it("rings a terminal in the window it hands over in, and names the station it came to", () => {
    const rig = parkRig(parkScene(HANDOVER.windowIndex))

    expect(rig.handoverPulseIds()).toEqual([terminalId(4)])
    expect(rig.handoverMarks()).toEqual([{ nodeId: terminalId(4), fromId: "gnb-02", toId: "gnb-03", label: "切换 → gnb-03" }])
    expect(rig.tagTextOf(terminalId(4))).toBe("切换 → gnb-03")

    // The ring spreads for a moment and is gone, and the tag with it.
    rig.advance(2)
    expect(rig.handoverPulseIds()).toEqual([])
    expect(rig.handoverMarks()).toEqual([])
    expect(rig.tagTextOf(terminalId(4))).toBeNull()
  })

  it("outlines the building that blocks a chosen terminal's way, draws the ray through it, and names the terminal as blocked", () => {
    const scene = parkScene(OCCLUSION.fromWindow + 5)
    expect(scene.nodes.find((node) => node.id === terminalId(5))?.occluded).toBe(true)
    const rig = parkRig(scene)
    expect(rig.blockageMarkOf(terminalId(5))).toBeNull()

    rig.update(parkScene(OCCLUSION.fromWindow + 5, terminalId(5)), terminalId(5))

    expect(rig.blockageMarkOf(terminalId(5))).toEqual({ nodeId: terminalId(5), blockingObstacleIds: ["bldg-005"], label: "遮挡" })
    expect(rig.highlightedObstacleIds()).toEqual(["bldg-005"])
    expect(rig.rayCount()).toBe(1)
    expect(rig.tagTextOf(terminalId(5))).toBe("ue-005 · 遮挡")
  })

  it("lays the wash over a blocking building outside its walls, so that it does not lie in them", () => {
    const rig = parkRig(parkScene(OCCLUSION.fromWindow + 5, terminalId(5)))
    const wash = rig.scene.getObjectByName("blockage-wash-bldg-005")
    const building = parkScene().obstacles.find((obstacle) => obstacle.id === "bldg-005")
    if (!(wash instanceof Mesh) || building === undefined) {
      throw new Error("no wash over the building")
    }
    // The building's box in the scene's axes: its position is its foot's centre, and its depth runs along −y.
    const [x, y, z] = building.position
    const [width, depth, height] = building.size
    const walls: readonly (readonly [number, number])[] = [
      [x - width / 2, x + width / 2],
      [z, z + height],
      [-y - depth / 2, -y + depth / 2],
    ]
    wash.geometry.computeBoundingBox()
    const local = wash.geometry.boundingBox!
    // Every corner of the wash, in the scene's axes, lies a hair outside the walls' box on every axis.
    const corners = [local.min, local.max]
    for (const cx of corners) {
      for (const cy of corners) {
        for (const cz of corners) {
          const corner = new Vector3(cx.x, cy.y, cz.z).applyMatrix4(wash.matrixWorld)
          const outside = [corner.x, corner.y, corner.z].map((value, axis) => {
            const [low, high] = walls[axis]!
            return value < low ? low - value : value > high ? value - high : 0
          })
          expect(Math.min(...outside)).toBeGreaterThan(0.001)
        }
      }
    }
    // A hair, and no more: the wash is the building's own size, and not another building.
    expect(local.max.x - local.min.x).toBeLessThan(width * 1.01)
    expect(local.max.y - local.min.y).toBeLessThan(height * 1.01)
    expect(local.max.z - local.min.z).toBeLessThan(depth * 1.01)

    // The outline drawn round the same building stands on the ground and reaches its roof: a
    // building's place is its foot, and the outline is lifted to stand as the walls are drawn.
    const outline = rig.scene.getObjectByName("blockage-bldg-005")
    if (!(outline instanceof LineSegments)) {
      throw new Error("no outline round the building")
    }
    const drawn = outline.geometry.clone().applyMatrix4(outline.matrixWorld)
    drawn.computeBoundingBox()
    expect(drawn.boundingBox!.min.y).toBeCloseTo(walls[1]![0], 3)
    expect(drawn.boundingBox!.max.y).toBeCloseTo(walls[1]![1], 3)
    drawn.dispose()
  })

  it("rings a handover once in the window it happened in: drawn again after its ring has faded, the same window neither rings it nor tags it, and another window rings its own", () => {
    const scene = parkScene(HANDOVER.windowIndex)
    const rig = parkRig(scene)
    expect(rig.handoverPulseIds()).toEqual([terminalId(4)])
    rig.advance(HANDOVER_RING_SECONDS + 0.1)
    expect(rig.handoverPulseIds()).toEqual([])
    expect(rig.tagTextOf(terminalId(4))).toBeNull()

    // A page draws the same window again when a node is chosen while the playback is paused on it.
    rig.update(parkScene(HANDOVER.windowIndex, terminalId(4)), terminalId(4))

    expect(rig.handoverPulseIds()).toEqual([])
    expect(rig.handoverMarks()).toEqual([])
    expect(rig.tagTextOf(terminalId(4))).toBe("ue-004")

    // The window after carries a handover of its own: it rings.
    const next: TwinScene = { ...parkScene(HANDOVER.windowIndex + 1), handoverPulses: [{ ...scene.handoverPulses[0]!, simTimeS: (scene.simTimeS ?? 0) + 0.1 }] }
    expect(next.simTimeS).not.toBe(scene.simTimeS)
    rig.update(next)

    expect(rig.handoverPulseIds()).toEqual([terminalId(4)])
    expect(rig.tagTextOf(terminalId(4))).toBe("切换 → gnb-03")
  })
})

/** A coverage field over the middle of the park: four points of reference-signal power. */
function fieldFixture(): CoverageFieldResponseJson {
  return {
    field_id: "field-1",
    venue_id: "campus-binjiang",
    venue_version: "2.0.0",
    run_id: null,
    grid: { bounds_m: [-10, 10, -10, 10], step_m: 10, height_m: 1.5, method: "builtin_ray_caster" },
    source: "builtin_ray_caster",
    metric: "rsrp_dbm",
    unit: "dBm",
    values: [
      [-110, -90],
      [-90, -70],
    ],
    confidence_level: "model_assumption",
    artifact_sha256: null,
  }
}

describe("a coverage field over the ground", () => {
  it("is laid over the ground with its legend, and taken away when a page asks for none", () => {
    const rig = parkRig()
    expect(rig.hasCoverage()).toBe(false)

    rig.setCoverage(coverageOfField(fieldFixture()))

    expect(rig.hasCoverage()).toBe(true)
    expect(rig.coverageLegend()?.name).toContain("RSRP")
    expect(rig.coverageLegend()?.ticks.map((tick) => tick.value)).toEqual(["-110", "-90", "-70"])
    expect(rig.coverageLegend()?.source).toBe("builtin_ray_caster")

    rig.setCoverage(null)
    expect(rig.hasCoverage()).toBe(false)
    expect(rig.coverageLegend()).toBeNull()
  })

  it("gives a point the colour the plan gives it", () => {
    const rig = parkRig()
    const field = fieldFixture()
    rig.setCoverage(coverageOfField(field))

    // The weakest point reads as the plan's weakest, and the strongest as its strongest.
    expect(rig.coverageColourAt(-10, -10)).toBe(coverageColour(-110, theme))
    expect(rig.coverageColourAt(0, 0)).toBe(coverageColour(-70, theme))
    expect(rig.coverageColourAt(0, 0)).not.toBe(rig.coverageColourAt(-10, -10))
  })

  it("lays the same cells as the plan, from the grid's first point: one cell of the grid's step for each of its points", () => {
    // A field the gateway answers for a grid of two points by two, and one for three by three.
    const fields: CoverageFieldResponseJson[] = [
      fieldFixture(),
      { ...fieldFixture(), values: [
        [-110, -95, -80],
        [-105, -90, -75],
        [-100, -85, -70],
      ] },
    ]
    for (const field of fields) {
      const rig = parkRig()
      const spec = coverageOfField(field)
      rig.setCoverage(spec)
      const mesh = rig.scene.getObjectByName("coverage")
      if (!(mesh instanceof Mesh)) {
        throw new Error("no coverage field is drawn")
      }
      mesh.geometry.computeBoundingBox()
      const box = mesh.geometry.boundingBox
      if (box === null) {
        throw new Error("the field has no plane")
      }
      // The plane lies flat, its own width running east and its own height running north.
      /** The two ends of a stretch of ground, in metres. */
      type Ends = readonly [number, number]
      const drawn: { readonly east: Ends; readonly north: Ends } = {
        east: [mesh.position.x + box.min.x, mesh.position.x + box.max.x],
        north: [-mesh.position.z + box.min.y, -mesh.position.z + box.max.y],
      }
      const cells = coverageCellsOf(spec)
      const plan: { readonly east: Ends; readonly north: Ends } = {
        east: [Math.min(...cells.map((cell) => cell.x)), Math.max(...cells.map((cell) => cell.x + spec.stepM))],
        north: [Math.min(...cells.map((cell) => cell.y)), Math.max(...cells.map((cell) => cell.y + spec.stepM))],
      }
      const pairs: readonly (readonly [Ends, Ends])[] = [
        [drawn.east, plan.east],
        [drawn.north, plan.north],
      ]
      for (const [asDrawn, asPlanned] of pairs) {
        expect(asDrawn).toEqual([expect.closeTo(asPlanned[0], 6), expect.closeTo(asPlanned[1], 6)])
      }
    }
  })

  it("gives a point the colour of the cell it lies in, as the plan paints that cell: the colour of the point the cell starts from", () => {
    const rig = parkRig()
    rig.setCoverage(coverageOfField(fieldFixture()))

    // Halfway between two points of the grid is still the cell of the point to its west and south.
    expect(rig.coverageColourAt(-5, -5)).toBe(coverageColour(-110, theme))
    expect(rig.coverageColourAt(5, 5)).toBe(coverageColour(-70, theme))
    // Past the last cell there is no field.
    expect(rig.coverageColourAt(11, 0)).toBeNull()
  })

  it("lays a difference against a baseline in the two hues of a difference", () => {
    const rig = parkRig()
    rig.setCoverage(
      coverageOfDelta({
        baseline_field_id: "a",
        field_id: "b",
        grid: fieldFixture().grid,
        delta_db: [
          [-10, 0],
          [0, 10],
        ],
        mean_delta_db: 0,
        min_delta_db: -10,
        max_delta_db: 10,
        confidence_level: "model_assumption",
      }),
    )
    expect(rig.coverageLegend()?.name).toContain("差值")
    // Weaker on one side, stronger on the other: never one colour.
    expect(rig.coverageColourAt(-10, -10)).not.toBe(rig.coverageColourAt(10, 10))
  })
})
