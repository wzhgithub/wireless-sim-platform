/**
 * The clock of a scene's preview: how far the preview is into the scene's script, in seconds, told
 * by the browser's animation frames.
 *
 * While no run of a scene is on screen, the workspace shows the scene's script as geometry alone
 * (`./scriptPreview`), moving as time passes. The time here is only that: a count of the seconds
 * since the preview began, which begins again at the end of the script, as a playback that loops
 * does. A page left in the background does not jump the preview on when it comes back — one frame
 * carries at most half a second — and where the person asks the browser for less motion the preview
 * does not move at all: it stays at the script's first moment.
 *
 * The clock keeps no time of its own and reads no clock of the system's: a frame is told its
 * moment by the browser, and the preview at a moment is worked out from the scene alone.
 */

import { useEffect, useState } from "react"
import { prefersReducedMotion } from "../playback/PlaybackEngine"

/** The longest stretch of time one frame may carry, in seconds. */
const LONGEST_STEP_S = 0.5

/**
 * How far the preview of a scene's script is into the script, in seconds, from its first moment to
 * its last and back to its first. It stands still where `active` is false, and where the person asks
 * the browser for less motion.
 *
 * @param active Whether the scene is shown as the preview of its script.
 * @param loopS How long the script is, in seconds; the preview begins again there. Where it is not a
 *   positive number, the preview's time runs on.
 */
export function useScriptPreview(active: boolean, loopS: number): number {
  const [intoScriptS, setIntoScriptS] = useState(0)
  useEffect(() => {
    if (!active || prefersReducedMotion()) {
      return
    }
    let elapsedS = 0
    let last: number | null = null
    let frame = 0
    const tick = (now: number): void => {
      if (last !== null) {
        elapsedS += Math.min(LONGEST_STEP_S, Math.max(0, (now - last) / 1000))
      }
      last = now
      setIntoScriptS(loopS > 0 ? elapsedS % loopS : elapsedS)
      frame = requestAnimationFrame(tick)
    }
    frame = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(frame)
  }, [active, loopS])
  return intoScriptS
}
