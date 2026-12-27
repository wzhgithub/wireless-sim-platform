/**
 * How a node of the scenario is told apart, in both viewports: by what it is, and by the station
 * it belongs to. A station is a mast; a terminal is a mark by its type — a dot for a pedestrian,
 * a square for a vehicle, a robot dog or a lift truck, a diamond for a drone, a lens for a
 * camera, a ring for a relay or a monitor, a burst for a jammer. The plan draws these as flat
 * shapes and the 3D viewport as marks of the same shape at a size in pixels, so the same node
 * reads as the same thing in both.
 *
 * A node's colour says which station it belongs to. Each station has a colour of its own, in the
 * order the run lists the stations, taken from the chart theme's palette; a terminal wears the
 * colour of the station serving it, and so does the line from the terminal to that station. A
 * terminal served by no station, and a monitor, are drawn in the palette's quiet colour; a
 * jammer, in the colour of what went wrong. Where there are more stations than the palette has
 * hues, the colours come round again.
 */

import type { ChartTheme } from "../../ui/chartTheme"
import type { AccessLine, SceneNode, TwinScene } from "./twinScene"

/** The shape a node's mark takes: a station's mast, a core gateway's cabinet, and a terminal's mark by its type. */
export type NodeGlyphShape = "mast" | "cabinet" | "dot" | "square" | "diamond" | "lens" | "ring" | "burst"

/** A node's mark by what the node is. */
export function glyphOf(node: SceneNode): NodeGlyphShape {
  if (node.kind === "station") {
    return "mast"
  }
  // A core gateway is drawn as the cabinet it is, not as a station's mast with its antenna panels.
  if (node.kind === "core") {
    return "cabinet"
  }
  if (node.kind === "monitor" || node.terminalType === "relay") {
    return "ring"
  }
  if (node.kind === "jammer") {
    return "burst"
  }
  const type = node.terminalType
  if (type === "uav") {
    return "diamond"
  }
  if (type === "fixed_camera" || type === "camera") {
    return "lens"
  }
  return type === "vehicle" || type === "agv" || type === "forklift" || type === "robot_dog" ? "square" : "dot"
}

/** The stations of a scene, in the order its cast lists them: the order their colours are given out in. */
export function stationOrderOf(scene: TwinScene): readonly string[] {
  return scene.nodes.filter((node) => node.kind === "station").map((node) => node.id)
}

/** How many stations have a colour of their own before the colours come round again: the palette's hues, less its quiet one. */
export const STATION_COLOUR_COUNT = 5

/** The colour of the station at one place in the order of the stations. */
export function stationColourAt(index: number, theme: ChartTheme): string {
  return theme.palette[index % STATION_COLOUR_COUNT] ?? theme.primary
}

/**
 * A node's colour: its station's, for a terminal; its own, for a station, by its place among
 * them. `stationOrder` is {@link stationOrderOf} of the scene; without it a station is drawn in
 * the palette's first colour and a terminal in its kind's.
 */
export function nodeColour(node: SceneNode, theme: ChartTheme, stationOrder: readonly string[] = []): string {
  if (node.kind === "jammer") {
    return theme.error
  }
  if (node.kind === "monitor") {
    return theme.palette[5]
  }
  // A core gateway wears no station's colour: the stations' colours are theirs alone, one each.
  if (node.kind === "core") {
    return theme.text
  }
  if (node.kind === "station") {
    const index = stationOrder.indexOf(node.id)
    return index < 0 ? theme.palette[0] : stationColourAt(index, theme)
  }
  const serving = node.servingId === null ? -1 : stationOrder.indexOf(node.servingId)
  return serving < 0 ? theme.palette[5] : stationColourAt(serving, theme)
}

/** How long one dot takes to run the whole of a line, in seconds. */
export const TRAFFIC_DOT_SECONDS = 1.6

/** The least rate, in Mbit/s, that puts one more dot on a line. */
export const MBPS_PER_TRAFFIC_DOT = 1

/** The most dots a line carries, however busy it is. */
export const MOST_TRAFFIC_DOTS = 4

/**
 * How many dots run along an access line: none where it carried nothing, and otherwise one for
 * each `MBPS_PER_TRAFFIC_DOTS` of the way it is drawn by, up to `MOST_TRAFFIC_DOTS`. The dots
 * are an illustration of the traffic, not a count of its packets.
 */
export function trafficDotCount(line: AccessLine): number {
  if (!line.active) {
    return 0
  }
  const mbps = line.direction === "uplink" ? line.uplinkMbps : line.downlinkMbps
  return Math.min(MOST_TRAFFIC_DOTS, 1 + Math.floor(mbps / MBPS_PER_TRAFFIC_DOT))
}

/** A node's radius in metres: its own, or what makes it a visible mark where the place is large. */
export function nodeRadiusMetres(node: SceneNode, scale: number): number {
  const own = node.kind === "station" || node.kind === "core" ? 1.5 : 0.8
  const leastPixels = node.kind === "station" || node.kind === "core" ? 8 : 5
  return Math.max(own, leastPixels / scale)
}
