/**
 * The timeline of a run (feature 43): the browser's own slider over a rail that shows how
 * far the run has gone and shades every stretch over which one of its events happens — a handover,
 * a blockage, a burst of interference, a fault, a control decision — and under the rail an anchor
 * for each of them: a button that takes the playhead to the very event it marks.
 *
 * The manner is the reference page's (ADR-0014): a pale rail with the run's progress on it and the
 * shading of its events over that, the thumb of the slider riding on top of it, and the anchors in
 * a row below. A kind keeps the colour it has on every chart ({@link eventKindSlot}).
 *
 * However many events a run marks, what is drawn here stays within what a bar can hold: the
 * events of a kind that follow one another are shaded as one stretch, and the anchors are kept to
 * a number, with those left out counted beside them (`eventRail`).
 *
 * The slider is the browser's own, so that a keyboard, a screen reader and a test reach it the
 * same way. It steps by one window of the run, never inside one.
 */

import { useMemo } from "react"
import type { CSSProperties, ReactElement } from "react"
import { useChartTheme } from "../../ui/chartTheme"
import type { PlaybackEventKind, PlaybackEventMarkerJson } from "../api/types"
import { EVENT_KINDS, eventKindSlot, eventKindWord } from "./eventKinds"
import { eventAnchors, eventStretches } from "./eventRail"
import type { EventStretch } from "./eventRail"
import { formatSimClock } from "./SimClock"

export interface TimelineScrubberProps {
  readonly simTimeS: number
  readonly durationS: number
  /** How long one window is, in seconds: the smallest step the slider takes. */
  readonly windowS: number
  readonly events: readonly PlaybackEventMarkerJson[]
  readonly onSeek: (timeS: number) => void
  /**
   * Puts the playhead at the very event an anchor marks, as the playback a bar is bound to does.
   * Where it is not given, the anchor's moment alone is given to `onSeek`.
   */
  readonly onSeekToEvent?: (event: PlaybackEventMarkerJson) => void
}

/** How an event is named: its kind, when it happens, which node it is about, and what the run says of it. */
export function eventMarkerLabel(event: PlaybackEventMarkerJson): string {
  return [eventKindWord(event.kind), formatSimClock(event.sim_time_s), event.node_id ?? "", event.label]
    .filter((part) => part !== "")
    .join(" ")
}

/** How wide a single event is marked on the rail, in rem: a moment has no width of its own. */
const MOMENT_WIDTH_REM = 0.1875

/**
 * The slider, drawn with nothing of its own: the rail behind it is the track, and only the thumb
 * is the browser's to place. The thumb is a white-ringed dot of the control's blue, as the
 * reference page's is.
 */
const SLIDER =
  "absolute inset-0 h-full w-full cursor-pointer appearance-none bg-transparent " +
  "[&::-webkit-slider-runnable-track]:h-full [&::-webkit-slider-runnable-track]:appearance-none [&::-webkit-slider-runnable-track]:bg-transparent " +
  "[&::-webkit-slider-thumb]:mt-0.5 [&::-webkit-slider-thumb]:h-4 [&::-webkit-slider-thumb]:w-4 [&::-webkit-slider-thumb]:appearance-none " +
  "[&::-webkit-slider-thumb]:rounded-full [&::-webkit-slider-thumb]:border-[3px] [&::-webkit-slider-thumb]:border-card [&::-webkit-slider-thumb]:bg-control " +
  "[&::-webkit-slider-thumb]:shadow-[0_0_0_1px_var(--input-hover),0_1px_4px_rgb(19_55_99/0.27)] " +
  "[&::-moz-range-track]:h-full [&::-moz-range-track]:bg-transparent " +
  "[&::-moz-range-thumb]:h-4 [&::-moz-range-thumb]:w-4 [&::-moz-range-thumb]:rounded-full [&::-moz-range-thumb]:border-[3px] " +
  "[&::-moz-range-thumb]:border-card [&::-moz-range-thumb]:bg-control " +
  "[&::-moz-range-thumb]:shadow-[0_0_0_1px_var(--input-hover),0_1px_4px_rgb(19_55_99/0.27)]"

/** An anchor of the timeline: a chip a person can read at a glance and press. */
const ANCHOR =
  "inline-flex h-5 max-w-full shrink-0 cursor-pointer items-center gap-1 rounded-tag border border-border bg-card px-1.5 text-xs leading-4 text-muted-foreground transition-colors hover:border-input-hover hover:bg-accent hover:text-accent-foreground motion-reduce:transition-none"

