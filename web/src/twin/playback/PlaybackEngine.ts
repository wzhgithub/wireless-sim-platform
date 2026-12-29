/**
 * The playback of a run: where the playhead is, whether it is moving, and how it answers what a
 * person asks of it (features 40–45).
 *
 * The engine keeps a virtual clock — `sim_time_s`, the run's own time — and moves it with the
 * wall clock at the speed chosen, from a quarter to fifteen times the speed the run was made at.
 * A playback plays by itself as soon as the run's first frame is there to show, and starts over
 * by itself at its end, unless the person or the page says otherwise ({@link PlaybackOptions}).
 * It pauses and goes on, starts over, steps one window (100 ms) at a time, and steps one slot
 * (1 ms) at a time through one node's detail.
 * The frames it shows come from a {@link FrameStore}, which reads them a page at a time; when
 * the playhead reaches a window that has not arrived, the clock waits for it rather than
 * skipping it.
 *
 * The engine knows nothing of React or of the page. It is told the time by {@link tick}, which
 * whatever schedules frames calls; a page binds it with `usePlaybackController`. What it shows
 * is one immutable {@link PlaybackState}, replaced whenever anything in it changes, and those
 * who asked are told when it is.
 */

import type {
  PlaybackDetailResponseJson,
  PlaybackEventMarkerJson,
  PlaybackFrameJson,
  PlaybackMetaJson,
} from "../api/types"
import type { FrameStore, FrameStoreStatus, WindowPoint } from "./frameStore"

/** The speeds a run can be played at, from a quarter to fifteen times the speed it was made at. */
export const PLAYBACK_SPEEDS = [0.25, 0.5, 1, 2, 4, 8, 15] as const

export type PlaybackSpeed = (typeof PLAYBACK_SPEEDS)[number]

/** One slot of an engine's scheduling: a millisecond. A window of 100 ms holds a hundred of them. */
export const SLOT_SECONDS = 0.001

/** The longest stretch of wall-clock time one tick may carry: a page left in the background does not jump the playhead on. */
const LONGEST_TICK_SECONDS = 0.5

/** A way of asking for the engine to be told the time on the next frame; answers how to take the request back. */
export interface FrameScheduler {
  readonly request: (callback: (nowMs: number) => void) => () => void
}

/** How a playback starts, said when it is made. What is left unsaid is the playback's own default. */
export interface PlaybackOptions {
  /**
   * Whether the run plays by itself as soon as its first frame is there to show. Left unsaid, it
   * does — unless the person asks the browser for less motion, which is honoured whatever is said
   * here. A playback that was paused, or let go, is never started by itself again.
   */
  readonly autoplay?: boolean
  /** Whether the run starts over by itself when the playhead reaches its end. Left unsaid, it does. */
  readonly loop?: boolean
}

/**
 * Whether the person asks the browser for less motion. Where there is no browser to ask, or none
 * that answers, they are taken to ask for nothing.
 */
export function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches === true
}

/** What the playback shows, and how it stands. */
export interface PlaybackState {
  readonly status: FrameStoreStatus
  readonly error: unknown
  readonly meta: PlaybackMetaJson | null
  readonly frame: PlaybackFrameJson | null
  readonly frameIndex: number
  /** The run's own time at the playhead, in seconds. */
  readonly simTimeS: number
  readonly playing: boolean
  /** The playhead is waiting for the window it has come to. */
  readonly buffering: boolean
  /** The playhead has reached the end of the run and stopped there. */
  readonly ended: boolean
  readonly speed: PlaybackSpeed
  readonly loop: boolean
  readonly selectedNodeId: string | null
  readonly detail: PlaybackDetailResponseJson | null
  readonly detailLoading: boolean
  /** The slot of the window the detail is stepped through, counted from zero. */
  readonly slotIndex: number
  /** How long the run is, in seconds. */
  readonly durationS: number
  /** How long one window is, in seconds. */
  readonly windowS: number
  /** The run's own time at the slot being stepped through, in seconds. */
  readonly slotTimeS: number
  /** How many slots of a millisecond one window holds. */
  readonly slotsPerWindow: number
  /** Rises each time another window of the run has been read: a page draws what it has not drawn yet. */
  readonly seriesRevision: number
}

