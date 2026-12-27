import { describe, expect, it } from "vitest"
import { playbackMetaFixture, venueFixture } from "../api/twinFixtures"
import { CAMERA_PRESET_OF_KEY, CAMERA_PRESETS } from "../shared/cameraPresets"
import { buildTwinScene } from "../shared/twinScene"
import type { SceneBounds, TwinScene } from "../shared/twinScene"
import { azimuthOf, clampTarget, distanceRangeOf, focusPose, interpolatePose, landmarksOf, lensForView, narrowRoomFactor, poseForPreset } from "./cameraRig"
import type { CameraPose } from "./cameraRig"

const bounds: SceneBounds = { minX: 0, maxX: 40, minY: 0, maxY: 24, minZ: 0, maxZ: 4 }
const centre: readonly [number, number, number] = [20, 12, 2]
/** The park of the reference: 1,792 m from west to east and 1,536 m from south to north. */
const park: SceneBounds = { minX: -896, maxX: 896, minY: -768, maxY: 768, minZ: 0, maxZ: 128 }

const distance = (a: readonly number[], b: readonly number[]): number => Math.hypot(a[0]! - b[0]!, a[1]! - b[1]!, a[2]! - b[2]!)

describe("the named views of a place", () => {
  it("look at the whole place from above its south side", () => {
    const pose = poseForPreset("overview", bounds)

    expect(pose.target).toEqual(centre)
    expect(pose.position[1]).toBeLessThan(bounds.minY)
    expect(pose.position[2]).toBeGreaterThan(bounds.maxZ)
    expect(distance(pose.position, pose.target)).toBeGreaterThan(20)
  })

  it("look straight down on it", () => {
    const pose = poseForPreset("top-down", bounds)

    expect([pose.position[0], pose.position[1]]).toEqual([centre[0], centre[1]])
    expect(pose.position[2]).toBeGreaterThan(bounds.maxZ)
  })

  it("look at the place from outside one of its corners, from lower down", () => {
    const overview = poseForPreset("overview", bounds)
    const pose = poseForPreset("corner", bounds)

    expect(pose.position[0]).toBeLessThan(bounds.minX)
    expect(pose.position[1]).toBeLessThan(bounds.minY)
    expect(pose.position[2]).toBeLessThan(overview.position[2])
    expect(pose.target).toEqual(centre)
  })

  it("keep a followed node in view from behind and above it", () => {
    const pose = poseForPreset("follow", bounds, [12, 8, 0.6])

    expect(pose.target).toEqual([12, 8, 0.6])
    expect(pose.position[1]).toBeLessThan(8)
    expect(pose.position[2]).toBeGreaterThan(0.6)
    // Near enough to read the node by, where the place is a room or a corridor thirteen kilometres long.
    const room = poseForPreset("follow", bounds, [12, 8, 0.6])
    const corridor = poseForPreset("follow", { ...bounds, maxX: 13_200, maxY: 1_600 }, [600, 0, 1.5])
    expect(distance(room.position, room.target)).toBeLessThan(40)
    expect(distance(corridor.position, corridor.target)).toBeLessThan(80)
  })

  it("come close to one node when a person asks where it is", () => {
    const pose = focusPose([30, 3, 1], bounds)

    expect(pose.target).toEqual([30, 3, 1])
    expect(distance(pose.position, pose.target)).toBeLessThan(20)
    expect(distance(pose.position, pose.target)).toBeGreaterThan(3)
  })
})

/** A place with a street across it and a river along its south, as a venue describes them. */
function sceneWith(street: boolean, river: boolean, place: SceneBounds = { minX: 0, maxX: 40, minY: 0, maxY: 24, minZ: 0, maxZ: 4 }): TwinScene {
  const width = place.maxX - place.minX
  const depth = place.maxY - place.minY
  const venue = venueFixture({
    bounds_m: [place.minX, place.maxX, place.minY, place.maxY, place.minZ, place.maxZ],
    scenery: [
      ...(street
        ? [{ scenery_id: "road-e-w", kind: "road" as const, name: "大街", position_m: [(place.minX + place.maxX) / 2, place.minY + depth / 2, 0] as const, size_m: [width, Math.min(12, depth / 4), 0] as const, rotation_deg: [0, 0, 0] as const, points_m: [], attributes: { lanes: "4" } }]
        : []),
      ...(river
        ? [{ scenery_id: "river", kind: "river" as const, name: "滨江", position_m: [(place.minX + place.maxX) / 2, place.minY + depth / 4, 0] as const, size_m: [width, Math.min(177, depth / 4), 0] as const, rotation_deg: [0, 0, 0] as const, points_m: [], attributes: {} }]
        : []),
    ],
  })
  return buildTwinScene({ venue, meta: playbackMetaFixture({ stationCount: 1, terminalCount: 1 }), frame: null, selectedNodeId: null })
}


