import { describe, expect, it } from "vitest"
import type { PlaybackEventMarkerJson } from "../api/types"
import { EVENT_ANCHOR_LIMIT, EVENT_STRETCH_LIMIT, eventAnchors, eventStretches } from "./eventRail"

/** How long one window of the run is, in seconds: the smallest step the timeline takes. */
const WINDOW_S = 0.1

/** An event of one kind at a moment, about the terminal a number names. */
function event(kind: PlaybackEventMarkerJson["kind"], simTimeS: number, node = 1): PlaybackEventMarkerJson {
  return { sim_time_s: simTimeS, kind, node_id: `ue-${String(node).padStart(3, "0")}`, label: "" }
}

describe("the stretches of a run over which each kind of event happens", () => {
  it("are none for a run that marks no event", () => {
    expect(eventStretches([], 60, WINDOW_S)).toEqual([])
  })

  it("hold one event each while the events of a kind stand far apart", () => {
    const stretches = eventStretches([event("handover", 12), event("handover", 30), event("fault", 20)], 60, WINDOW_S)

    expect(stretches).toEqual([
      { kind: "handover", fromS: 12, toS: 12, count: 1 },
      { kind: "fault", fromS: 20, toS: 20, count: 1 },
      { kind: "handover", fromS: 30, toS: 30, count: 1 },
    ])
  })

  it("run from the first event to the last while one follows another within a window", () => {
    // A path is blocked window after window for four seconds: forty events, one stretch.
    const blocked = Array.from({ length: 40 }, (_, index) => event("occlusion", 10 + index / 10, 5))

    expect(eventStretches(blocked, 60, WINDOW_S)).toEqual([{ kind: "occlusion", fromS: 10, toS: 10 + 39 / 10, count: 40 }])
  })

  it("keep the kinds apart, though their events fall at one moment", () => {
    const stretches = eventStretches([event("interference", 15), event("fault", 15), event("occlusion", 15, 2)], 60, WINDOW_S)

    expect(stretches.map((stretch) => [stretch.kind, stretch.count])).toEqual([
      ["occlusion", 1],
      ["interference", 1],
      ["fault", 1],
    ])
  })

  it("lie inside the run and in the order they happen, whatever order the run lists them in", () => {
    const stretches = eventStretches([event("fault", 70), event("handover", 12.05), event("occlusion", -1)], 60, WINDOW_S)

    expect(stretches).toEqual([
      { kind: "occlusion", fromS: 0, toS: 0, count: 1 },
      { kind: "handover", fromS: 12.05, toS: 12.05, count: 1 },
      { kind: "fault", fromS: 60, toS: 60, count: 1 },
    ])
  })

  it("are kept to a number a rail can hold, however many events a run marks, and no event is lost", () => {
    // Sixty bursts of three control decisions, a tenth of a second apart inside a burst, with the
    // bursts alternately a whole second and three tenths of a second apart. Sixty stretches is
    // more than a rail should draw; with the bursts joined in pairs — all but the first and the
    // last, which stand a whole second from their neighbours — there are thirty-one.
    const moments = [0]
    for (let index = 1; index < 180; index += 1) {
      const firstOfBurst = index % 3 === 0
      const secondBefore = Math.floor(index / 3) % 2 === 1
      moments.push((moments.at(-1) ?? 0) + (firstOfBurst ? (secondBefore ? 1.0 : 0.3) : 0.1))
    }
    const decisions = moments.map((moment) => event("control_decision", moment))

    const stretches = eventStretches(decisions, 60, WINDOW_S)

    expect(stretches).toHaveLength(31)
    expect(stretches[0]?.count).toBe(3)
    expect(stretches.at(-1)?.count).toBe(3)
    expect(stretches.slice(1, -1).every((stretch) => stretch.kind === "control_decision" && stretch.count === 6)).toBe(true)
    // From the first decision to the last, one after another with nothing left out between them.
    expect(stretches[0]?.fromS).toBe(0)
    expect(stretches.at(-1)?.toS).toBeCloseTo(moments.at(-1) ?? -1, 9)
    expect(stretches.reduce((sum, stretch) => sum + stretch.count, 0)).toBe(180)
    for (let index = 1; index < stretches.length; index += 1) {
      const before = stretches[index - 1]
      const after = stretches[index]
      expect(before?.toS).toBeLessThanOrEqual(after?.fromS ?? 0)
    }
  })

  it("are still kept to that number where the run is said to have no windows", () => {
    const decisions = Array.from({ length: 100 }, (_, index) => event("control_decision", index))

    const stretches = eventStretches(decisions, 100, 0)

    expect(stretches.length).toBeLessThanOrEqual(EVENT_STRETCH_LIMIT)
    expect(stretches.reduce((sum, stretch) => sum + stretch.count, 0)).toBe(100)
  })
})

