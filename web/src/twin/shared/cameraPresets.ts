/**
 * The named views a person can take of a place (features 8, 9 and 70): the whole place, a street
 * close up, the water at its edge, looked straight down on, following one node as it moves, and
 * from a corner of the place. Each has the key that takes the viewport to it, where it has one.
 *
 * A viewport is asked for one with a {@link CameraRequest}: the preset, and a number a page
 * raises each time it asks — so that asking for the same view twice is two requests.
 */

export type CameraPresetId = "overview" | "street" | "riverside" | "top-down" | "follow" | "corner"

export interface CameraPreset {
  readonly id: CameraPresetId
  readonly label: string
  /** The key on the keyboard that takes the viewport to this view; empty where there is none. */
  readonly key: string
}

/** The named views, in the order they are offered. The four that have keys keep them. */
export const CAMERA_PRESETS: readonly CameraPreset[] = [
  { id: "overview", label: "总览", key: "1" },
  { id: "street", label: "街区近景", key: "" },
  { id: "riverside", label: "滨河", key: "" },
  { id: "top-down", label: "俯视", key: "2" },
  { id: "follow", label: "跟随", key: "3" },
  { id: "corner", label: "角落", key: "4" },
]

/** The view a number key names, by the key as the keyboard gives it. */
export const CAMERA_PRESET_OF_KEY: Readonly<Record<string, CameraPresetId>> = {
  "1": "overview",
  "2": "top-down",
  "3": "follow",
  "4": "corner",
}

/** A view a viewport can be asked for: one of the named views, or a close view of one node. */
export type CameraView = CameraPresetId | "focus"

export interface CameraRequest {
  readonly preset: CameraView
  /** Raised by the page each time it asks, so that the same view can be asked for again. */
  readonly serial: number
  /** The node the focus view comes close to; named by no other view. */
  readonly nodeId?: string | null
}

/** The view a preset names, in a word. */
export function cameraPresetLabel(preset: CameraPresetId): string {
  return CAMERA_PRESETS.find((candidate) => candidate.id === preset)?.label ?? preset
}
