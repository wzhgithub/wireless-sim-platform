/**
 * The scene's frame, and how the gateway's positions are brought into it.
 *
 * The gateway answers positions in the frame fixed to the Earth, in metres: ``x`` through the
 * Greenwich meridian, ``y`` where 90° east stands and ``z`` along the Earth's axis. Three.js
 * draws with ``y`` up, so the scene keeps the Earth's axis along ``y`` and turns the frame about
 * ``x`` by a right angle — a proper rotation, so nothing is mirrored and the east is still where
 * the east is. The scene works in kilometres, which keeps its numbers readable.
 */

import { Vector3 } from "three"

/** A position of the frame fixed to the Earth, in metres, as the scene draws it: kilometres,
 * the Earth's axis along ``y``. */
export function toScene(position: readonly [number, number, number]): Vector3 {
  return new Vector3(position[0] / 1000, position[2] / 1000, -position[1] / 1000)
}

/** Writes a position of the frame fixed to the Earth into a buffer of the scene's frame, at
 * ``offset``; the buffer's stride is three. */
export function writeScene(position: readonly [number, number, number], buffer: Float32Array, offset: number): void {
  buffer[offset] = position[0] / 1000
  buffer[offset + 1] = position[2] / 1000
  buffer[offset + 2] = -position[1] / 1000
}
