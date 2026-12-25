import { Vector3 } from "three"
import { describe, expect, it } from "vitest"
import { HANDOVER, OCCLUSION, playbackFrameFixture, playbackMetaFixture, venueFixture } from "../api/twinFixtures"
import { buildTwinScene } from "../shared/twinScene"
import type { TwinScene } from "../shared/twinScene"
import { focusPose, poseForPreset } from "./cameraRig"
import type { CameraPose } from "./cameraRig"
import { TwinScene3D } from "./TwinScene3D"

const shape = { stationCount: 2, terminalCount: 6 }

function sceneOf(frameIndex: number | null = null, selectedNodeId: string | null = null): TwinScene {
  return buildTwinScene({
    venue: venueFixture(),
    meta: playbackMetaFixture(shape),
    frame: frameIndex === null ? null : playbackFrameFixture(frameIndex, shape),
    selectedNodeId,
  })
}

function rigOf(scene: TwinScene): TwinScene3D {
  const rig = new TwinScene3D(scene)
  rig.resize(800, 600)
  return rig
}

/** The pixel a point of the place is drawn at, from the rig's own camera. */
function pixelOf(rig: TwinScene3D, point: readonly [number, number, number]): readonly [number, number] {
  const projected = new Vector3(point[0], point[2], -point[1]).project(rig.camera)
  return [((projected.x + 1) / 2) * 800, ((1 - projected.y) / 2) * 600]
}

describe("the three-dimensional scene", () => {
  it("holds a body for each of the place's bodies, and a mark for each of its nodes", () => {
    const rig = rigOf(sceneOf())

    expect(rig.obstacleIds()).toEqual(["bldg-a", "bldg-b", "rru-pole"])
    expect(rig.nodeIds()).toHaveLength(8)
    expect(rig.nodeIds()).toContain("gnb-01")
    expect(rig.nodeIds()).toContain("ue-006")
  })

  it("picks the node a ray from the camera hits, and nothing where the sky is", () => {
    const scene = sceneOf()
    const rig = rigOf(scene)
    const terminal = scene.nodes.find((node) => node.id === "ue-001")
    if (terminal === undefined) {
      throw new Error("no terminal")
    }
    rig.setPose(focusPose(terminal.position, scene.bounds))

    const [x, y] = pixelOf(rig, terminal.position)
    expect(rig.pick(x, y, 800, 600)).toBe("ue-001")

    // A point above the place, where nothing is drawn.
    expect(rig.pick(5, 5, 800, 600)).toBeNull()
  })

  it("flies from the view it is in to a view it is asked for, and says while it is still flying", () => {
    const scene = sceneOf()
    const rig = rigOf(scene)
    const topDown = poseForPreset("top-down", scene.bounds)
    const start = rig.pose()

    rig.flyTo(topDown)
    let stillFlying = true
    for (let frame = 0; frame < 200 && stillFlying; frame += 1) {
      stillFlying = rig.advance(1 / 60)
    }

    expect(stillFlying).toBe(false)
    expect(rig.pose().position[0]).toBeCloseTo(topDown.position[0], 3)
    expect(rig.pose().target[2]).toBeCloseTo(topDown.target[2], 3)
    expect(start.position).not.toEqual(topDown.position)
  })

  it("keeps a followed node where the camera looks as the node moves", () => {
    const scene = sceneOf(0)
    const rig = rigOf(scene)
    rig.follow("ue-002", scene)
    const before = rig.pose().target

    rig.update(sceneOf(30))

    const moved = sceneOf(30).nodes.find((node) => node.id === "ue-002")
    expect(before).not.toEqual(rig.pose().target)
    expect(rig.pose().target[0]).toBeCloseTo(moved?.position[0] ?? NaN, 3)
  })

  it("highlights the buildings that block the selected node's way and draws the ray through them", () => {
    const rig = rigOf(sceneOf(OCCLUSION.fromWindow + 5))

    expect(rig.highlightedObstacleIds()).toEqual([])

    rig.update(sceneOf(OCCLUSION.fromWindow + 5, OCCLUSION.terminal))

    expect(rig.highlightedObstacleIds()).toEqual([OCCLUSION.obstacleId])
    expect(rig.rayCount()).toBe(1)
  })

  it("rings a terminal in the window it hands over in", () => {
    const rig = rigOf(sceneOf(HANDOVER.windowIndex))

    expect(rig.handoverPulseIds()).toEqual([HANDOVER.terminal])
    // The ring spreads for a moment and is gone.
    rig.advance(2)
    expect(rig.handoverPulseIds()).toEqual([])
  })
})