describe("the street and the river views", () => {
  it("finds the middle of a street and of the water where the place has them, and nothing where it has neither", () => {
    const both = landmarksOf(sceneWith(true, true))
    expect(both.street?.centre).toEqual([20, 12, 0])
    // The street runs west to east, so the street view looks down it from the west.
    expect(both.street?.along).toEqual([1, 0])
    expect(both.river?.centre).toEqual([20, 6, 0])
    expect(both.river?.halfAcross).toBe(3)

    const neither = landmarksOf(sceneWith(false, false))
    expect(neither.street).toBeNull()
    expect(neither.river).toBeNull()
  })

  it("comes down into the street: lower than the overview, looking down the street from the south", () => {
    const scene = sceneWith(true, true)
    const landmarks = landmarksOf(scene)
    const street = poseForPreset("street", scene.bounds, null, landmarks)
    const overview = poseForPreset("overview", scene.bounds)

    expect(street.position[2]).toBeLessThan(overview.position[2])
    // From the west, over the street's west end, looking east down it.
    expect(street.position[0]).toBeLessThan(street.target[0])
    expect(street.target).toEqual([20, 12, 0])
  })

  it("stands over the water for the river view and looks across it at the place, its north away from the camera", () => {
    const scene = sceneWith(true, true, park)
    const pose = poseForPreset("riverside", park, null, landmarksOf(scene))
    // South of the middle of the water, and high enough to see along it.
    expect(pose.position[1]).toBeLessThan(-384)
    expect(pose.position[2]).toBeGreaterThan(20)
    // Looking north, or nearly: within 60 degrees either side of it.
    const bearing = azimuthOf(pose)
    expect(Math.min(bearing, 360 - bearing)).toBeLessThan(60)
  })

  it("stands low over the water for the river view, so that the water fills the foreground as the reference page shows it", () => {
    const scene = sceneWith(true, true, park)
    const landmarks = landmarksOf(scene)
    const pose = poseForPreset("riverside", park, null, landmarks)
    const river = landmarks.river
    if (river === null) {
      throw new Error("no water")
    }
    const height = pose.position[2] - park.minZ
    const ahead = Math.hypot(pose.target[0] - pose.position[0], pose.target[1] - pose.position[1])
    // Low over the water: the camera stands no higher than a fifth of the way to what it looks at,
    // and looks a little down, so that the far bank is seen well above the foot of the view.
    expect(height).toBeLessThan(ahead / 5)
    expect(pose.target[2]).toBeLessThan(pose.position[2])
    const farBank = river.centre[1] + river.halfAcross
    const share = (farBank - pose.position[1]) / (pose.target[1] - pose.position[1])
    const drop = height - (pose.target[2] - park.minZ)
    const angleDown = (Math.atan((height - share * drop) / (share * ahead)) * 180) / Math.PI
    // Within fifteen degrees of the horizon: the water covers the lower fifth of the view.
    expect(angleDown).toBeLessThan(15)
    expect(angleDown).toBeGreaterThan(1)
    // The camera stands over the water itself, by its near bank.
    expect(pose.position[1]).toBeLessThan(river.centre[1])
    expect(pose.position[1]).toBeGreaterThan(farBank - 2 * river.halfAcross)
  })

  it("is still a view of the place where it has no street or no water", () => {
    const scene = sceneWith(false, false)
    const landmarks = landmarksOf(scene)
    for (const preset of ["street", "riverside"] as const) {
      const pose = poseForPreset(preset, scene.bounds, null, landmarks)
      expect(clampTarget(scene.bounds, pose.target)).toEqual(pose.target)
      expect(pose.position).not.toEqual(pose.target)
    }
  })
})

