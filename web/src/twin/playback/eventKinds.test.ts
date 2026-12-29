import { describe, expect, it } from "vitest"
import type { PlaybackEventKind } from "../api/types"
import { EVENT_KINDS, eventKindSlot, eventKindWord } from "./eventKinds"

describe("the kinds of moment a run's timeline marks", () => {
  it("are the five the gateway names, each in a word of its own", () => {
    expect(EVENT_KINDS).toEqual(["handover", "occlusion", "interference", "fault", "control_decision"])
    const words = EVENT_KINDS.map(eventKindWord)

    expect(words).toEqual(["小区切换", "遮挡", "干扰", "故障", "控制决策"])
    expect(new Set(words).size).toBe(EVENT_KINDS.length)
  })

  it.each([
    ["handover", 0],
    ["control_decision", 1],
    ["interference", 2],
    ["occlusion", 3],
    ["fault", 4],
  ] as const)("draw %s in the palette's place %s, by what it means", (kind, slot) => {
    expect(eventKindSlot(kind)).toBe(slot)
  })

  it("give each kind a colour of its own, from the chart theme's palette and no other", () => {
    const slots = EVENT_KINDS.map(eventKindSlot)

    expect(new Set(slots).size).toBe(EVENT_KINDS.length)
    expect(slots.every((slot) => slot >= 0 && slot < 5)).toBe(true)
  })

  it("draw a kind never heard of where the first colour is, rather than nowhere", () => {
    expect(eventKindSlot("unknown" as PlaybackEventKind)).toBe(0)
  })
})
