/**
 * The keys that work a twin page (feature 70): the space bar plays and pauses, the arrow keys
 * step one window on and back, Escape returns to the whole place and lets the chosen node go, and
 * the keys 1 to 4 take the viewport to its four named views.
 *
 * The keys are the playback's only while the person is not typing. In a field — an input, a
 * textarea, a select, anything editable — every key is the field's, the space bar and the arrows
 * included: a search would otherwise be played and paused as it was typed.
 */

import { useEffect, useRef } from "react"
import { CAMERA_PRESET_OF_KEY } from "../shared/cameraPresets"
import type { CameraPresetId } from "../shared/cameraPresets"

/** What one key asks of the page. */
export type PlaybackKeyAction =
  | { readonly kind: "toggle" }
  | { readonly kind: "escape" }
  | { readonly kind: "step"; readonly delta: 1 | -1 }
  | { readonly kind: "camera"; readonly preset: CameraPresetId }

/** What a key asks of the page, or null when it is no shortcut. */
export function playbackActionOfKey(key: string): PlaybackKeyAction | null {
  switch (key) {
    case " ":
      return { kind: "toggle" }
    case "Escape":
      return { kind: "escape" }
    case "ArrowRight":
      return { kind: "step", delta: 1 }
    case "ArrowLeft":
      return { kind: "step", delta: -1 }
  }
  const preset = CAMERA_PRESET_OF_KEY[key]
  return preset === undefined ? null : { kind: "camera", preset }
}

/** Whether an element, or what it is inside of, was made editable; `contenteditable="false"` inside an editable one is not. */
function isEditable(element: HTMLElement): boolean {
  if (element.isContentEditable) {
    return true
  }
  // Read from the page itself as well: not every browser reports `isContentEditable`.
  for (let at: HTMLElement | null = element; at !== null; at = at.parentElement) {
    const declared = at.getAttribute("contenteditable")
    if (declared !== null) {
      return !/^false$/i.test(declared)
    }
  }
  return false
}

/** Whether the element is one a person types into, where every key is theirs. */
export function isTypingTarget(target: EventTarget | null): boolean {
  if (target === null || !(target instanceof HTMLElement)) {
    return false
  }
  return (
    isEditable(target) ||
    target instanceof HTMLInputElement ||
    target instanceof HTMLTextAreaElement ||
    target instanceof HTMLSelectElement
  )
}

export interface PlaybackShortcutHandlers {
  readonly onTogglePlay: () => void
  readonly onStep: (delta: 1 | -1) => void
  readonly onEscape: () => void
  readonly onCameraKey: (preset: CameraPresetId) => void
}

/** Makes the playback's keys work on the page, wherever the person is on it that is not a field. */
export function usePlaybackShortcuts(handlers: PlaybackShortcutHandlers): void {
  // The listener outlives a render, and asks for the page's latest answers.
  const ref = useRef(handlers)
  ref.current = handlers
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || isTypingTarget(event.target)) {
        return
      }
      const action = playbackActionOfKey(event.key)
      if (action === null) {
        return
      }
      // The key is the playback's now: the page does not scroll for the space bar or an arrow.
      event.preventDefault()
      const latest = ref.current
      switch (action.kind) {
        case "toggle":
          latest.onTogglePlay()
          break
        case "escape":
          latest.onEscape()
          break
        case "step":
          latest.onStep(action.delta)
          break
        case "camera":
          latest.onCameraKey(action.preset)
          break
      }
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])
}
