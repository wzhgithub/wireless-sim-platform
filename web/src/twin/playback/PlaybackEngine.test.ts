import { afterEach, describe, expect, it, vi } from "vitest"
import { HANDOVER, playbackFramesPageFixture, playbackMetaFixture, terminalId } from "../api/twinFixtures"
import { GatewayError } from "../../api/gatewayClient"
import type { PlaybackDetailResponseJson } from "../api/types"
import { FrameStore } from "./frameStore"
import { motionPreferred } from "./playbackFixtures"
import { PlaybackEngine, PLAYBACK_SPEEDS, prefersReducedMotion } from "./PlaybackEngine"
import type { FrameStoreSources } from "./frameStore"
import type { FrameScheduler, PlaybackOptions } from "./PlaybackEngine"

const shape = { stationCount: 2, terminalCount: 4 }

/**
 * A run whose pages answer at once, are held from `holdFrom` on, or are refused from `refuseFrom`
 * on: the first `refuseTimes` times such a page is asked for, or every time when that is not given.
 */
function runOf(options: { readonly holdFrom?: number; readonly refuseFrom?: number; readonly refuseTimes?: number } = {}) {
  const pagesAsked: number[] = []
  const detailsAsked: [number, string][] = []
  const waiting: (() => void)[] = []
  const sources: FrameStoreSources = {
    meta: async () => playbackMetaFixture(shape),
    page: async (fromIdx, limit) => {
      pagesAsked.push(fromIdx)
      const refused = options.refuseFrom !== undefined && fromIdx >= options.refuseFrom
      if (refused && pagesAsked.filter((asked) => asked === fromIdx).length <= (options.refuseTimes ?? Infinity)) {
        throw new GatewayError(503, "ENGINE_UNAVAILABLE", "the gateway cannot serve this page now", {})
      }
      if (options.holdFrom !== undefined && fromIdx >= options.holdFrom) {
        await new Promise<void>((resolve) => waiting.push(resolve))
      }
      return playbackFramesPageFixture(fromIdx, limit, shape)
    },
    detail: async (windowIdx, nodeId): Promise<PlaybackDetailResponseJson> => {
      detailsAsked.push([windowIdx, nodeId])
      return { run_id: "run-1", window_idx: windowIdx, node_id: nodeId, prb_allocations: [], packets: [] }
    },
  }
  return { sources, pagesAsked, detailsAsked, release: () => waiting.splice(0).forEach((resolve) => resolve()) }
}

const settles = async (times = 8): Promise<void> => {
  for (let tick = 0; tick < times; tick += 1) {
    await Promise.resolve()
  }
}

/**
 * A playback made over a run that has been read already, and that waits to be asked before it
 * plays: these cases are about what a person asks of it. How it starts by itself is the matter
 * of `opening` below.
 */
async function started(
  options: { readonly holdFrom?: number; readonly refuseFrom?: number; readonly refuseTimes?: number } = {},
  scheduler: FrameScheduler | null = null,
  engineOptions: PlaybackOptions = { autoplay: false },
) {
  const run = runOf(options)
  const store = new FrameStore(run.sources)
  await store.load()
  await settles()
  const engine = new PlaybackEngine(store, scheduler, engineOptions)
  await settles()
  return { engine, store, ...run }
}

/** A playback made over a run that has not been read yet, as a page makes it: the run is read when `load` is asked for. */
function opening(engineOptions: PlaybackOptions = {}, scheduler: FrameScheduler | null = null) {
  const run = runOf()
  const store = new FrameStore(run.sources)
  const engine = new PlaybackEngine(store, scheduler, engineOptions)
  return { engine, store, ...run, load: () => store.load() }
}

// Each case leaves the simulated browser as it found it: a person who has not asked for less motion.
afterEach(() => motionPreferred(false))

