import { describe, expect, it } from "vitest"
import { playbackMetaFixture, venueFixture } from "../api/twinFixtures"
import { CAMERA_PRESET_OF_KEY, CAMERA_PRESETS } from "../shared/cameraPresets"
import { buildTwinScene } from "../shared/twinScene"
import type { SceneBounds, TwinScene } from "../shared/twinScene"
import { azimuthOf, chaseStanceFor, clampTarget, distanceRangeOf, focusPose, followPose, interpolatePose, landmarksOf, poseForPreset, trailingPose, trailingStanceOf } from "./cameraRig"
import type { CameraPose, TrailingStance } from "./cameraRig"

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

/** The grounds a chase camera is asked about: a park on the flat, the same park with a basement under it, and a point of a place. */
const grounds: readonly SceneBounds[] = [
  { minX: -896, maxX: 896, minY: -768, maxY: 768, minZ: 0, maxZ: 128 },
  { minX: -896, maxX: 896, minY: -768, maxY: 768, minZ: -3, maxZ: 128 },
  { minX: 0, maxX: 1, minY: 0, maxY: 1, minZ: 0, maxZ: 1 },
]

/** The way a node goes, and the side of it its chase camera stands on: behind it, opposite the way it goes. */
const WAYS: readonly (readonly [number, readonly [number, number]])[] = [
  [0, [0, -1]],
  [90, [-1, 0]],
  [180, [0, 1]],
  [270, [1, 0]],
]

describe("a camera that follows a node by the way it is going", () => {
  // A walker is reported where its phone is: a metre and a half over the ground it walks on.
  const walker: readonly [number, number, number] = [100, 100, 1.5]

  it("stands about six metres behind the node, opposite the way it goes, and looks the way the node goes", () => {
    for (const [headingDeg, behind] of WAYS) {
      const pose = followPose(walker, grounds[0]!, headingDeg)
      const across = pose.position[0] - walker[0]
      const onward = pose.position[1] - walker[1]

      // On the line the node moves along, and on the far side of it.
      expect(across * behind[1] - onward * behind[0], `${headingDeg}°: off the line`).toBeCloseTo(0, 6)
      expect(across * behind[0] + onward * behind[1], `${headingDeg}°: in front`).toBeGreaterThan(0)
      expect(Math.hypot(across, onward), `${headingDeg}°: how far behind`).toBeGreaterThan(5.8)
      expect(Math.hypot(across, onward), `${headingDeg}°: how far behind`).toBeLessThan(6)
      // Six metres from the walker's torso, as the reference page's walk camera stands.
      const torso: readonly [number, number, number] = [walker[0], walker[1], pose.target[2]]
      expect(distance(pose.position, torso), `${headingDeg}°: from the torso`).toBeCloseTo(6, 6)
      expect(azimuthOf(pose), `${headingDeg}°: where it looks`).toBeCloseTo(headingDeg, 6)
    }
  })

  it("looks a little way ahead of the node, at the height of its torso, from a little over two metres up", () => {
    for (const [headingDeg] of WAYS) {
      const pose = followPose(walker, grounds[0]!, headingDeg)
      const ahead = [pose.target[0] - walker[0], pose.target[1] - walker[1]] as const

      expect(Math.hypot(...ahead), `${headingDeg}°: how far ahead`).toBeGreaterThan(1)
      expect(Math.hypot(...ahead), `${headingDeg}°: how far ahead`).toBeLessThan(2.5)
      // A metre over the ground: a walker's torso, under where the phone is held.
      expect(pose.target[2], `${headingDeg}°: torso`).toBeCloseTo(1, 6)
      // Low: the camera's eye is a little over two metres above the ground, as a person's view over a crowd.
      const eye = pose.position[2] - grounds[0]!.minZ
      expect(eye, `${headingDeg}°: eye`).toBeGreaterThan(1.8)
      expect(eye, `${headingDeg}°: eye`).toBeLessThan(2.4)
    }
  })

  it("keeps the camera above the place's floor, however the node is reported", () => {
    for (const ground of grounds) {
      for (const reported of [ground.minZ, ground.minZ - 5, -40]) {
        for (const [headingDeg] of WAYS) {
          const pose = followPose([100, 100, reported], ground, headingDeg)

          expect(pose.position[2], `${reported} over ${ground.minZ}`).toBeGreaterThan(ground.minZ)
          expect(pose.target[2], `${reported} over ${ground.minZ}`).toBeGreaterThanOrEqual(ground.minZ)
          expect(pose.position[2], `${reported} over ${ground.minZ}`).toBeGreaterThan(pose.target[2])
        }
      }
    }
  })

  it("rises with a node that is high up, so that it stays in view", () => {
    const drone: readonly [number, number, number] = [100, 100, 120]
    const pose = followPose(drone, grounds[0]!, 0)

    expect(pose.position[2]).toBeGreaterThan(115)
    expect(distance(pose.position, pose.target)).toBeLessThan(8)
    // A low body is looked at from lower down.
    const dog = followPose([100, 100, 0.5], grounds[0]!, 0)
    expect(dog.position[2]).toBeLessThan(followPose(walker, grounds[0]!, 0).position[2])
    expect(dog.position[2]).toBeGreaterThan(grounds[0]!.minZ)
  })

  it("keeps looking at the place and never past it, for a node at the place's edge", () => {
    const pose = followPose([896, 768, 1.5], grounds[0]!, 45)

    expect(clampTarget(grounds[0]!, pose.target)).toEqual(pose.target)
  })

  it("stands where it always did where no way is given, or one that is not a number", () => {
    const before = poseForPreset("follow", grounds[0]!, walker)

    expect(followPose(walker, grounds[0]!)).toEqual(before)
    expect(followPose(walker, grounds[0]!, undefined)).toEqual(before)
    expect(followPose(walker, grounds[0]!, Number.NaN)).toEqual(before)
    expect(followPose(walker, grounds[0]!, Number.POSITIVE_INFINITY)).toEqual(before)
  })
})

