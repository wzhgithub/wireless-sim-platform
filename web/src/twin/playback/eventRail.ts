/**
 * What the timeline draws of a run's events, worked out without drawing anything (feature 43):
 * the stretches of the run over which each kind of event happens, to be shaded on the rail, and
 * the anchors a person jumps from.
 *
 * A run can mark a handful of moments or thousands. The rail shades every event, but never with
 * more marks than it can hold: events of one kind that follow one another are one stretch, and
 * where there are more stretches than the rail should draw, events further apart are taken to
 * follow one another until there are not. The anchors are buttons, each of a row a bar can hold:
 * where the run marks more moments than that, every kind keeps a share of them — spread over the
 * whole run, so that the anchors reach its end and not only its start — and how many were left
 * out is said beside them.
 */

import type { PlaybackEventMarkerJson, PlaybackEventKind } from "../api/types"
import { EVENT_KINDS } from "./eventKinds"

/**
 * A stretch of the run over which one kind of event happens: one event on its own, or the first
 * and the last of a run of them.
 */
export interface EventStretch {
  readonly kind: PlaybackEventKind
  /** When the first of its events happens, in seconds. */
  readonly fromS: number
  /** When the last of its events happens, in seconds. */
  readonly toS: number
  /** How many events lie in it. */
  readonly count: number
}

/** How many stretches of one kind are shaded on the rail at the most, however many events a run marks. */
export const EVENT_STRETCH_LIMIT = 40

/** The anchors a timeline offers. */
export interface EventAnchors {
  /** The events they stand for, in the order they happen. */
  readonly anchors: readonly PlaybackEventMarkerJson[]
  /** How many moments the run marks, with a kind marked more than once at one moment counted once. */
  readonly total: number
}

/** How many anchors a timeline offers at the most, however many events a run marks. */
export const EVENT_ANCHOR_LIMIT = 16

/** A difference too small to be a gap: two moments this close are taken to touch. */
const TOUCHING_S = 1e-9

/** The order the timeline lists events in: by when they happen, then by their kind, then by what the run says of them. */
function inTimeOrder(first: PlaybackEventMarkerJson, second: PlaybackEventMarkerJson): number {
  return (
    first.sim_time_s - second.sim_time_s ||
    EVENT_KINDS.indexOf(first.kind) - EVENT_KINDS.indexOf(second.kind) ||
    first.label.localeCompare(second.label) ||
    (first.node_id ?? "").localeCompare(second.node_id ?? "")
  )
}

/** The moments of one kind, each joined to the stretch before it when it comes within `gapS` of that stretch's last moment. */
function joined(moments: readonly number[], kind: PlaybackEventKind, gapS: number): EventStretch[] {
  const stretches: EventStretch[] = []
  for (const moment of moments) {
    const open = stretches.at(-1)
    if (open !== undefined && moment - open.toS <= gapS + TOUCHING_S) {
      stretches[stretches.length - 1] = { ...open, toS: moment, count: open.count + 1 }
    } else {
      stretches.push({ kind, fromS: moment, toS: moment, count: 1 })
    }
  }
  return stretches
}

/** One kind's stretches with events within `gapS` of each other taken together, the gap widened until no more than `limit` remain. */
function fitted(moments: readonly number[], kind: PlaybackEventKind, gapS: number, limit: number): EventStretch[] {
  let gap = Math.max(0, gapS)
  let stretches = joined(moments, kind, gap)
  while (stretches.length > limit) {
    // Too many for the rail. Events further apart are taken to follow one another, until what is left fits.
    const span = (moments.at(-1) ?? 0) - (moments[0] ?? 0)
    gap = gap > 0 ? gap * 2 : span / Math.max(1, limit)
    stretches = joined(moments, kind, gap)
  }
  return stretches
}

/**
 * The stretches of the run over which each kind of the run's events happens, in the order they
 * start. Events of one kind that come within a window of the one before are one stretch; the
 * kinds are never joined. An event outside the run is taken at its nearest end.
 */