/** A scheduler that keeps every frame asked for until the test gives the time, as a browser's would. */
function heldFrames() {
  let nextId = 0
  const asked = new Map<number, (nowMs: number) => void>()
  const scheduler: FrameScheduler = {
    request: (callback) => {
      nextId += 1
      const id = nextId
      asked.set(id, callback)
      return () => {
        asked.delete(id)
      }
    },
  }
  /** Takes back the frame asked for first without giving it the time. */
  const take = (): ((nowMs: number) => void) | undefined => {
    const first = asked.entries().next().value as [number, (nowMs: number) => void] | undefined
    if (first === undefined) {
      return undefined
    }
    asked.delete(first[0])
    return first[1]
  }
  return {
    scheduler,
    /** How many frames are asked for and not yet given. */
    outstanding: (): number => asked.size,
    /** Gives the time to the frame asked for first, as a browser does when it draws. */
    give: (nowMs: number): void => {
      take()?.(nowMs)
    },
    take,
  }
}

/** Lets the engine run on for exactly `seconds` of wall-clock time, a frame at a time. */
function runFor(engine: PlaybackEngine, seconds: number): void {
  let passed = 0
  while (passed < seconds - 1e-9) {
    passed = Math.min(seconds, passed + 0.05)
    engine.tick(passed * 1000)
  }
}

describe("playing a run back", () => {
  it("starts at the first window with the run's shape and its first page of frames", async () => {
    const { engine, pagesAsked } = await started()

    expect(engine.snapshot().status).toBe("ready")
    expect(engine.snapshot().meta?.frame_count).toBe(600)
    expect(engine.snapshot().frameIndex).toBe(0)
    expect(engine.snapshot().simTimeS).toBe(0)
    expect(engine.snapshot().playing).toBe(false)
    // Six hundred windows, and one page of fifty was read for them.
    expect(pagesAsked).toEqual([0])
  })

  it("advances the virtual clock with the wall clock when it plays, and not when it is paused", async () => {
    const { engine } = await started()

    engine.play()
    engine.tick(0)
    runFor(engine, 2)
    expect(engine.snapshot().simTimeS).toBeCloseTo(2, 1)
    expect(engine.snapshot().frameIndex).toBeCloseTo(20, -1)
    expect(engine.snapshot().frame?.window_index).toBe(engine.snapshot().frameIndex)

    engine.pause()
    const held = engine.snapshot().simTimeS
    runFor(engine, 3)
    expect(engine.snapshot().simTimeS).toBe(held)
    expect(engine.snapshot().playing).toBe(false)
  })

  it.each(PLAYBACK_SPEEDS)("plays at %s times the speed a run was made at", async (speed) => {
    const { engine } = await started()

    engine.setSpeed(speed)
    engine.play()
    engine.tick(0)

    // As much wall-clock time as it takes for one second of the run to pass at this speed.
    runFor(engine, 1 / speed)

    expect(engine.snapshot().simTimeS).toBeCloseTo(1, 2)
  })

  it("stops at the end of the run when it is set not to start over, and starts over from there when asked to play again", async () => {
    const { engine } = await started()

    // A playback starts over by itself unless said otherwise.
    engine.setLoop(false)
    engine.seek(59.5)
    await settles()
    engine.play()
    engine.tick(0)
    runFor(engine, 1.5)

    expect(engine.snapshot().simTimeS).toBe(60)
    expect(engine.snapshot().ended).toBe(true)
    expect(engine.snapshot().playing).toBe(false)

    engine.play()
    expect(engine.snapshot().simTimeS).toBe(0)
    expect(engine.snapshot().ended).toBe(false)
  })

  it("starts over by itself at the end, and goes on playing", async () => {
    const { engine } = await started()

    engine.seek(59.5)
    await settles()
    engine.play()
    engine.tick(0)
    runFor(engine, 1.5)

    expect(engine.snapshot().playing).toBe(true)
    expect(engine.snapshot().simTimeS).toBeGreaterThan(0)
    expect(engine.snapshot().simTimeS).toBeLessThan(2)
    expect(engine.snapshot().ended).toBe(false)
  })

  it("goes back to the first window when restarted", async () => {
    const { engine } = await started()

    engine.seek(30)
    engine.restart()

    expect(engine.snapshot().simTimeS).toBe(0)
    expect(engine.snapshot().frameIndex).toBe(0)
  })

  it("steps one window at a time, and stays paused while it does", async () => {
    const { engine } = await started()

    engine.stepWindow(1)
    engine.stepWindow(1)
    engine.stepWindow(1)
    expect(engine.snapshot().frameIndex).toBe(3)
    expect(engine.snapshot().simTimeS).toBeCloseTo(0.3, 9)

    engine.stepWindow(-1)
    expect(engine.snapshot().frameIndex).toBe(2)
    expect(engine.snapshot().playing).toBe(false)

    // It does not step outside the run.
    engine.seek(0)
    engine.stepWindow(-1)
    expect(engine.snapshot().frameIndex).toBe(0)
  })

  it("seeks to a moment of the run, reading only the page that holds it", async () => {
    const { engine, pagesAsked } = await started()

    engine.seek(41.2)
    await settles()

    expect(engine.snapshot().frameIndex).toBe(412)
    expect(engine.snapshot().frame?.window_index).toBe(412)
    expect(pagesAsked).toEqual([0, 400])
  })

  it("shows the handover where it happens: the window it is in lists it", async () => {
    const { engine } = await started()

    engine.seek(12.05)
    await settles()

    expect(engine.snapshot().frame?.handovers.map((handover) => handover.node_id)).toEqual([HANDOVER.terminal])
  })

  it("holds at the end of what it has when the next window has not arrived, and goes on when it does", async () => {
    const { engine, release } = await started({ holdFrom: 50 })

    engine.setSpeed(15)
    engine.play()
    engine.tick(0)
    runFor(engine, 2)
    // The playhead reached the end of the first page and must wait for the next.
    expect(engine.snapshot().buffering).toBe(true)
    expect(engine.snapshot().simTimeS).toBeCloseTo(5, 6)

    release()
    await settles()
    expect(engine.snapshot().buffering).toBe(false)

    runFor(engine, 0.5)
    expect(engine.snapshot().simTimeS).toBeGreaterThan(5)
  })

  it("counts the windows it has read, so a page knows when there is more to draw", async () => {
    const { engine } = await started()
    expect(engine.snapshot().seriesRevision).toBe(0)

    engine.seek(30.05)
    await settles()

    expect(engine.snapshot().seriesRevision).toBeGreaterThan(0)
    // The lines of every window read, for the charts: the first fifty and the page that holds window 300.
    expect(engine.series().length).toBe(100)
    expect(engine.series().at(-1)?.index).toBe(349)
  })

  it("tells those listening each time what it shows changes", async () => {
    const { engine } = await started()
    const shown: number[] = []
    engine.subscribe(() => shown.push(engine.snapshot().frameIndex))

    engine.stepWindow(1)
    engine.stepWindow(1)

    expect(shown.at(-1)).toBe(2)
  })
})