describe("where the camera may stand", () => {
  it("keeps the point it looks at inside the place, whatever it is asked to look at", () => {
    const kept = clampTarget(park, [5000, -9000, 400])
    expect(kept[0]).toBeLessThanOrEqual(park.maxX)
    expect(kept[1]).toBeGreaterThanOrEqual(park.minY)
    // A point inside the place is left where it is.
    expect(clampTarget(park, [10, 20, 30])).toEqual([10, 20, 30])

    const pose = poseForPreset("follow", park, [5000, -9000, 0])
    expect(pose.target[0]).toBeLessThanOrEqual(park.maxX)
    expect(pose.target[1]).toBeGreaterThanOrEqual(park.minY)
  })

  it("bounds the distance of each named view, in a room and in a corridor thirteen kilometres long", () => {
    const corridor: SceneBounds = { ...park, minX: -6600, maxX: 6600, minY: -800, maxY: 800 }
    for (const place of [bounds, park, corridor]) {
      const reach = Math.max(place.maxX - place.minX, place.maxY - place.minY)
      for (const preset of CAMERA_PRESETS.map((candidate) => candidate.id)) {
        const pose = poseForPreset(preset, place, [place.minX, place.minY, place.minZ], landmarksOf(sceneWith(true, true, place)))
        const [least, most] = distanceRangeOf(preset, reach)
        const stand = distance(pose.position, pose.target)
        expect(stand, `${preset} at ${reach} m`).toBeGreaterThanOrEqual(least - 1)
        expect(stand, `${preset} at ${reach} m`).toBeLessThanOrEqual(most + 1)
      }
    }
  })

  it("takes the street and the river views by their buttons, and by no key of the keyboard", () => {
    const ids = CAMERA_PRESETS.map((preset) => preset.id)
    expect(ids).toEqual(expect.arrayContaining(["street", "riverside", "overview", "top-down", "follow", "corner"]))
    // The four views there were keep their keys; the two new ones ask for none.
    expect(CAMERA_PRESETS.find((preset) => preset.id === "street")?.key).toBe("")
    expect(CAMERA_PRESETS.find((preset) => preset.id === "riverside")?.key).toBe("")
    expect(CAMERA_PRESET_OF_KEY["4"]).toBe("corner")
    expect(Object.values(CAMERA_PRESET_OF_KEY)).not.toContain("street")
  })
})

describe("a flight between two views", () => {
  const from: CameraPose = { position: [0, 0, 10], target: [0, 0, 0] }
  const to: CameraPose = { position: [40, 24, 30], target: [20, 12, 0] }

  it("starts where it is and ends where it is going", () => {
    expect(interpolatePose(from, to, 0)).toEqual(from)
    expect(interpolatePose(from, to, 1)).toEqual(to)
  })

  it("is between the two halfway along, and eases out of one view and into the other", () => {
    const halfway = interpolatePose(from, to, 0.5)
    expect(halfway.position[0]).toBeGreaterThan(0)
    expect(halfway.position[0]).toBeLessThan(40)
    // A flight does not jump: a tenth of the way in, it has left the start by less than a tenth of the distance.
    expect(interpolatePose(from, to, 0.1).position[0]!).toBeLessThan(4)
    expect(interpolatePose(from, to, 0.9).position[0]!).toBeGreaterThan(36)
  })
})

describe("the compass", () => {
  it("reads north for a view that looks north, and turns clockwise from there", () => {
    const over = [0, 0, 0] as const
    // The place's north is its larger y.
    expect(azimuthOf({ position: [0, -10, 5], target: over })).toBe(0)
    expect(azimuthOf({ position: [-10, 0, 5], target: over })).toBe(90)
    expect(azimuthOf({ position: [0, 10, 5], target: over })).toBe(180)
    expect(azimuthOf({ position: [10, 0, 5], target: over })).toBe(270)
  })
})

describe("a room narrower than the one the views were posed for", () => {
  it("draws a view of the whole place through a wider lens, so that the place spans the same share of the room's width", () => {
    // The room the views were posed for: a window of 1440 by 900, at the lens the scene's camera keeps.
    expect(narrowRoomFactor(16 / 10)).toBe(1)
    expect(lensForView("overview", 16 / 10)).toBe(50)
    // A wider room shows the place as it is.
    expect(narrowRoomFactor(2)).toBe(1)
    expect(lensForView("overview", 2)).toBe(50)
    // The room the Twin Workspace leaves its scene in a window of 1440 by 900: about 824 by 636
    // for the picture, once its own controls are left out. The place spans the same share of the
    // width there as in the window: the lens is wider by the room's ratio of widths.
    const aspect = 824 / 636
    const expected = (2 * Math.atan(Math.tan((25 * Math.PI) / 180) * (1.6 / aspect)) * 180) / Math.PI
    expect(narrowRoomFactor(aspect)).toBeCloseTo(1.6 / aspect, 9)
    expect(lensForView("overview", aspect)).toBeCloseTo(expected, 9)
    // A view of one street, of the water or of one node keeps the lens it was posed with.
    expect(lensForView("street", aspect)).toBe(50)
    expect(lensForView("riverside", aspect)).toBe(50)
    expect(lensForView("follow", aspect)).toBe(50)
    expect(lensForView("focus", aspect)).toBe(50)
    expect(lensForView("top-down", aspect)).toBeCloseTo(expected, 9)
    expect(lensForView("corner", aspect)).toBeCloseTo(expected, 9)
    expect(lensForView("overview", 0)).toBe(50)
  })
})
