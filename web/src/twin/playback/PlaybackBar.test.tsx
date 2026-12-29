import { act, fireEvent, render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useMemo, useSyncExternalStore } from "react"
import type { ReactElement } from "react"
import { describe, expect, it, vi } from "vitest"
import type { Mock } from "vitest"
import { HANDOVER, playbackEventsFixture, playbackMetaFixture } from "../api/twinFixtures"
import type { PlaybackEventMarkerJson } from "../api/types"
import { FrameStore } from "./frameStore"
import { EVENT_ANCHOR_LIMIT, EVENT_STRETCH_LIMIT } from "./eventRail"
import { PlaybackEngine, PLAYBACK_SPEEDS } from "./PlaybackEngine"
import { PlaybackBar } from "./PlaybackBar"
import type { PlaybackBarControls, PlaybackBarProps } from "./PlaybackBar"
import { PlaybackOverlay } from "./PlaybackOverlay"
import { memoryPlayback, settles, SMALL_RUN } from "./playbackFixtures"

// The tests play the run on frame by frame in a simulated browser while other work shares the
// machine: five seconds is not always enough.
vi.setConfig({ testTimeout: 15000 })

/** A playback of the small run, driven by hand: its clock is told the time by the test, so it is not started by itself. */
async function playbackOf() {
  const store = new FrameStore(memoryPlayback(SMALL_RUN))
  await store.load()
  await settles()
  const engine = new PlaybackEngine(store, null, { autoplay: false })
  return engine
}

/** The bar bound to an engine the way a page binds it: shown its state, working its controls. */
function Bound({ engine, estimating, onOpenDetail }: { readonly engine: PlaybackEngine } & Pick<PlaybackBarProps, "estimating" | "onOpenDetail">): ReactElement {
  const state = useSyncExternalStore(engine.subscribe, engine.snapshot, engine.snapshot)
  const controls = useMemo<PlaybackBarControls>(
    () => ({
      ...state,
      play: () => engine.play(),
      pause: () => engine.pause(),
      setSpeed: (speed) => engine.setSpeed(speed),
      setLoop: (loop) => engine.setLoop(loop),
      seek: (timeS) => engine.seek(timeS),
      seekToEvent: (event) => engine.seekToEvent(event),
      restart: () => engine.restart(),
      stepWindow: (delta) => engine.stepWindow(delta),
      stepSlot: (delta) => engine.stepSlot(delta),
    }),
    [engine, state],
  )
  return (
    <>
      <PlaybackBar controls={controls} estimating={estimating} onOpenDetail={onOpenDetail} />
      <PlaybackOverlay controls={controls} estimating={estimating} />
    </>
  )
}

async function renderBar(overrides: Pick<PlaybackBarProps, "estimating" | "onOpenDetail"> = {}): Promise<PlaybackEngine> {
  const engine = await playbackOf()
  const view = render(<Bound engine={engine} {...overrides} />)
  return Object.assign(engine, view)
}

/** Lets the engine run on for `seconds` of wall-clock time. */
function runFor(engine: PlaybackEngine, seconds: number): void {
  let passed = 0
  while (passed < seconds - 1e-9) {
    passed = Math.min(seconds, passed + 0.05)
    act(() => engine.tick(passed * 1000))
  }
}