describe("one node's detail in one window", () => {
  it("is read only when a person drills into the node, and once for that window", async () => {
    const { engine, detailsAsked } = await started()
    engine.selectNode(terminalId(2))

    engine.seek(12)
    expect(detailsAsked).toEqual([])

    engine.openDetail()
    engine.openDetail()
    await settles()

    expect(detailsAsked).toEqual([[120, terminalId(2)]])
    expect(engine.snapshot().detail?.node_id).toBe(terminalId(2))
    expect(engine.snapshot().detailLoading).toBe(false)
  })

  it("steps through the window slot by slot — a millisecond at a time — and into the window after it", async () => {
    const { engine, detailsAsked } = await started()
    engine.selectNode(terminalId(1))
    engine.seek(12)
    engine.openDetail()
    await settles()

    expect(engine.snapshot().slotIndex).toBe(0)
    engine.stepSlot(1)
    engine.stepSlot(1)
    expect(engine.snapshot().slotIndex).toBe(2)
    expect(engine.snapshot().slotTimeS).toBeCloseTo(12.002, 9)
    // Stepping inside a window reads nothing more.
    expect(detailsAsked).toHaveLength(1)

    // The window has 100 slots of a millisecond; past its last one is the next window.
    for (let step = 0; step < 98; step += 1) {
      engine.stepSlot(1)
    }
    expect(engine.snapshot().frameIndex).toBe(121)
    expect(engine.snapshot().slotIndex).toBe(0)
    await settles()
    expect(detailsAsked).toEqual([[120, terminalId(1)], [121, terminalId(1)]])

    engine.stepSlot(-1)
    expect(engine.snapshot().frameIndex).toBe(120)
    expect(engine.snapshot().slotIndex).toBe(99)
  })

  it("is dropped when another node is chosen, and nothing is read while no node is", async () => {
    const { engine, detailsAsked } = await started()
    engine.selectNode(terminalId(1))
    engine.seek(12)
    engine.openDetail()
    await settles()

    engine.selectNode(terminalId(3))
    expect(engine.snapshot().detail).toBeNull()

    engine.selectNode(null)
    engine.openDetail()
    await settles()
    expect(detailsAsked).toEqual([[120, terminalId(1)]])
  })
})

