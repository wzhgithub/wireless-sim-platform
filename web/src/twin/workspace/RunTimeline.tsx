/**
 * The timeline of a run, docked under the scene of the Twin Workspace: the run's length, the events
 * its timeline marks, and the playhead — all of the same run that the scene and the playback bar
 * show, so that the scene, the numbers and the timeline speak of one simulation moment (ADR-0014).
 *
 * The timeline draws what the playback's controls already hold; it reads nothing itself. The line
 * under the track says where the playhead stands, how long a window is, and how many windows the
 * run has, in the words a person reads.
 */

import type { ReactElement } from "react"
import type { PlaybackEventMarkerJson } from "../api/types"
import { eventMarkerLabel } from "../playback/TimelineScrubber"
import type { PlaybackController } from "../playback/usePlaybackController"

export interface RunTimelineProps {
  readonly controls: PlaybackController
  /** The events the run's timeline marks, as its manifest lists them. */
  readonly events: readonly PlaybackEventMarkerJson[]
  /** How many windows the run has; null until its shape is read. */
  readonly frameCount: number | null
  /** What the line under the track says of the events, where the page draws them elsewhere. */
  readonly eventsNote?: string
}

/** The run's timeline: its events marked on a track, the playhead over them, and a line on where it stands. */
export function RunTimeline({ controls, events, frameCount, eventsNote = "" }: RunTimelineProps): ReactElement {
  const durationS = controls.durationS
  const shareOf = (timeS: number): number => (durationS > 0 ? Math.min(100, (timeS / durationS) * 100) : 0)
  return (
    <div role="group" aria-label="运行的事件" className="flex min-w-0 flex-col gap-1.5">
      <div className="relative h-6 rounded-md border border-border bg-muted/40">
        {events.map((event, index) => (
          <span
            key={`${event.kind}-${index}`}
            aria-hidden="true"
            title={eventMarkerLabel(event)}
            className="absolute top-1.5 h-3 w-1 -translate-x-1/2 rounded-full bg-[var(--info)]"
            style={{ left: `${shareOf(event.sim_time_s)}%` }}
          />
        ))}
        <span data-playhead-at={controls.simTimeS} aria-hidden="true" className="absolute top-[-0.25rem] h-7 w-0.5 rounded-full bg-[var(--ring)]" style={{ left: `${shareOf(controls.simTimeS)}%` }} />
      </div>
      <p className="text-xs leading-5 text-muted-foreground">
        0 s — {durationS.toFixed(1)} s；播放头在 {controls.simTimeS.toFixed(1)} s，每个窗口 {Math.round(controls.windowS * 1000)} ms
        {frameCount === null ? "" : `，共 ${frameCount} 个窗口`}。事件 {events.length} 个{eventsNote === "" ? "。" : `，${eventsNote}`}
      </p>
    </div>
  )
}
