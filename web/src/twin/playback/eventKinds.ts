/**
 * The kinds of moment a run's timeline marks, in a word and with a colour of their own
 * (features 43 and 64). A kind keeps its colour wherever it is marked — on the timeline, on a
 * chart, in a feed — so that a person learns it once.
 *
 * The colour is a place in the chart theme's palette, and each kind is given its place by what
 * it means. A handover is a mark like any other and takes the blue that leads. A control
 * decision is the policy at work and takes the teal of what is running. Interference takes
 * purple. A blockage is a warning and takes the orange, as the barrier on the reference page's
 * rail does. A fault is what went wrong and takes the rose, the nearest to red the palette holds.
 */

import type { PlaybackEventKind } from "../api/types"

/** The kinds, in the order the timeline and the charts list them. */
export const EVENT_KINDS: readonly PlaybackEventKind[] = [
  "handover",
  "occlusion",
  "interference",
  "fault",
  "control_decision",
]

/** A kind of event in a word, in Chinese. */
export function eventKindWord(kind: PlaybackEventKind): string {
  const words: Readonly<Record<PlaybackEventKind, string>> = {
    handover: "小区切换",
    occlusion: "遮挡",
    interference: "干扰",
    fault: "故障",
    control_decision: "控制决策",
  }
  return words[kind]
}

/** Each kind's place in the chart theme's palette: blue, teal, purple, orange and rose, in that order. */
const PALETTE_PLACE_OF_KIND: Readonly<Record<PlaybackEventKind, number>> = {
  handover: 0,
  control_decision: 1,
  interference: 2,
  occlusion: 3,
  fault: 4,
}

/** A kind's place in the palette, which is the colour the chart theme gives it; the first where a kind is not one of these. */
export function eventKindSlot(kind: PlaybackEventKind): number {
  return PALETTE_PLACE_OF_KIND[kind] ?? 0
}