describe("asking for the time only while the playhead moves", () => {
  it("has one frame asked for while it plays, and none once it is paused", async () => {
    const frames = heldFrames()
    const { engine } = await started({}, frames.scheduler)

    expect(frames.outstanding()).toBe(0)
    engine.play()
    expect(frames.outstanding()).toBe(1)
    frames.give(0)
    expect(frames.outstanding()).toBe(1)

    engine.pause()

    // Pausing takes back the frame that was asked for, and no other takes its place.
    expect(frames.outstanding()).toBe(0)
  })

  it("asks for nothing more once the run has ended by itself", async () => {
    const frames = heldFrames()
    const { engine } = await started({}, frames.scheduler)
    engine.setLoop(false)
    engine.seek(59.5)
    await settles()
    engine.play()
    for (let passed = 0; passed < 30; passed += 1) {
      frames.give(passed * 50)
    }

    expect(engine.snapshot().ended).toBe(true)
    expect(engine.snapshot().playing).toBe(false)
    expect(frames.outstanding()).toBe(0)
  })

  it("asks for nothing more when the page pauses the playback as it is told of a change", async () => {
    const frames = heldFrames()
    const { engine } = await started({}, frames.scheduler)
    engine.subscribe(() => engine.pause())
    engine.play()

    frames.give(0)

    expect(engine.snapshot().playing).toBe(false)
    expect(frames.outstanding()).toBe(0)
  })

  it("asks for nothing more once it has been let go, whatever becomes of the frame it had asked for", async () => {
    const frames = heldFrames()
    const { engine } = await started({}, frames.scheduler)
    engine.play()
    // The frame asked for is taken back, and its time arrives only after the playback was let go.
    const askedFor = frames.take()
    engine.dispose()
    askedFor?.(1000)

    expect(engine.snapshot().playing).toBe(false)
    expect(frames.outstanding()).toBe(0)
  })

  it("is told the time again when the run is played after being started again", async () => {
    const frames = heldFrames()
    const { engine, store } = await started({}, frames.scheduler)
    engine.play()
    engine.dispose()
    // The page was mounted again over the same playback, as a browser in development does.
    await store.load()
    await settles()
    engine.play()

    expect(frames.outstanding()).toBe(1)
    frames.give(0)
    frames.give(500)
    expect(engine.snapshot().simTimeS).toBeCloseTo(0.5, 5)
  })
})