describe("how a camera stands about the node it looks at", () => {
  it("is read from a pose and posed again as the same pose", () => {
    for (const ground of grounds) {
      for (const node of [[100, 100, 1.5], [0.5, 0.5, 0], [-896, -768, 0]] as const) {
        for (const headingDeg of [0, 45, 270]) {
          const pose = followPose(node, ground, headingDeg)
          const again = trailingPose(node, ground, trailingStanceOf(pose, clampTarget(ground, node)))

          // To a millionth of a millimetre: a bearing read from a pose is a sine and an arc of one another.
          expect(again.position[0], `${node} at ${headingDeg}°`).toBeCloseTo(pose.position[0], 9)
          expect(again.position[1], `${node} at ${headingDeg}°`).toBeCloseTo(pose.position[1], 9)
          expect(again.position[2], `${node} at ${headingDeg}°`).toBeCloseTo(pose.position[2], 9)
          expect(again.target[0], `${node} at ${headingDeg}°`).toBeCloseTo(pose.target[0], 9)
          expect(again.target[1], `${node} at ${headingDeg}°`).toBeCloseTo(pose.target[1], 9)
          expect(again.target[2], `${node} at ${headingDeg}°`).toBeCloseTo(pose.target[2], 9)
        }
      }
    }
  })

  it("is the stance the chase takes, for a pose the chase makes", () => {
    const node = clampTarget(grounds[0]!, [100, 100, 1.5])
    const stance = trailingStanceOf(followPose([100, 100, 1.5], grounds[0]!, 90), node)
    const goal: TrailingStance = chaseStanceFor(node, grounds[0]!, 90)

    expect(stance.bearingDeg).toBeCloseTo(goal.bearingDeg, 9)
    expect(stance.behindM).toBeCloseTo(goal.behindM, 9)
    expect(stance.overM).toBeCloseTo(goal.overM, 9)
    expect(stance.aheadM).toBeCloseTo(goal.aheadM, 9)
    expect(stance.liftM).toBeCloseTo(goal.liftM, 9)
  })

  it("poses a stance from behind a node that looks north when it has not moved", () => {
    // The stance of a camera that stands south of a node and looks north at it.
    const stance = trailingStanceOf({ position: [10, 90, 3.5], target: [10, 100, 1.5] }, [10, 100, 1.5])

    expect(stance.bearingDeg).toBe(0)
    expect(stance.behindM).toBeCloseTo(10, 6)
    expect(stance.overM).toBeCloseTo(2, 6)
    expect(stance.aheadM).toBeCloseTo(0, 6)
    expect(stance.liftM).toBeCloseTo(0, 6)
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
