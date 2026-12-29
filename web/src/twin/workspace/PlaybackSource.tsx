/**
 * Reads the run on screen as the playback does, and hands what it shows to the page.
 *
 * A page of the workspace keeps its scene and its dock mounted while the run on screen changes —
 * the preview of a script going over to the run the engine made of it, or one exact result taking
 * the place of another — and a playback is opened for one run alone. So the playback is read here,
 * in a part of the page that is mounted for each run, and everything it shows is handed up to the
 * page as it changes. The page then draws one scene from whatever run is on screen, and nothing of
 * the scene is mounted afresh when the run changes under it.
 *
 * A run that replaces another — the exact result of an edit — is taken up where the playhead was
 * left in the one before it, so that a change does not throw the person back to the start of the
 * run. `carryS` is that moment, read when this run replaces the one before it; where a page gives
 * none, the run starts from its own first moment.
 */

import { useEffect, useRef } from "react"
import { usePlaybackController } from "../playback/usePlaybackController"
import type { PlaybackController } from "../playback/usePlaybackController"

export interface PlaybackSourceProps {
  readonly runId: string
  /** The moment of the run before this one, to take this run up at; its own first moment where none is given. */
  readonly carryS?: number
  /** Told everything the playback shows, each time any of it changes. */
  readonly onState: (controls: PlaybackController) => void
}

/** Reads the playback of one run and hands what it shows to the page. */
export function PlaybackSource({ runId, carryS, onState }: PlaybackSourceProps): null {
  const controls = usePlaybackController(runId)
  const latest = useRef(onState)
  latest.current = onState
  const carried = useRef(false)
  // The moment is the one the playhead had when this run replaced the one before it: the new run
  // reports its own first moment at once, which must not be mistaken for it.
  const momentToCarry = useRef(carryS ?? 0)
  useEffect(() => {
    latest.current(controls)
    // The run's shape is needed first: until it is read, a moment of the run cannot be told from its end.
    if (!carried.current && controls.status === "ready" && controls.durationS > 0) {
      carried.current = true
      if (momentToCarry.current > 0) {
        controls.seek(Math.min(momentToCarry.current, controls.durationS))
      }
    }
  })
  return null
}