describe("a page of the run that cannot be read after earlier pages were", () => {
  it("is said of at once, instead of the playhead waiting for a window that will not come", async () => {
    const { engine } = await started({ refuseFrom: 50 })

    engine.seek(7.3)
    await settles()

    expect(engine.snapshot().buffering).toBe(false)
    expect(engine.snapshot().error).toBeInstanceOf(GatewayError)
    expect((engine.snapshot().error as GatewayError).status).toBe(503)
    expect(engine.snapshot().frame?.window_index).toBe(49)
    // The clock rests where the last frame it holds ends, not where it was asked to go.
    expect(engine.snapshot().simTimeS).toBeCloseTo(5, 6)
    expect(engine.snapshot().status).toBe("ready")
  })

  it("is asked for again when a person tries once more, and the playhead goes on to it", async () => {
    const { engine, pagesAsked } = await started({ refuseFrom: 50, refuseTimes: 1 })

    engine.seek(7.3)
    await settles()
    expect(engine.snapshot().error).not.toBeNull()

    engine.retryPage()
    await settles()

    expect(engine.snapshot().error).toBeNull()
    expect(engine.snapshot().buffering).toBe(false)
    expect(engine.snapshot().frame?.window_index).toBe(73)
    expect(pagesAsked.filter((asked) => asked === 50)).toHaveLength(2)
  })

  it("is asked for again when the page is retried the very moment the refusal is told of, and the playhead goes on", async () => {
    const { engine, pagesAsked } = await started({ refuseFrom: 50, refuseTimes: 1 })
    // A page that asks again as soon as it is told of the refusal, inside the telling itself.
    let retried = false
    engine.subscribe(() => {
      if (!retried && engine.snapshot().error !== null) {
        retried = true
        engine.retryPage()
      }
    })

    engine.seek(7.3)
    await settles()

    expect(retried).toBe(true)
    expect(pagesAsked.filter((asked) => asked === 50)).toHaveLength(2)
    expect(engine.snapshot().error).toBeNull()
    expect(engine.snapshot().buffering).toBe(false)
    expect(engine.snapshot().frame?.window_index).toBe(73)
  })

  it("stops the playhead with the error shown when it plays on into such a page, and carries it on after a retry", async () => {
    const frames = heldFrames()
    const { engine } = await started({ refuseFrom: 50, refuseTimes: 1 }, frames.scheduler)
    engine.setSpeed(15)
    engine.play()
    engine.tick(0)
    for (let passed = 1; passed <= 12; passed += 1) {
      engine.tick(passed * 50)
    }
    await settles()

    // The playhead rests at the moment the unreadable window starts, with the last frame it has.
    expect(engine.snapshot().simTimeS).toBeCloseTo(5, 6)
    expect(engine.snapshot().buffering).toBe(false)
    expect(engine.snapshot().error).toBeInstanceOf(GatewayError)
    // No frame is asked for while the playhead cannot move.
    expect(frames.outstanding()).toBe(0)

    engine.retryPage()
    await settles()
    frames.give(1000)
    for (let passed = 1; passed <= 4; passed += 1) {
      frames.give(1000 + passed * 50)
    }

    expect(engine.snapshot().error).toBeNull()
    expect(engine.snapshot().simTimeS).toBeGreaterThan(5)
  })
})

describe("starting over by itself at the end", () => {
  it("is how a playback is set when nothing says otherwise, and is set otherwise when made or when asked", async () => {
    expect((await started()).engine.snapshot().loop).toBe(true)

    const engine = (await started({}, null, { loop: false })).engine
    expect(engine.snapshot().loop).toBe(false)

    engine.setLoop(true)
    expect(engine.snapshot().loop).toBe(true)
  })

  it("carries the playhead on from the start of the run by as much as it went past the end", async () => {
    const { engine } = await started()

    engine.seek(59.75)
    await settles()
    engine.play()
    engine.tick(0)
    engine.tick(500)

    // A quarter of a second past the end of the run is a quarter of a second into it.
    expect(engine.snapshot().simTimeS).toBeCloseTo(0.25, 9)
    expect(engine.snapshot().frameIndex).toBe(2)
    expect(engine.snapshot().ended).toBe(false)
    expect(engine.snapshot().playing).toBe(true)
    await settles()
    expect(engine.snapshot().buffering).toBe(false)
    expect(engine.snapshot().frame?.window_index).toBe(2)
  })

  it("asks for the time for as long as it starts over, and for nothing once it is let go", async () => {
    const frames = heldFrames()
    const { engine } = await started({}, frames.scheduler)

    engine.setSpeed(15)
    engine.play()
    // A frame every fiftieth of a second, each given after the pages it asked for have arrived.
    for (let passed = 0; passed < 90; passed += 1) {
      frames.give(passed * 50)
      await settles()
    }

    // Eighty-nine frames at fifteen times the speed carry the playhead 66.75 seconds: past the
    // end of the run once. The run's first page, let go behind the playhead, is read again at
    // the turn, and the frame on which it comes back only sets the clock: 6 seconds into the run.
    expect(engine.snapshot().playing).toBe(true)
    expect(engine.snapshot().ended).toBe(false)
    expect(engine.snapshot().simTimeS).toBeCloseTo((88 * 0.75) % 60, 5)
    expect(engine.snapshot().buffering).toBe(false)
    expect(frames.outstanding()).toBe(1)

    engine.dispose()
    expect(frames.outstanding()).toBe(0)
  })
})

