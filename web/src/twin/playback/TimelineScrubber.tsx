/**
 * The timeline of a run (feature 43): a slider that puts the playhead anywhere in the run, with
 * above it a marker for each moment the run's timeline marks — a handover, an occlusion, a burst
 * of interference, a fault, a control decision. A marker is a button: it takes the playhead to
 * its moment.
 *
 * The slider is the browser's own, so that a keyboard, a screen reader and a test reach it the
 * same way. It steps by one window of the run, never inside one.
 */

import type { ReactElement } from "react"
import { useChartTheme } from "../../ui/chartTheme"
import type { PlaybackEventMarkerJson } from "../api/types"
import { eventKindSlot, eventKindWord } from "./eventKinds"
import { formatSimClock } from "./SimClock"

export interface TimelineScrubberProps {
  readonly simTimeS: number
  readonly durationS: number
  /** How long one window is, in seconds: the smallest step the slider takes. */
  readonly windowS: number
  readonly events: readonly PlaybackEventMarkerJson[]
  readonly onSeek: (timeS: number) => void
}

/** How an event's marker is named: its kind, when it happens, which node it is about, and what the run says of it. */
export function eventMarkerLabel(event: PlaybackEventMarkerJson): string {
  return [eventKindWord(event.kind), formatSimClock(event.sim_time_s), event.node_id ?? "", event.label]
    .filter((part) => part !== "")
    .join(" ")
}

/** The timeline of a run, with its events marked. */
export function TimelineScrubber({ simTimeS, durationS, windowS, events, onSeek }: TimelineScrubberProps): ReactElement {
  const theme = useChartTheme()
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <div role="group" aria-label="事件标记" className="relative h-5 w-full">
        {events.map((event, index) => (
          <button
            key={`${event.kind}-${index}`}
            type="button"
            data-event-kind={event.kind}
            aria-label={eventMarkerLabel(event)}
            title={eventMarkerLabel(event)}
            onClick={() => onSeek(event.sim_time_s)}
            className="absolute top-0.5 flex h-4 w-3 -translate-x-1/2 cursor-pointer items-center justify-center rounded-sm hover:bg-accent"
            style={{ left: `${durationS > 0 ? (event.sim_time_s / durationS) * 100 : 0}%` }}
          >
            <span
              aria-hidden="true"
              className="block h-3.5 w-1 rounded-full"
              style={{ backgroundColor: theme.palette[eventKindSlot(event.kind)] ?? theme.primary }}
            />
          </button>
        ))}
      </div>
      <input
        type="range"
        aria-label="时间轴"
        className="w-full accent-control"
        min={0}
        max={durationS}
        step={windowS}
        value={Math.min(durationS, Math.max(0, simTimeS))}
        onChange={(event) => onSeek(Number(event.target.value))}
      />
    </div>
  )
}