/** What the playback shows before anything is asked of it, for a store that has read a run's shape (or failed to). */
function atRest(store: FrameStore, loop: boolean): PlaybackState {
  const meta = store.meta
  const windowS = (meta?.window_ms ?? 100) / 1000
  return {
    status: store.status,
    error: store.error,
    meta,
    frame: store.frameAt(0) ?? null,
    frameIndex: 0,
    simTimeS: 0,
    playing: false,
    buffering: false,
    ended: false,
    speed: 1,
    loop,
    selectedNodeId: null,
    detail: null,
    detailLoading: false,
    slotIndex: 0,
    durationS: meta?.duration_s ?? 0,
    windowS,
    slotTimeS: 0,
    slotsPerWindow: meta === null ? 0 : Math.max(1, Math.round(windowS / SLOT_SECONDS)),
    seriesRevision: 0,
  }
}

/** Whether a state differs from the one before it in any of its fields. */
function changesSomething(before: PlaybackState, after: PlaybackState): boolean {
  return (Object.keys(after) as (keyof PlaybackState)[]).some((key) => !Object.is(before[key], after[key]))
}

/**
 * The playback of one run.
 */
export class PlaybackEngine {
  readonly #store: FrameStore
  readonly #scheduler: FrameScheduler | null
  #state: PlaybackState
  #listeners = new Set<() => void>()
  #stopTicking: (() => void) | null = null
  #lastTickMs: number | null = null
  #detailGeneration = 0
  #disposed = false
  /** The moment the playhead was going to when the page holding it was refused, to be reached once that page is read. */
  #resumeAtS: number | null = null
  #loopByDefault: boolean
  /**
   * Whether the playback is still to be started by itself. It is from the moment it is made
   * until its first frame is there to show, and no longer once it has started, once the person
   * has paused it, or once it has been let go.
   */
  #startOwed: boolean

