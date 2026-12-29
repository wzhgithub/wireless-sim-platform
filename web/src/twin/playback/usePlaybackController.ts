/**
 * The playback of one run in a page: the {@link PlaybackEngine} bound to React, reading its
 * frames through the console's gateway client.
 *
 * The page asks for a run by its id and receives everything the playback shows and every way of
 * moving it. The frames are read from `GET /api/v1/twin/runs/{run_id}/playback/…` — the run's
 * shape, then pages of frames, then one node's detail when the page drills into it — each through
 * `GatewayClient.request`, so that a refusal comes back as one typed error in `error` and nothing
 * is thrown at the page.
 *
 * How the run starts — whether it plays by itself, and whether it starts over at its end — is
 * read when the run is opened. The page says of it in the options it gives; where it says nothing
 * of one, the run's address may (`autoplay` and `loop`, as the viewport is opened with them:
 * {@link playbackOptionsFromSearch}); where neither says, the playback keeps its own default.
 *
 * The clock is told the time by the browser's animation frames. When the page names another run,
 * the first is let go and the other read.
 */

import { useEffect, useMemo, useState, useSyncExternalStore } from "react"
import { useGatewayClient } from "../../session/SessionContext"
import { fetchPlaybackDetail, fetchPlaybackFrames, fetchPlaybackMeta } from "../api/twinClient"
import type { GatewayClient } from "../../api/gatewayClient"
import type { PlaybackEventMarkerJson } from "../api/types"
import { FrameStore } from "./frameStore"
import type { FrameStoreSources, WindowPoint } from "./frameStore"
import { PlaybackEngine } from "./PlaybackEngine"
import type { FrameScheduler, PlaybackOptions, PlaybackSpeed, PlaybackState } from "./PlaybackEngine"

export interface PlaybackController extends PlaybackState {
  play(): void
  pause(): void
  toggle(): void
  setSpeed(speed: PlaybackSpeed): void
  setLoop(loop: boolean): void
  /** Puts the playhead at a moment of the run, in seconds. */
  seek(timeS: number): void
  /** Puts the playhead at the moment an event of the run's timeline marks. */
  seekToEvent(event: PlaybackEventMarkerJson | null): void
  restart(): void
  /** Moves the playhead one window (100 ms) on or back, and pauses it there. */
  stepWindow(delta: 1 | -1): void
  /** The node whose detail a drill-down reads; null for none. */
  selectNode(nodeId: string | null): void
  /** Reads the chosen node's detail in the window the playhead is in. */
  openDetail(): void
  /** Moves one slot (1 ms) through that detail; past the window's end, into the next window. */
  stepSlot(delta: 1 | -1): void
  /**
   * Asks again for the pages of the run that the gateway refused, and carries the playhead on to
   * where it was going once they are read.
   */
  retryPage(): void
  /** The compact lines of every window that has been read, for the charts; `seriesRevision` rises as more are. */
  series(): readonly WindowPoint[]
  /** Reads the whole run's line for the charts, keeping no frame that is not near the playhead. */
  readWholeSeries(): Promise<void>
}

/** Where the store of one run reads from: the gateway's three tiers of playback. */
function sourcesOf(client: GatewayClient, runId: string): FrameStoreSources {
  return {
    meta: () => fetchPlaybackMeta(client, runId),
    page: (fromIdx, limit) => fetchPlaybackFrames(client, runId, { fromIdx, limit }),
    detail: (windowIdx, nodeId) => fetchPlaybackDetail(client, runId, { windowIdx, nodeId }),
  }
}

/** The browser's way of telling the time: an animation frame, or a sixtieth of a second where there are none. */
export const browserFrameScheduler: FrameScheduler = {
  request: (callback) => {
    if (typeof requestAnimationFrame === "function") {
      const frame = requestAnimationFrame(callback)
      return () => cancelAnimationFrame(frame)
    }
    const timer = window.setTimeout(() => callback(performance.now()), 16)
    return () => window.clearTimeout(timer)
  },
}

