/**
 * What a point of the place hits: the node nearest to it, or the body that holds it. A click and
 * a hover ask the same question in the 2D viewport, in the place's own metres.
 */

import type { SceneObstacle, TwinScene } from "../shared/twinScene"

/** The node nearest to a point of the place, when one stands within `toleranceM` metres of it; else null. */
export function pickNodeAt(scene: TwinScene, point: readonly [number, number], toleranceM: number): string | null {
  let nearest: { readonly id: string; readonly distance: number } | null = null
  for (const node of scene.nodes) {
    const distance = Math.hypot(node.position[0] - point[0], node.position[1] - point[1])
    if (distance <= toleranceM && (nearest === null || distance < nearest.distance)) {
      nearest = { id: node.id, distance }
    }
  }
  return nearest?.id ?? null
}

/** The body drawn last at a point of the place — the one a person would see on top — or null. */
export function pickObstacleAt(scene: TwinScene, point: readonly [number, number]): string | null {
  for (let index = scene.obstacles.length - 1; index >= 0; index -= 1) {
    const obstacle = scene.obstacles[index]
    if (obstacle !== undefined && pointIsInside(obstacle, point)) {
      return obstacle.id
    }
  }
  return null
}

function pointIsInside(obstacle: SceneObstacle, point: readonly [number, number]): boolean {
  const [cx, cy] = obstacle.position
  if (obstacle.shape === "polygon") {
    return pointIsInPolygon(obstacle.footprint ?? [], point)
  }
  // The body's turn is undone on the point, so that a turned body is tested as an upright one.
  const angle = (-obstacle.yawDeg * Math.PI) / 180
  const dx = point[0] - cx
  const dy = point[1] - cy
  const localX = dx * Math.cos(angle) - dy * Math.sin(angle)
  const localY = dx * Math.sin(angle) + dy * Math.cos(angle)
  if (obstacle.shape === "cylinder") {
    return Math.hypot(localX, localY) <= obstacle.size[0] / 2
  }
  return Math.abs(localX) <= obstacle.size[0] / 2 && Math.abs(localY) <= obstacle.size[1] / 2
}

/** Whether a point lies inside a polygon, by counting the edges a ray from it crosses. */
function pointIsInPolygon(polygon: ReadonlyArray<readonly [number, number]>, point: readonly [number, number]): boolean {
  let inside = false
  for (let index = 0, previous = polygon.length - 1; index < polygon.length; previous = index++) {
    const [xi, yi] = polygon[index] ?? [0, 0]
    const [xp, yp] = polygon[previous] ?? [0, 0]
    const crosses = yi > point[1] !== yp > point[1] && point[0] < ((xp - xi) * (point[1] - yi)) / (yp - yi || 1e-12) + xi
    if (crosses) {
      inside = !inside
    }
  }
  return inside
}
