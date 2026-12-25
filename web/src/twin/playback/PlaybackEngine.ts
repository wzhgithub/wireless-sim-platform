/**
 * The playback of a run: where the playhead is, whether it is moving, and how it answers what a
 * person asks of it (features 40–45).
 *
 * The engine keeps a virtual clock — `sim_time_s`, the run's own time — and moves it with the
 * wall clock at the speed chosen, from a quarter to fifteen times the speed the run was made at.
 * It pauses and goes on, starts over, starts again by itself at the end when set to loop, steps
 * one window (100 ms) at a time, and steps one slot (1 ms) at a time through one node's detail.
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
function atRest(store: FrameStore): PlaybackState {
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
    loop: false,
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

  constructor(store: FrameStore, scheduler: FrameScheduler | null = null) {
    this.#store = store
    this.#scheduler = scheduler
    this.#state = atRest(store)
    store.subscribe(() => this.#framesArrived())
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

  /** Lets the playback go: it asks for the time no more, and keeps nothing. */
  dispose(): void {
    this.#detailGeneration += 1
    this.#stopTicking?.()
    this.#stopTicking = null
    this.#listeners.clear()
    this.#store.dispose()
    this.#state = atRest(this.#store)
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

  /** Stops the playhead where it is. */
  pause(): void {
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
    if (this.#scheduler === null || this.#stopTicking !== null) {
      return
    }
    this.#lastTickMs = null
    const askForTheTime = (): void => {
      this.#stopTicking = this.#scheduler?.request((nowMs) => {
        this.#stopTicking = null
        this.tick(nowMs)
        askForTheTime()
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
      this.#set(this.#viewAt(reached % durationS, { ended: false }, true))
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
    return {
      ...extra,
      frameIndex: shown,
      frame: arrived ?? frame,
      simTimeS: waiting ? (shown + 1) * windowS : time,
      buffering: waiting,
    }
  }

  #framesArrived(): void {
    this.#set({ seriesRevision: this.#state.seriesRevision + 1 })
    const { buffering, frameIndex, frame } = this.#state
    if (frame === null && this.#store.status === "failed") {
      this.#set({ status: "failed", error: this.#store.error })
      return
    }
    const arrived = this.#store.frameAt(frameIndex)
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
    this.#state = { ...next, slotTimeS: windowStartS + next.slotIndex * SLOT_SECONDS }
    for (const listener of this.#listeners) {
      listener()
    }
  }
}