describe("playing by itself once the run is there", () => {
  it("plays as soon as the first frame of the run has arrived, and asks for the time", async () => {
    const frames = heldFrames()
    const { engine, load } = opening({}, frames.scheduler)
    expect(engine.snapshot().playing).toBe(false)
    expect(frames.outstanding()).toBe(0)

    await load()
    await settles()

    expect(engine.snapshot().frame?.window_index).toBe(0)
    expect(engine.snapshot().playing).toBe(true)
    expect(frames.outstanding()).toBe(1)
    frames.give(0)
    frames.give(500)
    expect(engine.snapshot().simTimeS).toBeCloseTo(0.5, 5)
  })

  it("plays when it is made over a run that has been read already", async () => {
    const run = runOf()
    const store = new FrameStore(run.sources)
    await store.load()
    const frames = heldFrames()

    const engine = new PlaybackEngine(store, frames.scheduler)

    expect(engine.snapshot().playing).toBe(true)
    // One tick carries half a second at the most, whatever time passed since the one before.
    frames.give(0)
    frames.give(500)
    frames.give(1000)
    expect(engine.snapshot().simTimeS).toBeCloseTo(1, 5)
  })

  it("is moving, and goes on only as it is told the time, where nothing schedules frames", async () => {
    const { engine, load } = opening()

    await load()
    await settles()

    expect(engine.snapshot().playing).toBe(true)
    expect(engine.snapshot().simTimeS).toBe(0)
    engine.tick(0)
    engine.tick(500)
    engine.tick(1000)
    expect(engine.snapshot().simTimeS).toBeCloseTo(1, 5)
  })

  it("does not play when the page says not to, and plays when asked", async () => {
    const frames = heldFrames()
    const { engine, load } = opening({ autoplay: false }, frames.scheduler)

    await load()
    await settles()

    expect(engine.snapshot().frame?.window_index).toBe(0)
    expect(engine.snapshot().playing).toBe(false)
    expect(frames.outstanding()).toBe(0)

    engine.play()
    expect(engine.snapshot().playing).toBe(true)
    expect(frames.outstanding()).toBe(1)
  })

  it("does not play while the run's first page cannot be read", async () => {
    const frames = heldFrames()
    const run = runOf({ refuseFrom: 0 })
    const store = new FrameStore(run.sources)
    const engine = new PlaybackEngine(store, frames.scheduler)

    await store.load()
    await settles()

    expect(engine.snapshot().status).toBe("failed")
    expect(engine.snapshot().error).toBeInstanceOf(GatewayError)
    expect(engine.snapshot().playing).toBe(false)
    expect(frames.outstanding()).toBe(0)
  })
})

