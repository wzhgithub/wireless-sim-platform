import { InstancedMesh, Line, Mesh, Vector3 } from "three"
import type { LineSegments2 } from "three/examples/jsm/lines/LineSegments2.js"
import { describe, expect, it, vi } from "vitest"
import { HANDOVER, OCCLUSION, playbackFrameFixture, playbackMetaFixture, stationId, venueFixture } from "../api/twinFixtures"
import { buildTwinScene } from "../shared/twinScene"
import type { TwinScene } from "../shared/twinScene"
import { azimuthOf, focusPose, poseForPreset } from "./cameraRig"
import type { CameraPose } from "./cameraRig"
import { TwinScene3D } from "./TwinScene3D"
import { MarkLayer } from "./marks"
import type { TagRect } from "./marks"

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

/** The scene of the laboratory with the terminals named standing at other points of its ground. */
function sceneWithTerminalsAt(places: Readonly<Record<string, readonly [number, number, number]>>): TwinScene {
  const frame = playbackFrameFixture(0, shape)
  return buildTwinScene({
    venue: venueFixture(),
    meta: playbackMetaFixture(shape),
    frame: { ...frame, terminals: frame.terminals.map((sample) => (sample.node_id in places ? { ...sample, position_m: places[sample.node_id] ?? sample.position_m } : sample)) },
    selectedNodeId: null,
  })
}

/** The tag of a station as it is drawn at the rig's camera: its rectangle on a viewport 800 by 600. */
function tagOf(rig: TwinScene3D, stationId: string): TagRect {
  rig.syncOverlay(800, 600)
  const tag = rig.tagRectOf(stationId, 800, 600)
  if (tag === null) {
    throw new Error(`no tag over ${stationId}`)
  }
  return tag
}

/** The pixel a share of the way across a tag and a share of the way down it. */
function inTag(tag: TagRect, across: number, down: number): readonly [number, number] {
  return [tag.left + tag.width * across, tag.top + tag.height * down]
}

describe("a core gateway, a station no terminal is linked to", () => {
  const CORE = stationId(2)
  const sceneWithACore = (): TwinScene => {
    const meta = playbackMetaFixture(shape)
    const terminals = meta.nodes.filter((node) => node.role === "terminal").map((node) => node.node_id)
    return buildTwinScene({
      venue: venueFixture(),
      meta,
      frame: null,
      selectedNodeId: null,
      links: [...terminals.map((id) => ({ from: id, to: stationId(1) })), { from: stationId(1), to: CORE }],
    })
  }

  it("is drawn apart from the stations: no mast, and a tag that names it as the core and not by a station's name", () => {
    const rig = rigOf(sceneWithACore())

    expect(rig.stationParts(CORE)).toEqual([])
    expect(rig.stationTagText(CORE)).toBe("核心网关")
    // The station the terminals are linked to is drawn as every station is.
    expect(rig.stationParts(stationId(1))).toContain("mast")
    expect(rig.stationTagText(stationId(1))).toBe(stationId(1))
  })

  it("is picked by its tag, as a station is", () => {
    const scene = sceneWithACore()
    const rig = rigOf(scene)
    rig.setPose(poseForPreset("overview", scene.bounds))
    const tag = tagOf(rig, CORE)

    const [x, y] = inTag(tag, 0.5, 0.5)
    expect(rig.pick(x, y, 800, 600)).toBe(CORE)
  })
})

