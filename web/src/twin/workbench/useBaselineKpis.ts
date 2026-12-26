/**
 * The same numbers as the cards show, for the run the active one is read against (features 23 and
 * 50): the baseline's window at the moment the playhead stands in.
 *
 * One window of the baseline run is read whenever the playhead comes to another window — after a
 * short rest, so that a playhead moving through a run does not read every window it passes — and
 * never more than the one window that is shown. A reading belongs to the run and the window it
 * was asked for: it is shown for neither another run nor another window.
 */

import { useEffect, useState } from "react"
import type { GatewayClient } from "../../api/gatewayClient"
import type { PlaybackFrameJson } from "../api/types"
import { fetchPlaybackFrames } from "../api/twinClient"
import { kpisOfFrame } from "./workbenchMetrics"

/** How long the playhead rests in a window before the baseline's window there is read. */
const REST_MS = 150

interface Reading {
  readonly runId: string
  readonly windowIndex: number
  readonly frame: PlaybackFrameJson | null
}

/** The cards' numbers of the baseline run, in the window the playhead stands in; null when that window was not read. */
export function useBaselineKpis(
  client: GatewayClient,
  runId: string | null,
  windowIndex: number | null,
): ReturnType<typeof kpisOfFrame> | null {
  const [reading, setReading] = useState<Reading | null>(null)

  useEffect(() => {
    if (runId === null || windowIndex === null) {
      return
    }
    let current = true
    const timer = window.setTimeout(() => {
      fetchPlaybackFrames(client, runId, { fromIdx: windowIndex, limit: 1 }).then(
        (page) => {
          if (current) {
            setReading({ runId, windowIndex, frame: page.frames[0] ?? null })
          }
        },
        () => {
          if (current) {
            setReading({ runId, windowIndex, frame: null })
          }
        },
      )
    }, REST_MS)
    return () => {
      current = false
      window.clearTimeout(timer)
    }
  }, [client, runId, windowIndex])

  return reading !== null && reading.runId === runId && reading.windowIndex === windowIndex && reading.frame !== null
    ? kpisOfFrame(reading.frame)
    : null
}