/** Where a moment of the run falls on the rail, as a share of its length from 0 to 100. */
function shareOf(timeS: number, durationS: number): number {
  return durationS > 0 ? Math.min(100, Math.max(0, (timeS / durationS) * 100)) : 0
}

/** Where a stretch of events is drawn on the rail: a moment as a mark centred on it, a run of them from its first to its last. */
function placeOf(stretch: EventStretch, durationS: number): Pick<CSSProperties, "left" | "width" | "minWidth"> {
  const from = shareOf(stretch.fromS, durationS)
  if (stretch.toS === stretch.fromS) {
    return { left: `calc(${from}% - ${MOMENT_WIDTH_REM / 2}rem)`, width: `${MOMENT_WIDTH_REM}rem` }
  }
  return { left: `${from}%`, width: `${shareOf(stretch.toS, durationS) - from}%`, minWidth: `${MOMENT_WIDTH_REM}rem` }
}

/** The timeline of a run, with its events shaded on its rail and anchored under it. */
export function TimelineScrubber({ simTimeS, durationS, windowS, events, onSeek, onSeekToEvent }: TimelineScrubberProps): ReactElement {
  const theme = useChartTheme()
  const stretches = useMemo(() => eventStretches(events, durationS, windowS), [events, durationS, windowS])
  const { anchors, total } = useMemo(() => eventAnchors(events), [events])
  // Each kind marked has a lane of its own on the rail, so that no kind shades another; the rail is as tall as its lanes need.
  const lanes = useMemo(
    () => [...new Set(stretches.map((stretch) => stretch.kind))].sort((first, second) => EVENT_KINDS.indexOf(first) - EVENT_KINDS.indexOf(second)),
    [stretches],
  )
  const colourOf = (kind: PlaybackEventKind): string => theme.palette[eventKindSlot(kind)] ?? theme.primary
  const leftOut = total - anchors.length

  return (
    <div className="flex min-w-0 flex-col gap-1">
      <div className="relative h-5 w-full">
        <div
          aria-hidden="true"
          className="pointer-events-none absolute top-1/2 left-2 right-2 -translate-y-1/2 overflow-hidden rounded-full bg-input"
          style={{ height: `${Math.max(6, lanes.length * 3 - 1)}px` }}
        >
          <span className="absolute inset-y-0 left-0 bg-control/60" style={{ width: `${shareOf(simTimeS, durationS)}%` }} />
          <div className="absolute inset-0 flex flex-col gap-px">
            {lanes.map((kind) => (
              <div key={kind} className="relative min-h-0 flex-1">
                {stretches
                  .filter((stretch) => stretch.kind === kind)
                  .map((stretch, index) => (
                    <span
                      key={index}
                      data-event-kind={kind}
                      data-event-from-s={stretch.fromS}
                      data-event-to-s={stretch.toS}
                      className="absolute inset-y-0 opacity-75"
                      style={{ ...placeOf(stretch, durationS), backgroundColor: colourOf(kind) }}
                    />
                  ))}
              </div>
            ))}
          </div>
        </div>
        <input
          type="range"
          aria-label="时间轴"
          className={SLIDER}
          min={0}
          max={durationS}
          step={windowS}
          value={Math.min(durationS, Math.max(0, simTimeS))}
          onChange={(event) => onSeek(Number(event.target.value))}
        />
      </div>
      {anchors.length > 0 && (
        <div role="group" aria-label="事件标记" className="flex min-w-0 flex-wrap items-center gap-1">
          {anchors.map((event, index) => {
            const name = eventMarkerLabel(event)
            return (
              <button
                key={`${event.kind}-${index}`}
                type="button"
                data-event-kind={event.kind}
                aria-label={name}
                title={name}
                onClick={() => (onSeekToEvent === undefined ? onSeek(event.sim_time_s) : onSeekToEvent(event))}
                className={ANCHOR}
              >
                <span aria-hidden="true" className="size-1.5 shrink-0 rounded-full" style={{ backgroundColor: colourOf(event.kind) }} />
                <span className="truncate">
                  {eventKindWord(event.kind)} {formatSimClock(event.sim_time_s)}
                </span>
              </button>
            )
          })}
          {leftOut > 0 && (
            <span className="text-xs leading-5 text-muted-foreground" title="事件太多，轨道上仍标出了每一个">
              其余 {leftOut} 个未列出
            </span>
          )}
        </div>
      )}
    </div>
  )
}