describe("the tag that names a station", () => {
  const named = "gnb-01"
  const stationIn = (scene: TwinScene) => {
    const station = scene.nodes.find((node) => node.id === named)
    if (station === undefined) {
      throw new Error("no station")
    }
    return station
  }

  it("stands over the station's mast, above its top: a pill as wide as its words and as high as a tag is read", () => {
    const scene = sceneOf()
    const rig = rigOf(scene)
    rig.setPose(poseForPreset("overview", scene.bounds))

    const tag = tagOf(rig, named)

    // Over the mast — which stands under it — and above its top, so that the mast is not hidden
    // by its own name.
    const [mastX, mastY] = pixelOf(rig, stationIn(scene).position)
    expect(tag.left).toBeLessThan(mastX)
    expect(tag.left + tag.width).toBeGreaterThan(mastX)
    expect(tag.top + tag.height).toBeLessThan(mastY)
    expect(mastY - tag.top).toBeLessThan(60)
    expect(tag.height).toBeGreaterThan(16)
    expect(tag.height).toBeLessThan(40)
    expect(tag.width).toBeGreaterThan(tag.height)
  })

  it("picks the station at its middle and at the ends of its words, from the whole place and from near", () => {
    const scene = sceneOf()
    const rig = rigOf(scene)

    rig.setPose(poseForPreset("overview", scene.bounds))
    const over = tagOf(rig, named)
    const acrossAndDown = [
      [0.5, 0.5],
      [0.04, 0.5],
      [0.96, 0.5],
      [0.5, 0.1],
      [0.5, 0.9],
    ] as const
    for (const [across, down] of acrossAndDown) {
      const [x, y] = inTag(over, across, down)
      expect(rig.pick(x, y, 800, 600)).toBe(named)
    }

    // A click that misses the tag by a little still picks the station; further off, it does not.
    const [offX, offY] = inTag(over, 0, 0.5)
    expect(rig.pick(offX - 2, offY, 800, 600)).toBe(named)
    expect(rig.pick(offX - 12, offY, 800, 600)).not.toBe(named)

    rig.setPose(focusPose(stationIn(scene).position, scene.bounds))
    const near = tagOf(rig, named)
    for (const [across, down] of [
      [0.5, 0.5],
      [0.04, 0.5],
      [0.96, 0.5],
    ] as const) {
      const [x, y] = inTag(near, across, down)
      expect(rig.pick(x, y, 800, 600)).toBe(named)
    }
  })

  it("is picked before a terminal whose mark is drawn under it, and leaves a terminal beside it to be picked", () => {
    const scene = sceneOf()
    const rig = rigOf(scene)
    rig.setPose(poseForPreset("overview", scene.bounds))
    const tag = tagOf(rig, named)
    // The ground a pixel shows, as a point a vehicle stands at.
    const groundUnder = (x: number, y: number): readonly [number, number, number] => {
      const point = rig.groundPointAt(x, y, 800, 600)
      if (point === null) {
        throw new Error("the pixel shows the sky")
      }
      return [point[0], point[1], 0.6]
    }
    const [middleX, middleY] = inTag(tag, 0.5, 0.5)
    const [endX] = inTag(tag, 0.96, 0.5)
    const besideX = tag.left + tag.width + 10

    // A vehicle stands under the tag's middle, and another beside the tag.
    rig.update(sceneWithTerminalsAt({ "ue-001": groundUnder(middleX, middleY), "ue-002": groundUnder(besideX, middleY) }))

    expect(tagOf(rig, named)).toEqual(tag)
    expect(rig.pick(middleX, middleY, 800, 600)).toBe(named)
    expect(rig.pick(endX, middleY, 800, 600)).toBe(named)
    expect(rig.pick(besideX, middleY, 800, 600)).toBe("ue-002")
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

  it("takes up a view a control of the camera put it in without moving the camera, and keeps the point it looks at inside the place", () => {
    const rig = rigOf(sceneOf())

    // The control's target lies 5 m up, above the laboratory's 4 m: it is kept to the place's top.
    rig.adoptCamera(new Vector3(1, 2, 3), new Vector3(4, 5, -6))

    expect(rig.pose()).toEqual({ position: [1, -3, 2], target: [4, 6, 4] })
    expect(rig.takeCameraMoved()).toBe(false)
  })
})

describe("the place the scene draws, as it comes to be known", () => {
  /** The scene of a run whose nodes are known first and whose venue is read afterwards. */
  const cast = playbackMetaFixture(shape)
  const nodesOnly = (): TwinScene => buildTwinScene({ venue: null, meta: cast, frame: null, selectedNodeId: null })
  const sceneOfVenue = (venue: ReturnType<typeof venueFixture>): TwinScene =>
    buildTwinScene({ venue, meta: cast, frame: null, selectedNodeId: null })
  /** Every mesh of the scene, in whichever group it stands. */
  const meshesOf = (rig: TwinScene3D): Mesh[] => {
    const meshes: Mesh[] = []
    rig.scene.traverse((object) => {
      if (object instanceof Mesh) {
        meshes.push(object)
      }
    })
    return meshes
  }

  it("is rebuilt when the venue of the run arrives after its nodes, though not one node changed", () => {
    const rig = new TwinScene3D(nodesOnly())
    rig.resize(800, 600)
    // Before the venue is read there is nothing standing in the place but the nodes.
    expect(rig.obstacleIds()).toEqual([])
    expect(rig.nodeIds()).toHaveLength(8)

    expect(rig.groundLayers()).toEqual(["ground"])

    rig.update(sceneOfVenue(venueFixture()))

    expect(rig.obstacleIds()).toEqual(["bldg-a", "bldg-b", "rru-pole"])
    // The nodes are still drawn, each once.
    expect(rig.nodeIds()).toHaveLength(8)
    // The ground was drawn again for the place, not added to: one ground carries what the venue
    // lays on it — its road and its lawn; the shadows of what stands there are the sun's.
    expect(meshesOf(rig).filter((mesh) => mesh.name === "ground")).toHaveLength(1)
    expect(rig.groundLayers()).toEqual(["ground", "road", "green"])
  })

  it("keeps its access lines in the scene when the place is drawn again, as it is when the venue arrives after the cast", () => {
    // The playback page's order: the viewport is given the cast first, and the venue it was made in
    // afterwards. The lines are drawn over the place, and are drawn again with it.
    const withFrame = (venue: ReturnType<typeof venueFixture> | null): TwinScene =>
      buildTwinScene({ venue, meta: cast, frame: playbackFrameFixture(10, shape), selectedNodeId: null })
    /** Where the two line drawings stand, and how many lines the plain one holds. */
    const drawn = (rig: TwinScene3D): { readonly plain: string | undefined; readonly bright: string | undefined; readonly segments: number } => {
      const plain = rig.scene.getObjectByName("access-lines")
      const bright = rig.scene.getObjectByName("access-lines-selected")
      return { plain: plain?.parent?.name, bright: bright?.parent?.name, segments: (plain as LineSegments2 | undefined)?.geometry.attributes["instanceStart"]?.count ?? 0 }
    }
    const rig = new TwinScene3D(withFrame(null))
    const lines = rig.accessLines()
    expect(lines.length).toBeGreaterThan(0)
    expect(lines.some((line) => line.emphasised)).toBe(false)
    expect(drawn(rig)).toEqual({ plain: "overlay", bright: "overlay", segments: lines.length })

    rig.update(withFrame(venueFixture({ obstacles: venueFixture().obstacles.slice(0, 1) })))

    expect(rig.accessLines()).toEqual(lines)
    expect(drawn(rig)).toEqual({ plain: "overlay", bright: "overlay", segments: lines.length })

    // A building is added to the place: it is drawn again, and the lines with it.
    rig.update(withFrame(venueFixture()))

    expect(rig.accessLines()).toEqual(lines)
    expect(drawn(rig)).toEqual({ plain: "overlay", bright: "overlay", segments: lines.length })
  })

  it("takes its view again for the place there is, when the venue of the run arrives after the camera was posed for its nodes", () => {
    // A page often knows the run's nodes before the venue they were made in: the camera is first
    // posed for the few metres the nodes cover, as if the place were no bigger than a room, and
    // a flight to the whole of that small place may even be on its way.
    const rig = new TwinScene3D(nodesOnly())
    rig.flyToPreset("overview", nodesOnly())

    const venue = venueFixture({ bounds_m: [-896, 896, -768, 768, 0, 128] })
    rig.update(buildTwinScene({ venue, meta: playbackMetaFixture(shape), frame: null, selectedNodeId: null }))

    // The flight to the small place is not carried on: the camera stands at the view it asked
    // for, taken for the place there is, and nothing is still moving.
    expect(rig.pose()).toEqual(poseForPreset("overview", { minX: -896, maxX: 896, minY: -768, maxY: 768, minZ: 0, maxZ: 128 }))
    expect(rig.advance(1 / 60)).toBe(false)
  })

  it("leaves the camera where a person put it when the place changes under it", () => {
    const rig = new TwinScene3D(nodesOnly())
    rig.adoptCamera(new Vector3(3, 4, 5), new Vector3(1, 1, 1))

    rig.update(sceneOfVenue(venueFixture()))

    expect(rig.pose().position).toEqual([3, -5, 4])
  })

  it("is drawn again when the venue changes for another, and follows its changes", () => {
    const rig = new TwinScene3D(sceneOfVenue(venueFixture()))
    const withRoad = meshesOf(rig).length

    rig.update(sceneOfVenue(venueFixture({ obstacles: venueFixture().obstacles.slice(0, 1) })))

    expect(rig.obstacleIds()).toEqual(["bldg-a"])
    expect(rig.nodeIds()).toHaveLength(8)

    // The scenery of the place is drawn again with it: without the road, there is less drawn.
    rig.update(sceneOfVenue(venueFixture({ obstacles: venueFixture().obstacles.slice(0, 1), scenery: [] })))
    expect(rig.obstacleIds()).toEqual(["bldg-a"])
    expect(meshesOf(rig).length).toBeLessThan(withRoad)
  })

  it("is not drawn again from one window to the next, when neither the place nor the cast changed", () => {
    const rig = rigOf(sceneOf())
    const ground = meshesOf(rig).find((mesh) => mesh.name === "ground")

    rig.update(sceneOf(10))

    expect(meshesOf(rig).find((mesh) => mesh.name === "ground")).toBe(ground)
  })
})

describe("the ray through what blocks a node's way, as the node moves", () => {
  /** A window in which the selected terminal is behind the building named. */
  const behind = (windowIndex: number, building: string, position?: readonly [number, number, number]): TwinScene => {
    const frame = playbackFrameFixture(windowIndex, shape)
    return buildTwinScene({
      venue: venueFixture(),
      meta: playbackMetaFixture(shape),
      frame: {
        ...frame,
        terminals: frame.terminals.map((sample) =>
          sample.node_id === OCCLUSION.terminal
            ? { ...sample, occluded: true, occluding_obstacle_ids: [building], ...(position === undefined ? {} : { position_m: position }) }
            : sample,
        ),
      },
      selectedNodeId: OCCLUSION.terminal,
    })
  }
  const rayOf = (rig: TwinScene3D) => rig.propagationRays()[0]
  /** A ray's end is kept to the precision a graphics card draws with: a metre to a few decimal places. */
  const expectEnd = (point: readonly number[] | undefined, at: readonly [number, number, number]): void => {
    expect(point).toHaveLength(3)
    for (const [axis, value] of at.entries()) {
      expect(point?.[axis]).toBeCloseTo(value, 4)
    }
  }

  it("follows the terminal from one window to the next, though the terminal and its station are the same two nodes", () => {
    const rig = new TwinScene3D(behind(205, OCCLUSION.obstacleId, [10, 5, 0.6]))
    const before = rayOf(rig)
    expect(before).toMatchObject({ fromId: OCCLUSION.terminal, toId: stationId(1) })
    expectEnd(before?.from, [10, 5, 0.6])

    rig.update(behind(206, OCCLUSION.obstacleId, [14, 9, 0.6]))

    expect(rayOf(rig)).toMatchObject({ fromId: OCCLUSION.terminal, toId: stationId(1) })
    expectEnd(rayOf(rig)?.from, [14, 9, 0.6])
    expect(rig.rayCount()).toBe(1)
  })

  it("moves with the station's own drawing when the station moves", () => {
    const rig = new TwinScene3D(behind(205, OCCLUSION.obstacleId))
    const before = rayOf(rig)
    // The station stands elsewhere in this window: its mast is drawn there, and the ray reaches it there.
    const movedScene = behind(206, OCCLUSION.obstacleId)
    const movedStation: TwinScene = {
      ...movedScene,
      nodes: movedScene.nodes.map((node) => (node.id === stationId(1) ? { ...node, position: [30, 20, 2.5] as const } : node)),
    }
    rig.update(movedStation)

    const after = rayOf(rig)
    expectEnd(after?.to, [30, 20, 2.5])
    expect(before?.to).not.toEqual(after?.to)
  })

  it("highlights the building the terminal is behind now, not the one it was behind in the window before", () => {
    const rig = new TwinScene3D(behind(205, "bldg-a"))
    expect(rig.highlightedObstacleIds()).toEqual(["bldg-a"])

    rig.update(behind(206, "bldg-b"))

    expect(rig.highlightedObstacleIds()).toEqual(["bldg-b"])
    // The bodies are drawn in the colour of what blocks the way only while they do.
    const materialsOf = (id: string): string[] =>
      rig.scene.children
        .flatMap((child) => [...(child.children ?? [])])
        .filter((child): child is Mesh => child instanceof Mesh && child.userData["twinId"] === id)
        .map((mesh) => `#${(mesh.material as unknown as { color: { getHex: () => number } }).color.getHex().toString(16)}`)
    expect(new Set(materialsOf("bldg-a"))).not.toEqual(new Set(materialsOf("bldg-b")))
  })

  it("stops drawing the ray when the terminal's way is clear in the window after", () => {
    const rig = new TwinScene3D(behind(205, "bldg-a"))
    rig.update(buildTwinScene({ venue: venueFixture(), meta: playbackMetaFixture(shape), frame: playbackFrameFixture(10, shape), selectedNodeId: OCCLUSION.terminal }))

    expect(rig.rayCount()).toBe(0)
    expect(rig.highlightedObstacleIds()).toEqual([])
    // The one line the scenery draws (a road) stays; the ray, which is dashed, is gone.
    const dashed = rig.scene.children.flatMap((group) => group.children).filter((child) => child instanceof Line && "dashSize" in (child.material as object))
    expect(dashed).toHaveLength(0)
  })
})

describe("letting a scene go", () => {
  /** Every instanced drawing in the scene, whichever group it stands in. */
  const instancedOf = (rig: TwinScene3D): InstancedMesh[] => {
    const found: InstancedMesh[] = []
    rig.scene.traverse((object) => {
      if (object instanceof InstancedMesh) {
        found.push(object)
      }
    })
    return found
  }

  it("releases the instanced drawings — the trees — as well as everything else", () => {
    const rig = rigOf(sceneOf())
    const instanced = instancedOf(rig)
    expect(instanced.length).toBeGreaterThan(0)
    const released = vi.spyOn(InstancedMesh.prototype, "dispose")

    rig.dispose()

    expect(released).toHaveBeenCalledTimes(instanced.length)
  })

  it("releases what it drew before when the place is drawn again, and draws the same place once", () => {
    const rig = rigOf(sceneOf())
    const instanced = instancedOf(rig)
    const released = vi.spyOn(InstancedMesh.prototype, "dispose")
    const layersReleased = vi.spyOn(MarkLayer.prototype, "dispose")

    rig.update(buildTwinScene({ venue: venueFixture(), meta: playbackMetaFixture({ stationCount: 3, terminalCount: 6 }), frame: null, selectedNodeId: null }))

    expect(released).toHaveBeenCalledTimes(instanced.length)
    expect(layersReleased).toHaveBeenCalledTimes(1)
    // The trees are drawn again, once.
    expect(instancedOf(rig)).toHaveLength(instanced.length)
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

/** The scene with one terminal standing at a place of the ground, reported where a walker's phone is: a metre and a half up. */
const walkerAt = (base: TwinScene, x: number, y: number): TwinScene => ({ ...base, nodes: base.nodes.map((node) => (node.id === "ue-002" ? { ...node, position: [x, y, 1.5] } : node)) })

const FRAME = 1 / 60

/** Carries the scene on for a while, a frame at a time, as the canvas that draws it does. */
const play = (rig: TwinScene3D, seconds: number): void => {
  for (let frame = 0; frame < Math.round(seconds / FRAME); frame += 1) {
    rig.advance(FRAME)
  }
}

/** Takes the follow view of the walker, and lets the flight to it land. */
const following = (scene: TwinScene): TwinScene3D => {
  const rig = rigOf(scene)
  rig.flyToPreset("follow", scene, "ue-002")
  play(rig, 2)
  return rig
}

describe("the follow view of a node that is on the move", () => {
  it("is the view it always took until the node has a way it is going", () => {
    const scene = sceneOf()
    const rig = rigOf(scene)
    rig.flyToPreset("follow", scene, "ue-002")
    play(rig, 2)
    // Behind the walker and above it, with the place's north away from the camera.
    expect(azimuthOf(rig.pose())).toBeCloseTo(0, 6)

    rig.update(walkerAt(scene, 10, 10))
    play(rig, 1)

    expect(azimuthOf(rig.pose())).toBeCloseTo(0, 6)
    expect(rig.hasActiveMotion()).toBe(false)
  })

  it("swings in behind the node, on the way it is going, a little at a time, and then is still", () => {
    const scene = sceneOf()
    const rig = following(scene)

    rig.update(walkerAt(scene, 10, 10))
    rig.update(walkerAt(scene, 14, 10))

    // The swing does not begin by a jump: its first frame leaves the camera exactly where it was.
    expect(azimuthOf(rig.pose())).toBeCloseTo(0, 6)
    expect(rig.hasActiveMotion()).toBe(true)
    expect(rig.isAnimating()).toBe(true)
    rig.advance(FRAME)
    expect(azimuthOf(rig.pose())).toBeCloseTo(0, 6)

    // A tenth of a second in, it has begun to turn, and has not turned by a jump.
    play(rig, 0.1)
    const early = azimuthOf(rig.pose())
    expect(early).toBeGreaterThan(0)
    expect(early).toBeLessThan(15)

    play(rig, 4)
    const settled = rig.pose()
    // Looking east, from west of the walker: behind it, on its own line.
    expect(azimuthOf(settled)).toBeCloseTo(90, 1)
    expect(settled.position[0]).toBeLessThan(14)
    expect(settled.position[1]).toBeCloseTo(10, 2)
    // Low, a little over two metres over the ground.
    expect(settled.position[2] - scene.bounds.minZ).toBeGreaterThan(1.8)
    expect(settled.position[2] - scene.bounds.minZ).toBeLessThan(2.4)
    expect(rig.hasActiveMotion()).toBe(false)
    expect(rig.isAnimating()).toBe(false)

    // Nothing is moving now: the camera is left where it is, and neither creeps nor turns.
    play(rig, 3)
    expect(rig.pose()).toEqual(settled)
    expect(rig.hasActiveMotion()).toBe(false)
  })

  it("takes its place behind the node whichever of the four ways it goes", () => {
    // The way the walker goes — its heading, clockwise from north — and how far it steps that way.
    const ways: readonly (readonly [number, number, number])[] = [
      [0, 0, 4],
      [90, 4, 0],
      [180, 0, -4],
      [270, -4, 0],
    ]
    for (const [headingDeg, stepX, stepY] of ways) {
      const scene = sceneOf()
      const rig = following(scene)
      rig.update(walkerAt(scene, 10, 10))
      rig.update(walkerAt(scene, 10 + stepX, 10 + stepY))
      play(rig, 4)

      const pose = rig.pose()
      // On the walker's line, and behind it: the camera is on the side the walker came from.
      const back = [pose.position[0] - (10 + stepX), pose.position[1] - (10 + stepY)] as const
      expect(back[0] * stepY - back[1] * stepX, `${headingDeg}°: off the line`).toBeCloseTo(0, 6)
      expect(back[0] * stepX + back[1] * stepY, `${headingDeg}°: behind`).toBeLessThan(0)
      expect(azimuthOf(pose), `${headingDeg}°: where it looks`).toBeCloseTo(headingDeg, 1)
      expect(rig.hasActiveMotion(), `${headingDeg}°: still`).toBe(false)
    }
  })

  it("goes with a node that goes straight on, keeping its distance, and swings again at a corner", () => {
    const scene = sceneOf()
    const rig = following(scene)
    rig.update(walkerAt(scene, 10, 10))
    rig.update(walkerAt(scene, 14, 10))
    play(rig, 4)
    const behind: CameraPose = rig.pose()

    rig.update(walkerAt(scene, 18, 10))
    play(rig, 3)

    expect(rig.pose().position[0]).toBeCloseTo(behind.position[0] + 4, 6)
    expect(rig.pose().target[0]).toBeCloseTo(behind.target[0] + 4, 6)
    expect(azimuthOf(rig.pose())).toBeCloseTo(90, 1)

    // It turns north at a corner: the camera comes round behind it again.
    rig.update(walkerAt(scene, 18, 14))
    expect(rig.hasActiveMotion()).toBe(true)
    play(rig, 4)

    expect(azimuthOf(rig.pose())).toBeCloseTo(0, 1)
    expect(rig.pose().position[1]).toBeLessThan(14)
    expect(rig.hasActiveMotion()).toBe(false)
  })

  it("is left alone by a node that stands still, or whose place changes by no more than a stray digit", () => {
    const scene = sceneOf()
    const rig = following(scene)
    rig.update(walkerAt(scene, 10, 10))
    rig.update(walkerAt(scene, 14, 10))
    play(rig, 4)
    const settled = rig.pose()

    rig.update(walkerAt(scene, 14, 10))
    expect(rig.hasActiveMotion()).toBe(false)

    // Three millimetres this way and that is not a turn: the walker keeps facing east, the camera
    // keeps its place behind it, and nothing asks for the scene to be drawn again.
    rig.update(walkerAt(scene, 14.002, 10.001))
    expect(rig.bodyHeadingDeg("ue-002")).toBeCloseTo(90, 6)
    expect(rig.hasActiveMotion()).toBe(false)
    play(rig, 2)
    expect(azimuthOf(rig.pose())).toBeCloseTo(azimuthOf(settled), 6)
    expect(rig.hasActiveMotion()).toBe(false)
  })

  it("keeps its distance and its angle when the canvas tells it again, window after window, which node it follows", () => {
    const scene = sceneOf()
    const rig = following(scene)
    // As the canvas draws each window: the scene is drawn, and then the node followed is told again.
    rig.update(walkerAt(scene, 10, 10))
    rig.follow("ue-002", walkerAt(scene, 10, 10))
    rig.update(walkerAt(scene, 14, 10))
    rig.follow("ue-002", walkerAt(scene, 14, 10))
    play(rig, 4)
    const settled = rig.pose()
    expect(azimuthOf(settled)).toBeCloseTo(90, 1)

    rig.update(walkerAt(scene, 18, 10))
    rig.follow("ue-002", walkerAt(scene, 18, 10))
    play(rig, 2)

    // The walker keeps its place in the view: the camera has gone east with it, and no other way.
    expect(rig.pose().position[0]).toBeCloseTo(settled.position[0] + 4, 6)
    expect(rig.pose().target[0]).toBeCloseTo(settled.target[0] + 4, 6)
    expect(rig.pose().position[1]).toBeCloseTo(settled.position[1], 6)
    expect(azimuthOf(rig.pose())).toBeCloseTo(90, 1)
    expect(rig.hasActiveMotion()).toBe(false)
  })

  it("lands behind a node that is already on its way when the follow view is taken", () => {
    const scene = sceneOf()
    const rig = rigOf(scene)
    // The walker has gone east once already, seen from the opening view.
    rig.update(walkerAt(scene, 10, 10))
    rig.update(walkerAt(scene, 14, 10))

    rig.flyToPreset("follow", walkerAt(scene, 14, 10), "ue-002")
    play(rig, 2)

    expect(azimuthOf(rig.pose())).toBeCloseTo(90, 1)
    expect(rig.pose().position[0]).toBeLessThan(14)
    expect(rig.hasActiveMotion()).toBe(false)
  })

  it("leaves the camera where a person put it, and does not swing it behind the node", () => {
    const scene = sceneOf()
    const rig = following(scene)
    rig.update(walkerAt(scene, 10, 10))
    rig.update(walkerAt(scene, 14, 10))
    play(rig, 4)

    // Dragged by hand to stand east of the walker, looking west at it.
    rig.adoptCamera(new Vector3(20, 2, -10), new Vector3(14, 1.5, -10))
    const own = rig.pose()
    expect(azimuthOf(own)).toBeCloseTo(270, 6)

    rig.update(walkerAt(scene, 18, 10))
    play(rig, 3)

    expect(rig.pose()).toEqual(own)
    expect(rig.hasActiveMotion()).toBe(false)
  })

  it("keeps up with a walker drawn sixty times a second, where every step is shorter than the least that tells a turn", () => {
    // The walker is at the start of its way from the first: no jump from elsewhere is counted as a move.
    const scene = walkerAt(sceneOf(), 10, 10)
    const rig = following(scene)
    expect(rig.bodyHeadingDeg("ue-002")).toBe(0)

    // East at 1.5 m a second, drawn sixty times a second: 2.5 cm at a time, each on its own less
    // than the 5 cm that tells a turn from a stray digit. The steps are counted from where the
    // walker last showed which way it was going, so they add up: it is seen to go east, and the
    // camera comes round behind it.
    for (let step = 1; step <= 150; step += 1) {
      rig.update(walkerAt(scene, 10 + step * 0.025, 10))
      rig.advance(FRAME)
    }

    expect(rig.bodyHeadingDeg("ue-002")).toBeCloseTo(90, 6)
    expect(azimuthOf(rig.pose())).toBeCloseTo(90, 1)
    // West of where the walker has got to, on its line, and still.
    expect(rig.pose().position[0]).toBeLessThan(10 + 150 * 0.025)
    expect(rig.pose().position[1]).toBeCloseTo(10, 1)
    expect(rig.hasActiveMotion()).toBe(false)
  })

  it("waits for a flight to land before it swings, and sets off from where the flight lands", () => {
    const scene = sceneOf()
    const rig = rigOf(scene)
    rig.flyToPreset("follow", scene, "ue-002")
    // The walker goes east while the camera is still on its way to the follow view.
    rig.update(walkerAt(scene, 10, 10))
    rig.update(walkerAt(scene, 14, 10))
    play(rig, 0.6)

    // Half-way through its flight the camera is still on the flight's path, looking north.
    expect(azimuthOf(rig.pose())).toBeCloseTo(0, 6)

    // The flight lands — where the walker was, to the side of where it is now. The swing sets off
    // from exactly where the camera landed: its first frame leaves it there, and a tenth of a
    // second later it has moved a little way, and not by a jump.
    play(rig, 0.6)
    const landed = rig.pose()
    expect(azimuthOf(landed)).toBeCloseTo(0, 6)
    expect(rig.hasActiveMotion()).toBe(true)
    play(rig, FRAME)
    expect(rig.pose()).toEqual(landed)
    play(rig, 0.1)
    const step = Math.hypot(rig.pose().position[0] - landed.position[0], rig.pose().position[1] - landed.position[1], rig.pose().position[2] - landed.position[2])
    expect(step).toBeGreaterThan(0.001)
    expect(step).toBeLessThan(1)

    play(rig, 4)

    // Behind the walker, on the way it went.
    expect(azimuthOf(rig.pose())).toBeCloseTo(90, 1)
    expect(rig.pose().position[0]).toBeLessThan(14)
    expect(rig.hasActiveMotion()).toBe(false)
  })

  it("stops swinging when the person takes the camera while the swing is under way", () => {
    const scene = sceneOf()
    const rig = following(scene)
    rig.update(walkerAt(scene, 10, 10))
    rig.update(walkerAt(scene, 14, 10))
    play(rig, 0.1)
    expect(rig.hasActiveMotion()).toBe(true)

    rig.adoptCamera(new Vector3(20, 2, -10), new Vector3(14, 1.5, -10))
    const own = rig.pose()
    play(rig, 3)

    expect(rig.pose()).toEqual(own)
    expect(rig.hasActiveMotion()).toBe(false)
  })
})
