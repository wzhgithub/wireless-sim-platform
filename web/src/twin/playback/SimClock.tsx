/**
 * The clock of a playback (feature 44): the run's own time at the playhead, and how long the run
 * is. It reads minutes, seconds and tenths the way a stopwatch does, so that a person can see a
 * tenth of a second go by — one window of the run.
 */

import type { ReactElement } from "react"
import { cn } from "../../lib/utils"

/** A time in seconds as a stopwatch reads it: minutes, seconds and tenths. */
export function formatSimClock(seconds: number): string {
  const safe = Number.isFinite(seconds) ? Math.max(0, seconds) : 0
  const tenths = Math.floor(safe * 10 + 1e-6)
  const minutes = Math.floor(tenths / 600)
  const wholeSeconds = Math.floor((tenths - minutes * 600) / 10)
  const tenth = tenths % 10
  const hours = Math.floor(minutes / 60)
  const pad = (value: number): string => String(value).padStart(2, "0")
  return `${hours > 0 ? `${pad(hours)}:` : ""}${pad(minutes % 60)}:${pad(wholeSeconds)}.${tenth}`
}

/** A moment inside a window, as a slot is stepped through: minutes, seconds and milliseconds. */
export function formatSlotTime(seconds: number): string {
  const safe = Number.isFinite(seconds) ? Math.max(0, seconds) : 0
  const millis = Math.round(safe * 1000)
  const pad = (value: number, width: number): string => String(value).padStart(width, "0")
  return `${pad(Math.floor(millis / 60000), 2)}:${pad(Math.floor((millis % 60000) / 1000), 2)}.${pad(millis % 1000, 3)}`
}

export interface SimClockProps {
  /** Classes of the clock's own box: the Twin Workspace floats it without one. */
  readonly className?: string
  /** The run's own time at the playhead, in seconds. */
  readonly simTimeS: number
  /** How long the run is, in seconds. */
  readonly durationS: number
  /** The time outside the run, when the playback follows something that is not a recording: an instant as UTC ISO-8601 text. */
  readonly utcIso?: string | null
}

/** The run's own time at the playhead, beside the length of the run. */
export function SimClock({ simTimeS, durationS, utcIso = null, className }: SimClockProps): ReactElement {
  return (
    <output
      role="status"
      aria-label="虚拟时钟"
      className={cn("inline-flex flex-wrap items-baseline gap-x-2 rounded-lg border border-border bg-card px-3 py-1.5 tabular-nums shadow-card", className)}
    >
      <span className="font-mono text-lg leading-6 font-semibold text-foreground">{formatSimClock(simTimeS)}</span>
      <span className="font-mono text-sm leading-5 text-muted-foreground">/ {formatSimClock(durationS)}</span>
      {utcIso !== null && <span className="text-xs leading-5 text-muted-foreground">实时 {utcIso}</span>}
    </output>
  )
}