interface Session {
  readonly runId: string
  readonly engine: PlaybackEngine
  /** Reads the run. Nothing is read before the page is on screen. */
  start(): void
  /** Lets the run go. */
  dispose(): void
  /** Whether the run was let go since this session was made. Such a session is never started again. */
  letGo: boolean
}

/** Whether the query of an address says yes or no for one name; undefined where it says neither. */
function saidIn(query: URLSearchParams, name: "autoplay" | "loop"): boolean | undefined {
  const value = query.get(name)
  if (value === null) {
    return undefined
  }
  // A name on its own is a yes.
  if (value === "" || /^(?:1|true|on|yes)$/i.test(value)) {
    return true
  }
  return /^(?:0|false|off|no)$/i.test(value) ? false : undefined
}

/**
 * How a run's address says the run starts. Two names are read, `autoplay` and `loop`, as the
 * viewport is opened with them (`open_in_viewport`): each is a yes as `1`, `true`, `on`, `yes` or
 * the name on its own, and a no as `0`, `false`, `off` or `no`. A value said another way is no
 * answer, and so is every other name in the address.
 */
export function playbackOptionsFromSearch(search: string): PlaybackOptions {
  const query = new URLSearchParams(search)
  const autoplay = saidIn(query, "autoplay")
  const loop = saidIn(query, "loop")
  return { ...(autoplay === undefined ? {} : { autoplay }), ...(loop === undefined ? {} : { loop }) }
}

function openSession(client: GatewayClient, runId: string, options: PlaybackOptions): Session {
  const fromAddress = playbackOptionsFromSearch(typeof window === "undefined" ? "" : window.location.search)
  const store = new FrameStore(sourcesOf(client, runId))
  const engine = new PlaybackEngine(store, browserFrameScheduler, {
    autoplay: options.autoplay ?? fromAddress.autoplay,
    loop: options.loop ?? fromAddress.loop,
  })
  const session: Session = {
    runId,
    engine,
    letGo: false,
    start: () => {
      void store.load()
    },
    dispose: () => {
      session.letGo = true
      engine.dispose()
    },
  }
  return session
}

/**
 * The playback of a run: what it shows, and every way of moving it. Nothing is read until the
 * page is on screen; a refusal is in `error`, as the typed error the gateway's client answers.
 *
 * `options` say how the run starts; they are read when a run is opened, and not after.
 */
export function usePlaybackController(runId: string, options: PlaybackOptions = {}): PlaybackController {
  const client = useGatewayClient()
  const [session, setSession] = useState<Session>(() => openSession(client, runId, options))
  if (session.runId !== runId) {
    // Another run is named: this one is let go when the other is started.
    setSession(openSession(client, runId, options))
  }

  useEffect(() => {
    if (session.letGo) {
      // Mounted again over the same run after being let go, as a browser in development does. A
      // playback that was let go is never started by itself again, so the run is opened afresh.
      setSession(openSession(client, runId, options))
      return
    }
    session.start()
    return () => session.dispose()
  }, [session])

  const { engine } = session
  const state = useSyncExternalStore(engine.subscribe, engine.snapshot, engine.snapshot)

  return useMemo<PlaybackController>(
    () => ({
      ...state,
      play: () => engine.play(),
      pause: () => engine.pause(),
      toggle: () => engine.toggle(),
      setSpeed: (speed) => engine.setSpeed(speed),
      setLoop: (loop) => engine.setLoop(loop),
      seek: (timeS) => engine.seek(timeS),
      seekToEvent: (event) => engine.seekToEvent(event),
      restart: () => engine.restart(),
      stepWindow: (delta) => engine.stepWindow(delta),
      selectNode: (nodeId) => engine.selectNode(nodeId),
      openDetail: () => engine.openDetail(),
      stepSlot: (delta) => engine.stepSlot(delta),
      retryPage: () => engine.retryPage(),
      series: () => engine.series(),
      readWholeSeries: () => engine.readWholeSeries(),
    }),
    [engine, state],
  )
}
