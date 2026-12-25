import { describe, expect, it } from "vitest"
import type { SceneBounds } from "../shared/twinScene"
import { azimuthOf, focusPose, interpolatePose, poseForPreset } from "./cameraRig"
import type { CameraPose } from "./cameraRig"

const bounds: SceneBounds = { minX: 0, maxX: 40, minY: 0, maxY: 24, minZ: 0, maxZ: 4 }
const centre: readonly [number, number, number] = [20, 12, 2]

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