describe("the bar that works the playback", () => {
  it("plays and pauses, and steps one window on and back", async () => {
    const engine = await renderBar()

    fireEvent.click(screen.getByRole("button", { name: "播放" }))
    act(() => engine.tick(0))
    runFor(engine, 1)
    expect(engine.snapshot().playing).toBe(true)
    expect(engine.snapshot().simTimeS).toBeCloseTo(1, 1)

    fireEvent.click(screen.getByRole("button", { name: "暂停" }))
    expect(engine.snapshot().playing).toBe(false)

    fireEvent.click(screen.getByRole("button", { name: "下一窗口" }))
    expect(engine.snapshot().frameIndex).toBe(11)
    fireEvent.click(screen.getByRole("button", { name: "上一窗口" }))
    expect(engine.snapshot().frameIndex).toBe(10)
  })

  it("plays at any speed from a quarter to fifteen times the speed the run was made at", async () => {
    await renderBar()

    const select = screen.getByRole("combobox", { name: "仿真速度" })
    expect(within(select).getAllByRole("option").map((option) => option.getAttribute("value")).map(Number)).toEqual([...PLAYBACK_SPEEDS])

    fireEvent.change(select, { target: { value: "15" } })
    expect((screen.getByRole("option", { name: "15×" }) as HTMLOptionElement).selected).toBe(true)
  })

  it("goes back to the first window, and starts over by itself at the end when set to loop", async () => {
    const engine = await renderBar()

    act(() => engine.seek(30))
    fireEvent.click(screen.getByRole("button", { name: "回到开头" }))
    expect(engine.snapshot().simTimeS).toBe(0)

    // A playback starts over by itself unless the person says otherwise: the box starts ticked,
    // a press takes that back, and another puts it once more.
    const loop = screen.getByRole("checkbox", { name: "循环播放" }) as HTMLInputElement
    expect(loop.checked).toBe(true)

    fireEvent.click(loop)
    expect(engine.snapshot().loop).toBe(false)

    fireEvent.click(loop)
    expect(loop.checked).toBe(true)
    expect(engine.snapshot().loop).toBe(true)
  })

  it("reads the run's own time, and how long the run is", async () => {
    const engine = await renderBar()
    act(() => engine.seek(12.3))

    expect(screen.getByRole("status", { name: "虚拟时钟" }).textContent).toContain("00:12.3")
    expect(screen.getByRole("status", { name: "虚拟时钟" }).textContent).toContain("01:00.0")
  })

  it("seeks along the timeline as it is dragged, and jumps to an event when its marker is clicked", async () => {
    const engine = await renderBar()

    const timeline = screen.getByRole("slider", { name: "时间轴" })
    fireEvent.change(timeline, { target: { value: "23.4" } })
    expect(engine.snapshot().simTimeS).toBeCloseTo(23.4, 6)
    await settles()

    fireEvent.click(screen.getByRole("button", { name: /遮挡 00:15\.0/ }))
    expect(engine.snapshot().simTimeS).toBe(15)
    expect(engine.snapshot().frameIndex).toBe(150)
  })

  it("marks every kind of event the run's timeline holds", async () => {
    await renderBar()
    const markers = within(screen.getByRole("group", { name: "事件标记" })).getAllByRole("button")
    expect(markers.map((marker) => marker.getAttribute("data-event-kind"))).toEqual([
      "handover",
      "occlusion",
      "interference",
      "fault",
      "control_decision",
    ])
  })

  it("steps one slot of a millisecond through a node's detail once one is open, and says which slot", async () => {
    const engine = await renderBar()
    act(() => {
      engine.selectNode("ue-002")
      engine.seek(12)
    })
    act(() => engine.openDetail())
    await settles()

    fireEvent.click(screen.getByRole("button", { name: "下一时隙（1 ms）" }))
    fireEvent.click(screen.getByRole("button", { name: "下一时隙（1 ms）" }))
    expect(engine.snapshot().slotIndex).toBe(2)
    expect(screen.getByRole("status", { name: "时隙" }).textContent).toContain("12.002")

    fireEvent.click(screen.getByRole("button", { name: "上一时隙（1 ms）" }))
    expect(engine.snapshot().slotIndex).toBe(1)
  })

  it("offers no slot to step while no node's detail is open", async () => {
    await renderBar()

    expect((screen.getByRole("button", { name: "下一时隙（1 ms）" }) as HTMLButtonElement).disabled).toBe(true)
  })

  it("reads out the keys that work it", async () => {
    await renderBar()
    const hint = screen.getByRole("note", { name: "操作提示" })

    expect(hint.textContent).toContain("空格")
    expect(hint.textContent).toContain("Esc")
    expect(hint.textContent).toContain("←")
    expect(hint.textContent).toContain("1–4")
  })
})