export function eventStretches(
  events: readonly PlaybackEventMarkerJson[],
  durationS: number,
  windowS: number,
  limit: number = EVENT_STRETCH_LIMIT,
): readonly EventStretch[] {
  const end = Math.max(0, durationS)
  const moments = new Map<PlaybackEventKind, number[]>()
  for (const event of events) {
    if (!Number.isFinite(event.sim_time_s)) {
      continue
    }
    const ofKind = moments.get(event.kind)
    const moment = Math.min(end, Math.max(0, event.sim_time_s))
    if (ofKind === undefined) {
      moments.set(event.kind, [moment])
    } else {
      ofKind.push(moment)
    }
  }
  const stretches: EventStretch[] = []
  for (const kind of EVENT_KINDS) {
    const ofKind = moments.get(kind)
    if (ofKind === undefined) {
      continue
    }
    ofKind.sort((first, second) => first - second)
    stretches.push(...fitted(ofKind, kind, windowS, Math.max(1, limit)))
  }
  return stretches.sort(
    (first, second) => first.fromS - second.fromS || EVENT_KINDS.indexOf(first.kind) - EVENT_KINDS.indexOf(second.kind),
  )
}

/** `count` of a kind's events — the first, the last and as many between as are wanted — each as far from its neighbours as the others allow. */
function spread(events: readonly PlaybackEventMarkerJson[], count: number): PlaybackEventMarkerJson[] {
  const chosen: PlaybackEventMarkerJson[] = []
  const step = count > 1 ? (events.length - 1) / (count - 1) : 0
  for (let index = 0; index < count && index < events.length; index += 1) {
    const event = events[Math.round(index * step)]
    if (event !== undefined) {
      chosen.push(event)
    }
  }
  return chosen
}

/**
 * The anchors a timeline offers to a run's events, and how many moments they stand for. While the
 * run marks no more than `limit` moments they are all of them, each the very event the run marks.
 * A kind marked more than once at one moment has one anchor there. Past that number every kind
 * keeps a share of the anchors, a kind with few events all of its own, and the rest are counted.
 */
export function eventAnchors(events: readonly PlaybackEventMarkerJson[], limit: number = EVENT_ANCHOR_LIMIT): EventAnchors {
  const marked: PlaybackEventMarkerJson[] = []
  const seen = new Set<string>()
  for (const event of [...events].sort(inTimeOrder)) {
    const moment = `${event.kind} at ${event.sim_time_s}`
    if (!seen.has(moment)) {
      seen.add(moment)
      marked.push(event)
    }
  }
  if (marked.length <= limit) {
    return { anchors: marked, total: marked.length }
  }

  const ofKind = new Map<PlaybackEventKind, PlaybackEventMarkerJson[]>()
  for (const event of marked) {
    const kindEvents = ofKind.get(event.kind)
    if (kindEvents === undefined) {
      ofKind.set(event.kind, [event])
    } else {
      kindEvents.push(event)
    }
  }
  const kinds = EVENT_KINDS.filter((kind) => ofKind.has(kind))
  const share = new Map<PlaybackEventKind, number>(kinds.map((kind) => [kind, 0]))
  for (let left = limit; left > 0; ) {
    // The anchors left are shared out among the kinds that have events not yet reached. A kind
    // with fewer events than its share takes all of them, and what it leaves goes round again.
    const open = kinds.filter((kind) => (share.get(kind) ?? 0) < (ofKind.get(kind)?.length ?? 0))
    if (open.length === 0) {
      break
    }
    const each = Math.max(1, Math.floor(left / open.length))
    for (const kind of open) {
      const room = (ofKind.get(kind)?.length ?? 0) - (share.get(kind) ?? 0)
      const more = Math.min(each, room, left)
      share.set(kind, (share.get(kind) ?? 0) + more)
      left -= more
    }
  }
  const chosen = kinds.flatMap((kind) => spread(ofKind.get(kind) ?? [], share.get(kind) ?? 0))
  return { anchors: chosen.sort(inTimeOrder), total: marked.length }
}
