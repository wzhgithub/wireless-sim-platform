import { act, fireEvent, render, screen, within } from "@testing-library/react"
import { useMemo, useSyncExternalStore } from "react"
import type { ReactElement } from "react"
import { describe, expect, it, vi } from "vitest"
import { HANDOVER } from "../api/twinFixtures"
import { FrameStore } from "./frameStore"
import { PlaybackEngine, PLAYBACK_SPEEDS } from "./PlaybackEngine"
import { PlaybackBar } from "./PlaybackBar"
import type { PlaybackBarControls, PlaybackBarProps } from "./PlaybackBar"
import { PlaybackOverlay } from "./PlaybackOverlay"
import { memoryPlayback, settles, SMALL_RUN } from "./playbackFixtures"

// The tests play the run on frame by frame in a simulated browser while other work shares the
// machine: five seconds is not always enough.
vi.setConfig({ testTimeout: 15000 })

/** A playback of the small run, driven by hand: its clock is told the time by the test. */
async function playbackOf() {
  const store = new FrameStore(memoryPlayback(SMALL_RUN))
  await store.load()
  await settles()
  const engine = new PlaybackEngine(store)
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

    fireEvent.click(screen.getByRole("checkbox", { name: "循环播放" }))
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
})