describe("the anchors a person jumps from", () => {
  it("are none for a run that marks no event", () => {
    expect(eventAnchors([], 16)).toEqual({ anchors: [], total: 0 })
  })

  it("are every event, in the order they happen, while the run marks few", () => {
    const events = [event("fault", 20), event("handover", 12), event("occlusion", 15)]

    const { anchors, total } = eventAnchors(events, 16)

    expect(anchors.map((anchor) => anchor.sim_time_s)).toEqual([12, 15, 20])
    // The very event the run marks — its node and what is said of it come with it — and not a copy.
    expect(anchors[0]).toBe(events[1])
    expect(total).toBe(3)
  })

  it("are one where a kind is marked more than once at one moment", () => {
    // Four paths are blocked at the same instant: one anchor takes the playhead there.
    const blocked = [1, 2, 3, 4].map((node) => event("occlusion", 15, node))

    const { anchors, total } = eventAnchors(blocked, 16)

    expect(anchors).toHaveLength(1)
    expect(anchors[0]?.sim_time_s).toBe(15)
    expect(total).toBe(1)
  })

  it("keep to a number a bar can hold while the run marks many, with every kind among them and the rest counted", () => {
    const events = [
      ...Array.from({ length: 300 }, (_, index) => event("control_decision", index * 0.2)),
      ...Array.from({ length: 60 }, (_, index) => event("occlusion", index + 1)),
      ...Array.from({ length: 3 }, (_, index) => event("handover", 10 + index)),
      event("interference", 25),
      event("fault", 40),
    ]

    const { anchors, total } = eventAnchors(events, EVENT_ANCHOR_LIMIT)

    expect(total).toBe(365)
    expect(anchors).toHaveLength(EVENT_ANCHOR_LIMIT)
    expect(new Set(anchors.map((anchor) => anchor.kind))).toEqual(new Set(["handover", "occlusion", "interference", "fault", "control_decision"]))
    // In the order they happen, and none of them twice.
    const moments = anchors.map((anchor) => anchor.sim_time_s)
    expect(moments).toEqual([...moments].sort((first, second) => first - second))
    expect(new Set(anchors.map((anchor) => `${anchor.kind} at ${anchor.sim_time_s}`)).size).toBe(EVENT_ANCHOR_LIMIT)
  })

  it("give a kind marked many times anchors spread over the whole run, and a kind marked few times all of its events", () => {
    const decisions = Array.from({ length: 200 }, (_, index) => event("control_decision", index * 0.3))
    const handovers = [event("handover", 9), event("handover", 31), event("handover", 55)]

    const { anchors } = eventAnchors([...decisions, ...handovers], 8)

    expect(anchors.filter((anchor) => anchor.kind === "handover")).toEqual(handovers)
    const ofDecisions = anchors.filter((anchor) => anchor.kind === "control_decision").map((anchor) => anchor.sim_time_s)
    // The first decision and the last are both reached, and the ones between stand about as far apart.
    expect(ofDecisions[0]).toBe(0)
    expect(ofDecisions.at(-1)).toBeCloseTo(59.7, 9)
    for (let index = 1; index < ofDecisions.length; index += 1) {
      const gap = (ofDecisions[index] ?? 0) - (ofDecisions[index - 1] ?? 0)
      expect(gap).toBeGreaterThan(10)
    }
  })

  it("keep to the number asked of them, and list every event when that number leaves room", () => {
    const faults = Array.from({ length: 50 }, (_, index) => event("fault", index))

    expect(eventAnchors(faults, 10).anchors).toHaveLength(10)
    expect(eventAnchors(faults, 10).total).toBe(50)
    expect(eventAnchors(faults, 60).anchors).toHaveLength(50)
  })
})