describe("the scene and a control of the camera", () => {
  it("comes nearer to what it looks at when asked to zoom, leaving the point it looks at where it is", () => {
    const scene = sceneOf()
    const rig = rigOf(scene)
    rig.setPose(poseForPreset("overview", scene.bounds))
    const reach = (pose: CameraPose): number =>
      Math.hypot(pose.position[0] - pose.target[0], pose.position[1] - pose.target[1], pose.position[2] - pose.target[2])
    const before = rig.pose()

    rig.zoomBy(2)

    expect(rig.pose().target).toEqual(before.target)
    expect(reach(rig.pose())).toBeCloseTo(reach(before) / 2, 3)
  })

  it("says which point of the ground a pixel shows", () => {
    const scene = sceneOf()
    const rig = rigOf(scene)
    rig.setPose(poseForPreset("top-down", scene.bounds))

    const point = rig.groundPointAt(400, 300, 800, 600)

    // Within a few millimetres: a ray unprojected through a far plane is not exact to more.
    expect(point?.[0]).toBeCloseTo(20, 2)
    expect(point?.[1]).toBeCloseTo(12, 2)

    // A camera looking along the ground sees no point of it at the centre of its view.
    rig.setPose({ position: [20, -30, 2], target: [20, 10, 2] })
    expect(rig.groundPointAt(400, 300, 800, 600)).toBeNull()
  })

  it("tells when it moved the camera itself, once for each time, so that a control can keep up", () => {
    const scene = sceneOf()
    const rig = rigOf(scene)
    // The view the scene starts in is a move of its own; a control keeps to it on the first frame.
    expect(rig.takeCameraMoved()).toBe(true)

    rig.flyTo(poseForPreset("corner", scene.bounds))
    expect(rig.takeCameraMoved()).toBe(false)
    rig.advance(1 / 60)
    expect(rig.takeCameraMoved()).toBe(true)
    expect(rig.takeCameraMoved()).toBe(false)
    // The point looked at, in the scene's own axes.
    expect(rig.targetWorld().x).toBeCloseTo(20, 3)
    expect(rig.targetWorld().z).toBeCloseTo(-12, 3)
  })

  it("takes up a view a control of the camera put it in, without moving the camera", () => {
    const rig = rigOf(sceneOf())

    rig.adoptCamera(new Vector3(1, 2, 3), new Vector3(4, 5, 6))

    expect(rig.pose()).toEqual({ position: [1, -3, 2], target: [4, -6, 5] })
    expect(rig.takeCameraMoved()).toBe(false)
  })
})

describe("which marks a building hides", () => {
  it("are the ones behind it, as the camera looks", () => {
    const scene = sceneOf()
    const rig = rigOf(scene)
    // The first building spans x 8–16, y 5–11, and stands 3 m high. A camera looking north from
    // south of it sees a mark in front of it and loses one behind it.
    rig.setPose({ position: [12, -6, 1.5], target: [12, 24, 1.5] })

    const hidden = rig.hiddenMarkerIds([
      { id: "behind", position: [12, 18, 1.5] },
      { id: "in front", position: [12, 2, 1.5] },
      { id: "above", position: [12, 8, 5] },
    ])

    expect(hidden).toEqual(["behind"])
  })
})

describe("letting a scene go", () => {
  it("leaves nothing behind in the three-dimensional scene", () => {
    const rig = rigOf(sceneOf())

    rig.dispose()

    expect(rig.scene.children).toHaveLength(0)
  })
})

describe("a camera that fits its viewport", () => {
  it("follows its viewport's shape: a point off the centre lies further from it on a narrow viewport", () => {
    const rig = rigOf(sceneOf())
    rig.setPose(poseForPreset("overview", sceneOf().bounds))

    // How far right of the centre the place's far corner lies, as a share of half the viewport.
    const shareOfHalf = (): number => pixelOf(rig, [39, 23, 4])[0] / 400 - 1
    const wide = shareOfHalf()
    rig.resize(300, 900)

    expect(shareOfHalf()).toBeGreaterThan(wide)
  })
})
