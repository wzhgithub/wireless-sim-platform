import { describe, expect, it } from "vitest"
import { chartThemeFor } from "../../ui/chartTheme"
import { HANDOVER, playbackFrameFixture, playbackMetaFixture, stationId, terminalId, venueFixture } from "../api/twinFixtures"
import { buildTwinScene } from "./twinScene"
import { glyphOf, nodeColour, stationOrderOf } from "./nodeGlyphs"

const theme = chartThemeFor("light")
const venue = venueFixture()
const meta = playbackMetaFixture({ stationCount: 2, terminalCount: 6 })

function sceneOf(frameIndex: number | null = null) {
  return buildTwinScene({ venue, meta, frame: frameIndex === null ? null : playbackFrameFixture(frameIndex, { stationCount: 2, terminalCount: 6 }), selectedNodeId: null })
}
const nodeOf = (scene: ReturnType<typeof sceneOf>, id: string) => {
  const node = scene.nodes.find((candidate) => candidate.id === id)
  if (node === undefined) {
    throw new Error(`no node ${id}`)
  }
  return node
}

describe("the colour of a node", () => {
  it("gives each station a colour of its own, in the order the run lists them", () => {
    const scene = sceneOf()
    const order = stationOrderOf(scene)

    expect(order).toEqual([stationId(1), stationId(2)])
    expect(nodeColour(nodeOf(scene, stationId(1)), theme, order)).toBe(theme.palette[0])
    expect(nodeColour(nodeOf(scene, stationId(2)), theme, order)).toBe(theme.palette[1])
    expect(nodeColour(nodeOf(scene, stationId(1)), theme, order)).not.toBe(nodeColour(nodeOf(scene, stationId(2)), theme, order))
  })

  it("draws a terminal in the colour of the station serving it, so that a station, its terminals and its lines read as one", () => {
    const scene = sceneOf(0)
    const order = stationOrderOf(scene)
    // Terminals are shared among the stations in turn: the first serves terminals 1 and 3.
    for (const id of [terminalId(1), terminalId(3)]) {
      expect(nodeColour(nodeOf(scene, id), theme, order)).toBe(nodeColour(nodeOf(scene, stationId(1)), theme, order))
    }
    expect(nodeColour(nodeOf(scene, terminalId(2)), theme, order)).toBe(nodeColour(nodeOf(scene, stationId(2)), theme, order))

    // A terminal that hands over changes colour with its station.
    const servedBy = (station: string) =>
      buildTwinScene({
        venue,
        meta,
        frame: {
          ...playbackFrameFixture(HANDOVER.windowIndex, { stationCount: 2, terminalCount: 6 }),
          terminals: playbackFrameFixture(HANDOVER.windowIndex, { stationCount: 2, terminalCount: 6 }).terminals.map((sample) =>
            sample.node_id === HANDOVER.terminal ? { ...sample, serving_node_id: station } : sample,
          ),
        },
        selectedNodeId: null,
      })
    expect(nodeColour(nodeOf(servedBy(HANDOVER.from), HANDOVER.terminal), theme, order)).toBe(nodeColour(nodeOf(scene, HANDOVER.from), theme, order))
    expect(nodeColour(nodeOf(servedBy(HANDOVER.to), HANDOVER.terminal), theme, order)).toBe(nodeColour(nodeOf(scene, HANDOVER.to), theme, order))
  })

  it("draws a terminal served by no station, and a monitor, in the quiet colour; a jammer in the colour of what went wrong", () => {
    const order = [stationId(1)]
    const unserved = { ...nodeOf(sceneOf(), terminalId(1)), servingId: null }
    expect(nodeColour(unserved, theme, order)).toBe(theme.palette[5])
    expect(nodeColour({ ...unserved, kind: "monitor" }, theme, order)).toBe(theme.palette[5])
    expect(nodeColour({ ...unserved, kind: "jammer" }, theme, order)).toBe(theme.error)
  })

  it("keeps the stations apart by colour where there are more of them than the palette has hues, by coming round again", () => {
    const scene = buildTwinScene({
      venue,
      meta: playbackMetaFixture({ stationCount: 7, terminalCount: 2 }),
      frame: null,
      selectedNodeId: null,
    })
    const order = stationOrderOf(scene)
    const colours = order.map((id) => nodeColour(nodeOf(scene, id), theme, order))

    expect(colours.slice(0, 5)).toEqual([...theme.palette.slice(0, 5)])
    expect(colours[5]).toBe(theme.palette[0])
    expect(colours[6]).toBe(theme.palette[1])
  })
})

describe("the mark of a node", () => {
  const withType = (terminalType: string) => ({ ...nodeOf(sceneOf(), terminalId(1)), terminalType })

  it("is known by its type: a dot for a pedestrian, a square for a vehicle and a robot dog, a diamond for a drone, a lens for a camera", () => {
    expect(glyphOf(withType("pedestrian"))).toBe("dot")
    expect(glyphOf(withType("vehicle"))).toBe("square")
    expect(glyphOf(withType("robot_dog"))).toBe("square")
    expect(glyphOf(withType("uav"))).toBe("diamond")
    expect(glyphOf(withType("fixed_camera"))).toBe("lens")
    expect(glyphOf(withType("camera"))).toBe("lens")
  })

  it("is a mast for a station, whatever its type is called", () => {
    expect(glyphOf(nodeOf(sceneOf(), stationId(1)))).toBe("mast")
  })
})