  constructor(store: FrameStore, scheduler: FrameScheduler | null = null, options: PlaybackOptions = {}) {
    this.#store = store
    this.#scheduler = scheduler
    this.#loopByDefault = options.loop ?? true
    // A person who asks the browser for less motion is never played at by itself, whatever the page asks for.
    this.#startOwed = options.autoplay !== false && !prefersReducedMotion()
    this.#state = atRest(store, this.#loopByDefault)
    store.subscribe(() => this.#framesArrived())
    // Made over a run that has been read already: its first frame is there to show now.
    this.#startByItself()
  }

  /**
   * What the playback shows now: the same object until something in it changes. Kept as an
   * arrow, so that it can be handed to a store's hook and called on its own.
   */
  readonly snapshot = (): PlaybackState => this.#state

  /** Told whenever what the playback shows changes. Returns the way to stop being told. */
  readonly subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener)
    return () => {
      this.#listeners.delete(listener)
    }
  }

  /** The compact lines of every window that has been read, in the order of the run, for the charts. */
  series(): readonly WindowPoint[] {
    return this.#store.series()
  }

  /** Reads the whole run's line for the charts, keeping no frame that is not near the playhead. */
  readWholeSeries(): Promise<void> {
    return this.#store.readWholeSeries()
  }

  /** Lets the playback go: it asks for the time no more, keeps nothing, and is never started by itself again. */
  dispose(): void {
    this.#disposed = true
    this.#startOwed = false
    this.#detailGeneration += 1
    this.#stopTicking?.()
    this.#stopTicking = null
    this.#listeners.clear()
    this.#store.dispose()
    this.#state = atRest(this.#store, this.#loopByDefault)
  }

  /**
   * Asks again for the pages of the run that could not be read, and puts the playhead back
   * where it rests, so that it waits for the page as it would have and goes on from there.
   */
  retryPage(): void {
    const resumeAt = this.#resumeAtS ?? this.#state.simTimeS
    this.#resumeAtS = null
    this.#store.retryFailedPages()
    this.#set(this.#viewAt(resumeAt, { ended: false, error: null }, true))
  }

  // -- moving the playhead ------------------------------------------------------------------

  /** Carries the playhead on from where it is, or from the start if it had reached the end. */
  play(): void {
    if (this.#state.frame === null) {
      return
    }
    this.#set(this.#state.ended ? this.#viewAt(0, { playing: true, ended: false }, true) : { playing: true })
    this.#startTicking()
  }

  /** Stops the playhead where it is. From here on the playback is the person's to start: it is not started by itself again. */
  pause(): void {
    this.#startOwed = false
    this.#stopTicking?.()
    this.#stopTicking = null
    this.#set({ playing: false })
  }

  /** Plays if it is paused, and pauses if it is playing. */
  toggle(): void {
    if (this.#state.playing) {
      this.pause()
    } else {
      this.play()
    }
  }

  /** Sets how many times the speed the run was made at it is played at. */
  setSpeed(speed: PlaybackSpeed): void {
    this.#set({ speed })
  }

  /** Sets whether the run starts over by itself when the playhead reaches its end. */
  setLoop(loop: boolean): void {
    this.#set({ loop })
  }

  /** Puts the playhead at a moment of the run. */
  seek(timeS: number): void {
    this.#set(this.#viewAt(timeS, { ended: false }, true))
  }

  /** Puts the playhead at the moment an event of the run's timeline marks. */
  seekToEvent(event: PlaybackEventMarkerJson | null): void {
    if (event !== null) {
      this.seek(event.sim_time_s)
    }
  }

  /** Puts the playhead back at the first window. */
  restart(): void {
    this.seek(0)
  }

  /** Moves the playhead one window on or back, and pauses it there. */
  stepWindow(delta: 1 | -1): void {
    this.pause()
    const index = Math.min(this.#lastWindowIndex(), Math.max(0, this.#state.frameIndex + delta))
    this.#set(this.#viewAt(index * this.#state.windowS, { ended: false }, true))
  }

  // -- one node's detail ----------------------------------------------------------------------

  /** The node a person has chosen, whose detail a drill-down reads; null for none. */
  selectNode(nodeId: string | null): void {
    this.#detailGeneration += 1
    this.#set({ selectedNodeId: nodeId, detail: null, detailLoading: false, slotIndex: 0 })
  }

  /** Reads the chosen node's detail in the window the playhead is in. */
  openDetail(): void {
    const { selectedNodeId, frameIndex, detail } = this.#state
    if (selectedNodeId === null) {
      return
    }
    const remembered = this.#store.detailOf(frameIndex, selectedNodeId)
    if (remembered !== undefined) {
      this.#set({ detail: remembered, detailLoading: false })
      return
    }
    const generation = this.#detailGeneration
    this.#set({ detail, detailLoading: true })
    void this.#store.detail(frameIndex, selectedNodeId).then((read) => {
      // Another node chosen, or the playback let go, while this was being read: nobody is waiting for it.
      if (generation !== this.#detailGeneration) {
        return
      }
      this.#set({ detail: read, detailLoading: false })
    })
  }

  /** Steps one slot of a millisecond through the detail; past the end of a window, into the one after or before it. */
  stepSlot(delta: 1 | -1): void {
    const { slotsPerWindow, windowS, frameIndex, slotIndex, detail } = this.#state
    if (detail === null || slotsPerWindow === 0) {
      return
    }
    this.pause()
    const moved = slotIndex + delta
    if (moved >= 0 && moved < slotsPerWindow) {
      this.#set({ slotIndex: moved })
      return
    }
    const nextWindow = frameIndex + delta
    if (nextWindow < 0 || nextWindow > this.#lastWindowIndex()) {
      return
    }
    this.#set(this.#viewAt(nextWindow * windowS, { slotIndex: delta > 0 ? 0 : slotsPerWindow - 1 }, true))
    this.openDetail()
  }

  // -- being told the time ------------------------------------------------------------------------

  /** Is told the time by whatever schedules frames, and carries the playhead on by what has passed since the last time. */
  tick(nowMs: number): void {
    if (!this.#state.playing) {
      this.#stopTicking?.()
      this.#stopTicking = null
      return
    }
    const last = this.#lastTickMs
    this.#lastTickMs = nowMs
    if (last !== null && !this.#state.buffering) {
      this.#advanceBy(Math.min(LONGEST_TICK_SECONDS, Math.max(0, (nowMs - last) / 1000)))
    }
  }

  #startTicking(): void {
    if (this.#scheduler === null || this.#stopTicking !== null || this.#disposed) {
      return
    }
    this.#lastTickMs = null
    const askForTheTime = (): void => {
      this.#stopTicking =
        this.#scheduler?.request((nowMs) => {
          this.#stopTicking = null
          this.tick(nowMs)
          // The next frame is asked for only while the playhead is moving. Once the run has
          // ended, the playback has been paused (from a listener as from the page) or let go,
          // nothing stays asked for: a frame asked for and never answered would never end.
          if (this.#state.playing && !this.#disposed) {
            askForTheTime()
          }
        }) ?? null
    }
    askForTheTime()
  }

  #advanceBy(seconds: number): void {
    const { simTimeS, durationS, loop } = this.#state
    const reached = simTimeS + seconds * this.#state.speed
    if (reached < durationS) {
      this.#set(this.#viewAt(reached, { ended: false }, false))
      return
    }
    if (loop) {
      // Past the end of the run by as much as the playhead went: that far into the run again.
      this.#set(this.#viewAt(durationS > 0 ? reached % durationS : 0, { ended: false }, true))
      return
    }
    this.#stopTicking?.()
    this.#stopTicking = null
    this.#set(this.#viewAt(durationS, { playing: false, ended: true }, true))
  }

  #lastWindowIndex(): number {
    return Math.max(0, (this.#state.meta?.frame_count ?? 1) - 1)
  }

  /**
   * What the playback shows with the playhead put at `timeS`. The playhead may jump to any
   * moment it is put at, and waits there for the window to arrive. Played on, it does not pass a
   * window it lacks: it rests at the moment that window starts, showing the last frame it has.
   */
  #viewAt(timeS: number, extra: Partial<PlaybackState>, mayJump: boolean): Partial<PlaybackState> {
    const { durationS, windowS, frame, frameIndex } = this.#state
    const time = Math.min(durationS, Math.max(0, timeS))
    // At the very end of the run the playhead rests on the last window, not past it.
    const index = Math.min(this.#lastWindowIndex(), Math.floor(time / windowS + 1e-9))
    this.#store.ensureAround(index)
    if (mayJump) {
      const arrived = this.#store.frameAt(index)
      return { ...extra, frameIndex: index, frame: arrived ?? frame, simTimeS: time, buffering: arrived === undefined }
    }
    let shown = index
    while (shown > frameIndex && this.#store.frameAt(shown) === undefined) {
      shown -= 1
    }
    const arrived = this.#store.frameAt(shown)
    const waiting = arrived === undefined || shown < index
    if (!waiting) {
      // The playhead is where it was put, with the window it asked for: whatever page was refused
      // before is no longer where it rests.
      this.#resumeAtS = null
      return { ...extra, frameIndex: shown, frame: arrived ?? frame, simTimeS: time, buffering: false, ...(this.#state.error === null ? {} : { error: null }) }
    }
    // The window the playhead lacks is in a page the gateway refused: the playhead rests there
    // with the refusal shown, and asks for the time no more until the page is asked for again.
    if (this.#store.pageFailed(arrived === undefined ? shown : shown + 1)) {
      this.#stopTicking?.()
      this.#stopTicking = null
      this.#resumeAtS = time
      return { ...extra, frameIndex: shown, frame: arrived ?? frame, simTimeS: (shown + 1) * windowS, buffering: false, error: this.#store.pageFailure }
    }
    return { ...extra, frameIndex: shown, frame: arrived ?? frame, simTimeS: (shown + 1) * windowS, buffering: true }
  }

  #framesArrived(): void {
    // The store told of a change, so it holds a run again after it may have been let go.
    this.#disposed = false
    this.#set({ seriesRevision: this.#state.seriesRevision + 1 })
    const { buffering, frameIndex, frame } = this.#state
    if (frame === null && this.#store.status === "failed") {
      this.#set({ status: "failed", error: this.#store.error })
      return
    }
    const arrived = this.#store.frameAt(frameIndex)
    if (buffering && this.#store.pageFailed(arrived === undefined ? frameIndex : frameIndex + 1)) {
      // The page the playhead waits for was refused: it is said of, and the playhead stops
      // asking for the time, rather than waiting for a window that will not come. It rests at
      // the end of what it holds, showing the last frame it has, with the clock where that frame
      // ends — and remembers where it was going, to be reached once the page is read.
      this.#stopTicking?.()
      this.#stopTicking = null
      this.#resumeAtS = this.#state.simTimeS
      let held = frameIndex
      while (held > 0 && this.#store.frameAt(held) === undefined) {
        held -= 1
      }
      const lastHeld = this.#store.frameAt(held)
      this.#set({
        buffering: false,
        error: this.#store.pageFailure,
        ...(lastHeld === undefined ? {} : { frameIndex: held, frame: lastHeld, simTimeS: (held + 1) * this.#state.windowS }),
      })
      return
    }
    // The refusal of a page is shown until every refused page has been read again.
    if (this.#state.status === "ready" && this.#state.error !== null && this.#store.pageFailure === null) {
      this.#set({ error: null })
    }
    if (arrived === undefined) {
      return
    }
    if (buffering) {
      // The playhead was waiting for the window at the time it rests on.
      const view = this.#viewAt(this.#state.simTimeS, {}, true)
      if (view.buffering === true) {
        return
      }
      this.#lastTickMs = null
      this.#set({ ...view, buffering: false })
      this.#startTicking()
    } else if (frame === null) {
      this.#set({ status: this.#store.status, error: this.#store.error, frame: arrived })
    }
  }

  #set(patch: Partial<PlaybackState>): void {
    // The run's shape is the store's to give; what follows from it is worked out here each time.
    const meta = this.#store.meta
    const windowS = (meta?.window_ms ?? 100) / 1000
    const next: PlaybackState = {
      ...this.#state,
      ...patch,
      meta,
      durationS: meta?.duration_s ?? 0,
      windowS,
      slotsPerWindow: meta === null ? 0 : Math.max(1, Math.round(windowS / SLOT_SECONDS)),
    }
    const windowStartS = next.frame?.start_s ?? next.frameIndex * next.windowS
    const shown: PlaybackState = { ...next, slotTimeS: windowStartS + next.slotIndex * SLOT_SECONDS }
    // A change that changes nothing is not told of. A listener that pauses the playback as it
    // is told of a change would otherwise be told of that pause, and pause again, without end.
    if (!changesSomething(this.#state, shown)) {
      return
    }
    this.#state = shown
    for (const listener of this.#listeners) {
      listener()
    }
    this.#startByItself()
  }

  /**
   * Starts the playback where it is still to be started by itself and there is now a frame to
   * show. It is asked of each time what the playback shows changes, and only after those
   * listening were told: a page that pauses the playback as it hears of the run's first frame
   * has its way.
   */
  #startByItself(): void {
    if (!this.#startOwed || this.#disposed || this.#state.playing || this.#state.frame === null) {
      return
    }
    this.#startOwed = false
    this.play()
  }
}
