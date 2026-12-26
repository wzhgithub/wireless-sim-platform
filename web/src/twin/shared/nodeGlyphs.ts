/**
 * How a node of the scenario is told apart by its mark, in both viewports: by what it is. A
 * station is a mast; a terminal is a mark by its type — a dot for a pedestrian, a square for a
 * vehicle, a diamond for a drone, a lens for a camera, a ring for a relay or a monitor, a burst
 * for a jammer. The plan draws these as flat shapes and the 3D viewport as solids, so the same
 * node reads as the same thing in both.
 *
 * A node's colour follows what it is too, from the chart theme's palette in a fixed order, so
 * that a station is one colour everywhere and a terminal another.
 */

import type { ChartTheme } from "../../ui/chartTheme"
import type { SceneNode } from "./twinScene"

/** The shape a node's mark takes. */
export type NodeGlyphShape = "mast" | "dot" | "square" | "diamond" | "lens" | "ring" | "burst"

/** A node's mark by what the node is. */
export function glyphOf(node: SceneNode): NodeGlyphShape {
  if (node.kind === "station") {
    return "mast"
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

/** A node's colour: by what it is, from the chart theme's palette in a fixed order. */
export function nodeColour(node: SceneNode, theme: ChartTheme): string {
  const slot: Readonly<Record<SceneNode["kind"], number>> = { station: 0, terminal: 1, monitor: 2, jammer: 3 }
  return theme.palette[slot[node.kind]] ?? theme.primary
}

/** A node's radius in metres: its own, or what makes it a visible mark where the place is large. */
export function nodeRadiusMetres(node: SceneNode, scale: number): number {
  const own = node.kind === "station" ? 1.5 : 0.8
  const leastPixels = node.kind === "station" ? 8 : 5
  return Math.max(own, leastPixels / scale)
}