describe("what covers the view while it waits", () => {
  it("says the windows are loading while they are, and lets the view show when they have arrived", async () => {
    const engine = await playbackOf()
    const view = render(<Bound engine={engine} />)
    act(() => engine.seek(41))
    expect(screen.getByRole("status", { name: "加载状态" }).textContent).toContain("加载中")
    await settles()
    expect(screen.queryByRole("status", { name: "加载状态" })).toBeNull()
    view.unmount()
  })

  it("says a number is an estimate and the engine is recomputing, while that is so", async () => {
    const engine = await playbackOf()
    const view = render(<Bound engine={engine} estimating />)
    const overlay = screen.getByRole("status", { name: "加载状态" })

    expect(overlay.textContent).toContain("估算中")
    expect(overlay.textContent).toContain("精确重算")
    view.unmount()
  })

  it("tells the page when a detail is asked for from the bar", async () => {
    const onOpenDetail = vi.fn()
    const engine = await playbackOf()
    act(() => engine.selectNode("ue-002"))
    const view = render(<Bound engine={engine} onOpenDetail={onOpenDetail} />)

    fireEvent.click(screen.getByRole("button", { name: "打开逐时隙明细" }))
    expect(onOpenDetail).toHaveBeenCalledTimes(1)
    view.unmount()
  })

  it("jumps to the window a handover is in when the feed is asked to", async () => {
    const engine = await renderBar()

    act(() => engine.seekToEvent({ sim_time_s: HANDOVER.windowIndex / 10, kind: "handover", node_id: HANDOVER.terminal, label: "" }))
    await settles()

    expect(engine.snapshot().frame?.window_index).toBe(HANDOVER.windowIndex)
    expect(engine.snapshot().frame?.handovers[0]?.node_id).toBe(HANDOVER.terminal)
  })

  it("follows an anchor to the very event it names, through the playback the bar is bound to", async () => {
    const engine = await renderBar()
    const handover = engine.snapshot().meta?.events[0]

    fireEvent.click(screen.getByRole("button", { name: /小区切换 00:10\.0/ }))

    expect(handover?.kind).toBe("handover")
    expect(engine.snapshot().simTimeS).toBe(handover?.sim_time_s)
    await settles()
    expect(engine.snapshot().frame?.window_index).toBe(100)
    expect(engine.snapshot().buffering).toBe(false)
  })
})

/** The bar's controls as a page holds them for a run that marks `events`: each tells when it is asked of. */
function controlsOf(events: readonly PlaybackEventMarkerJson[], seekToEvent?: Mock<(event: PlaybackEventMarkerJson | null) => void>): PlaybackBarControls {
  return {
    status: "ready",
    playing: false,
    buffering: false,
    speed: 1,
    loop: true,
    simTimeS: 0,
    durationS: 60,
    windowS: 0.1,
    meta: { ...playbackMetaFixture(SMALL_RUN), events },
    detail: null,
    slotIndex: 0,
    slotTimeS: 0,
    play: vi.fn(),
    pause: vi.fn(),
    setSpeed: vi.fn(),
    setLoop: vi.fn(),
    seek: vi.fn(),
    ...(seekToEvent === undefined ? {} : { seekToEvent }),
    restart: vi.fn(),
    stepWindow: vi.fn(),
    stepSlot: vi.fn(),
  }
}

/** The anchors the bar offers: one button for each event of the run it lists. */
const anchors = (): HTMLButtonElement[] =>
  within(screen.getByRole("group", { name: "事件标记" })).getAllByRole("button") as HTMLButtonElement[]

