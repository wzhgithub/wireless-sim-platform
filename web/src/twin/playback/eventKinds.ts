/**
 * The kinds of moment a run's timeline marks, in a word and with a colour of their own
 * (features 43 and 64). A kind keeps its colour wherever it is marked — on the timeline, on a
 * chart, in a feed — so that a person learns it once.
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

/** A kind's place in the fixed order, which is the colour the chart theme gives it. */
export function eventKindSlot(kind: PlaybackEventKind): number {
  return Math.max(0, EVENT_KINDS.indexOf(kind))
}
