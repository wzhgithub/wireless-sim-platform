/**
 * What the viewports read out under the pointer (feature 73): where it is in the place, in
 * metres, and what stands there — a node with what it measured in the window being shown, a
 * body, or the ground alone. The 3D viewport and the plan say the same thing for the same point.
 */

import { describeSceneNode } from "./twinScene"
import type { TwinScene } from "./twinScene"

/** What is under the pointer, as a viewport worked it out. */
export interface HoverReadout {
  /** Where the pointer is, in the venue's metres. */
  readonly x: number
  readonly y: number
  readonly nodeId: string | null
  readonly obstacleId: string | null
}

/** The line a viewport reads out under the pointer, or the one it shows when the pointer is away. */
export function readoutText(readout: HoverReadout | null, scene: TwinScene): string {
  if (readout === null) {
    return "x — m · y — m"
  }
  const node = scene.nodes.find((candidate) => candidate.id === readout.nodeId)
  const obstacle = scene.obstacles.find((candidate) => candidate.id === readout.obstacleId)
  const parts = [
    `x ${readout.x.toFixed(1)} m · y ${readout.y.toFixed(1)} m`,
    node === undefined ? null : describeSceneNode(node),
    obstacle === undefined
      ? null
      : `${obstacle.siteLocked ? "现场" : ""}遮挡物 ${obstacle.id}${obstacle.name === "" ? "" : ` · ${obstacle.name}`}`,
  ]
  return parts.filter((part) => part !== null && part !== "").join(" · ")
}