describe("the anchors the bar offers to the events of a run", () => {
  const [handover, occlusion, interference, fault] = playbackEventsFixture()

  it("are one each for a handover, a blockage, a jammer and a fault, and one takes the playhead to the very event it marks", () => {
    const seekToEvent = vi.fn<(event: PlaybackEventMarkerJson | null) => void>()
    render(<PlaybackBar controls={controlsOf(playbackEventsFixture(), seekToEvent)} />)

    fireEvent.click(screen.getByRole("button", { name: /干扰 00:20\.0/ }))

    expect([handover?.kind, occlusion?.kind, interference?.kind, fault?.kind]).toEqual(["handover", "occlusion", "interference", "fault"])
    expect(seekToEvent).toHaveBeenCalledTimes(1)
    expect(seekToEvent).toHaveBeenCalledWith(interference)
    expect(interference?.sim_time_s).toBe(20)
  })

  it("read as the kind and the moment, and are named besides for the node and what the run says of them", () => {
    render(<PlaybackBar controls={controlsOf(playbackEventsFixture())} />)

    expect(anchors().map((anchor) => anchor.textContent)).toEqual([
      "小区切换 00:10.0",
      "遮挡 00:15.0",
      "干扰 00:20.0",
      "故障 00:25.0",
      "控制决策 00:30.0",
    ])
    expect(anchors().map((anchor) => anchor.getAttribute("aria-label"))).toEqual([
      "小区切换 00:10.0 ue-001 ue-002 → gnb-02",
      "遮挡 00:15.0 ue-002",
      "干扰 00:20.0 ue-003",
      "故障 00:25.0 gnb-01",
      "控制决策 00:30.0 ue-005",
    ])
  })

  it("take the playhead to the anchor's moment alone where the playback gives no more than that", () => {
    const controls = controlsOf(playbackEventsFixture())
    render(<PlaybackBar controls={controls} />)

    fireEvent.click(screen.getByRole("button", { name: /故障 00:25\.0/ }))

    expect(controls.seek).toHaveBeenCalledWith(25)
  })

  it("are worked by the keyboard as by the pointer", async () => {
    const seekToEvent = vi.fn<(event: PlaybackEventMarkerJson | null) => void>()
    render(<PlaybackBar controls={controlsOf(playbackEventsFixture(), seekToEvent)} />)
    const user = userEvent.setup()

    screen.getByRole("button", { name: /遮挡 00:15\.0/ }).focus()
    await user.keyboard("{Enter}")
    await user.keyboard(" ")

    expect(seekToEvent).toHaveBeenCalledTimes(2)
    expect(seekToEvent).toHaveBeenNthCalledWith(1, occlusion)
    expect(seekToEvent).toHaveBeenNthCalledWith(2, occlusion)
  })

  it("are none for a run that marks no event, and the timeline is still there to be dragged", () => {
    render(<PlaybackBar controls={controlsOf([])} />)

    expect(screen.queryByRole("group", { name: "事件标记" })).toBeNull()
    expect(document.querySelector("[data-event-from-s]")).toBeNull()
    expect(screen.getByRole("slider", { name: "时间轴" })).toBeDefined()
  })

  it("are kept to a number the bar can hold for a run that marks many, and the rest are counted", () => {
    // A policy that decides twice a second for a minute: more than a bar has room for.
    const many = Array.from({ length: 120 }, (_, index) => ({ sim_time_s: index / 2, kind: "control_decision" as const, node_id: null, label: `policy-${index}` }))
    render(<PlaybackBar controls={controlsOf(many)} />)

    const offered = anchors()
    expect(offered).toHaveLength(EVENT_ANCHOR_LIMIT)
    expect(offered.at(-1)?.textContent).toContain("00:59.5")
    expect(screen.getByRole("group", { name: "事件标记" }).textContent).toContain(`其余 ${120 - EVENT_ANCHOR_LIMIT} 个`)
  })
})

describe("the rail the bar draws under its timeline", () => {
  it("shades a blockage on it from its first moment to its last", () => {
    // A path is blocked for half a second, and marked at every window of it.
    const blocked = Array.from({ length: 6 }, (_, index) => ({ sim_time_s: 10 + index / 10, kind: "occlusion" as const, node_id: "ue-005", label: "bldg-b" }))
    render(<PlaybackBar controls={controlsOf(blocked)} />)

    const shades = [...document.querySelectorAll("[data-event-from-s]")]
    expect(shades).toHaveLength(1)
    expect(shades[0]?.getAttribute("data-event-kind")).toBe("occlusion")
    expect(Number(shades[0]?.getAttribute("data-event-from-s"))).toBeCloseTo(10, 9)
    expect(Number(shades[0]?.getAttribute("data-event-to-s"))).toBeCloseTo(10.5, 9)
  })

  it("shades every kind the run marks on it, and of no kind more than the rail can hold", () => {
    const kinds = ["handover", "occlusion", "interference", "fault", "control_decision"] as const
    // An event of every kind at each of six hundred windows: six hundred marks on the rail at the most.
    const crowded = Array.from({ length: 600 }, (_, index) => ({ sim_time_s: index / 10, kind: kinds[index % kinds.length] ?? "fault", node_id: null, label: "" }))
    render(<PlaybackBar controls={controlsOf(crowded)} />)

    const shades = [...document.querySelectorAll("[data-event-from-s]")]
    expect(new Set(shades.map((shade) => shade.getAttribute("data-event-kind")))).toEqual(new Set(kinds))
    for (const kind of kinds) {
      expect(shades.filter((shade) => shade.getAttribute("data-event-kind") === kind).length).toBeLessThanOrEqual(EVENT_STRETCH_LIMIT)
    }
  })
})