describe("never playing by itself against the person or the page", () => {
  it("does not start again once the person has paused it, whatever arrives afterwards", async () => {
    const frames = heldFrames()
    const { engine, store, load } = opening({}, frames.scheduler)
    await load()
    await settles()
    expect(engine.snapshot().playing).toBe(true)

    engine.pause()
    // Another page of the run arrives, as it does while the playhead is near the end of one.
    store.ensureAround(60)
    await settles()
    expect(engine.snapshot().seriesRevision).toBeGreaterThan(0)

    expect(engine.snapshot().playing).toBe(false)
    expect(frames.outstanding()).toBe(0)
  })

  it("does not start when the person paused it before the run's first frame arrived", async () => {
    const frames = heldFrames()
    const { engine, load } = opening({}, frames.scheduler)

    engine.pause()
    await load()
    await settles()

    expect(engine.snapshot().frame?.window_index).toBe(0)
    expect(engine.snapshot().playing).toBe(false)
    expect(frames.outstanding()).toBe(0)

    // It is a paused playback like any other: it plays when asked.
    engine.play()
    expect(frames.outstanding()).toBe(1)
  })

  it("lets the page pause it as it is told of the run's first frame, and then stays paused", async () => {
    const frames = heldFrames()
    // The same run told of to a page that does not pause it plays, so the pause is what keeps this one still.
    const freer = opening({}, frames.scheduler)
    await freer.load()
    await settles()
    expect(freer.engine.snapshot().playing).toBe(true)
    freer.engine.dispose()

    const { engine, load } = opening({}, frames.scheduler)
    engine.subscribe(() => engine.pause())

    await load()
    await settles()

    expect(engine.snapshot().frame?.window_index).toBe(0)
    expect(engine.snapshot().playing).toBe(false)
    expect(frames.outstanding()).toBe(0)
  })

  it("does not start again once it has been let go, though the page opens the run again over it", async () => {
    const frames = heldFrames()
    const { engine, store, load } = opening({}, frames.scheduler)
    await load()
    await settles()
    expect(engine.snapshot().playing).toBe(true)

    engine.dispose()
    expect(engine.snapshot().playing).toBe(false)
    expect(frames.outstanding()).toBe(0)

    // The page was mounted again over the same playback, as a browser in development does.
    await store.load()
    await settles()

    expect(engine.snapshot().frame?.window_index).toBe(0)
    expect(engine.snapshot().playing).toBe(false)
    expect(frames.outstanding()).toBe(0)
  })

  it("does not start when it is let go before the run's first frame arrived, whatever becomes of that frame", async () => {
    const frames = heldFrames()
    const { engine, load } = opening({}, frames.scheduler)

    const reading = load()
    engine.dispose()
    await reading
    await settles()

    expect(engine.snapshot().playing).toBe(false)
    expect(frames.outstanding()).toBe(0)
  })
})

describe("a person who asks the browser for less motion", () => {
  it("is not played at by itself, though nothing else says not to", async () => {
    motionPreferred(true)
    const frames = heldFrames()
    const { engine, load } = opening({}, frames.scheduler)

    await load()
    await settles()

    expect(engine.snapshot().frame?.window_index).toBe(0)
    expect(engine.snapshot().loop).toBe(true)
    expect(engine.snapshot().playing).toBe(false)
    expect(frames.outstanding()).toBe(0)

    // The run is there to be played: it starts when the person asks.
    engine.play()
    expect(engine.snapshot().playing).toBe(true)
    expect(frames.outstanding()).toBe(1)
  })

  it("is not played at by itself even where the page asks for it", async () => {
    motionPreferred(true)
    const frames = heldFrames()
    const { engine, load } = opening({ autoplay: true }, frames.scheduler)

    await load()
    await settles()

    expect(engine.snapshot().frame?.window_index).toBe(0)
    expect(engine.snapshot().playing).toBe(false)
  })

  it("is asked at the moment the playback is made, and not as the run goes on", async () => {
    const asked: string[] = []
    Object.defineProperty(window, "matchMedia", {
      configurable: true,
      writable: true,
      value: (query: string): MediaQueryList => {
        asked.push(query)
        return { matches: false, media: query } as MediaQueryList
      },
    })
    const { engine, load } = opening()

    await load()
    await settles()

    expect(asked).toEqual(["(prefers-reduced-motion: reduce)"])
    expect(engine.snapshot().playing).toBe(true)
  })
})

describe("whether the person asks the browser for less motion", () => {
  it("is read from the browser's own setting", () => {
    motionPreferred(true)
    expect(prefersReducedMotion()).toBe(true)

    motionPreferred(false)
    expect(prefersReducedMotion()).toBe(false)
  })

  it("is no where the browser cannot be asked, and nothing is thrown", () => {
    motionPreferred("unaskable")

    expect(() => prefersReducedMotion()).not.toThrow()
    expect(prefersReducedMotion()).toBe(false)
  })

  it("is no where there is no browser at all, and nothing is thrown", () => {
    vi.stubGlobal("window", undefined)
    try {
      expect(() => prefersReducedMotion()).not.toThrow()
      expect(prefersReducedMotion()).toBe(false)
    } finally {
      vi.unstubAllGlobals()
    }
  })
})
