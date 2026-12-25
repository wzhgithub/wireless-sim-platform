/**
 * The frames of a run as the console holds them: read a page at a time, never all at once
 * (features 16 and 34's scale).
 *
 * A run of sixty seconds is six hundred windows, and each window holds a sample for every node:
 * read whole, a run of a thousand terminals would be a million records in the browser's memory.
 * So the store reads {@link load} the shape of the run and its first page of frames, then
 * {@link ensureAround} reads the page that holds a window the playhead is going to need, and the
 * page after it before the playhead reaches the end of what it has. Frames far behind the
 * playhead are let go. A node's detail — its Physical Resource Blocks slot by slot and its
 * packets — is read {@link detail} only when a person drills into that node and window.
 *
 * As each frame is read, one compact line of it is kept whatever happens to the frame
 * ({@link WindowPoint}): what the charts plot for every window the store has ever read. A page
 * asks {@link readWholeSeries} for the whole run's line and keeps no frame for it.
 *
 * The store knows nothing of React or of the page. It answers what it holds, and tells those
 * who asked to be told when that changes. An answer that arrives after the store was let go
 * is taken no notice of.
 */

import type {
  PlaybackDetailResponseJson,
  PlaybackFrameJson,
  PlaybackFramesPageJson,
  PlaybackMetaJson,
  PlaybackNodeInfoJson,
} from "../api/types"

/** How many frames a page holds: five seconds of a run in windows of 100 ms. */
export const WINDOW_PAGE_SIZE = 50

/** How many pages of frames are held around the playhead: this one and the one before it. */
const KEPT_PAGES = 2

/** The share of a page the playhead must have gone past before the next page is read. */
const PREFETCH_PAST = 0.75

/** How many nodes' details are remembered, the last ones asked for. */
const REMEMBERED_DETAILS = 16

export type FrameStoreStatus = "idle" | "loading" | "ready" | "failed" | "disposed"

/** What one window holds, compact enough to keep every window of a run: the network's totals and one reading per node. */
export interface WindowPoint {
  readonly index: number
  readonly startS: number
  readonly meanSinrDb: number | null
  readonly hopTransmissions: number
  readonly hopSuccesses: number
  /** Each station's share of its Physical Resource Blocks in use, in the run's order of stations. */
  readonly stationPrb: Float32Array
  readonly stationDownlink: Float32Array
  readonly stationUplink: Float32Array
  readonly stationOnline: Uint8Array
  readonly stationAttached: Uint16Array
  /** Each terminal's readings, in the run's order of terminals; a reading not made is NaN. */
  readonly terminalRsrp: Float32Array
  readonly terminalSinr: Float32Array
  readonly terminalThroughput: Float32Array
  readonly terminalQueue: Uint16Array
  readonly terminalOccluded: Uint8Array
}

/** Where the store reads a run from. */
export interface FrameStoreSources {
  meta(): Promise<PlaybackMetaJson>
  page(fromIdx: number, limit: number): Promise<PlaybackFramesPageJson>
  detail(windowIdx: number, nodeId: string): Promise<PlaybackDetailResponseJson>
}

const carriesTraffic = (node: PlaybackNodeInfoJson): boolean => node.role === "gateway" || node.role === "relay"

/** One window's line, made from its frame. */
export function compactWindow(frame: PlaybackFrameJson, meta: PlaybackMetaJson): WindowPoint {
  const stations = meta.nodes.filter(carriesTraffic)
  const terminals = meta.nodes.filter((node) => !carriesTraffic(node))
  const stationIndex = new Map(stations.map((node, index) => [node.node_id, index]))
  const terminalIndex = new Map(terminals.map((node, index) => [node.node_id, index]))
  const stationPrb = new Float32Array(stations.length)
  const stationDownlink = new Float32Array(stations.length)
  const stationUplink = new Float32Array(stations.length)
  const stationOnline = new Uint8Array(stations.length)
  const stationAttached = new Uint16Array(stations.length)
  const terminalRsrp = new Float32Array(terminals.length).fill(Number.NaN)
  const terminalSinr = new Float32Array(terminals.length).fill(Number.NaN)
  const terminalThroughput = new Float32Array(terminals.length)
  const terminalQueue = new Uint16Array(terminals.length)
  const terminalOccluded = new Uint8Array(terminals.length)
  for (const station of frame.stations) {
    const index = stationIndex.get(station.node_id)
    if (index !== undefined) {
      stationPrb[index] = station.online ? station.prb_utilization : 0
      stationDownlink[index] = station.online ? station.downlink_throughput_mbps : 0
      stationUplink[index] = station.online ? station.uplink_throughput_mbps : 0
      stationOnline[index] = station.online ? 1 : 0
      stationAttached[index] = station.attached_terminals
    }
  }
  for (const terminal of frame.terminals) {
    const index = terminalIndex.get(terminal.node_id)
    if (index === undefined) {
      continue
    }
    terminalRsrp[index] = terminal.rsrp_dbm ?? Number.NaN
    terminalSinr[index] = terminal.sinr_db ?? Number.NaN
    terminalThroughput[index] = terminal.effective_throughput_mbps
    terminalQueue[index] = terminal.queue_depth
    terminalOccluded[index] = terminal.occluded ? 1 : 0
  }
  return {
    index: frame.window_index,
    startS: frame.start_s,
    meanSinrDb: frame.network.mean_sinr_db,
    hopTransmissions: frame.network.total_hop_transmissions,
    hopSuccesses: frame.network.total_hop_successes,
    stationPrb,
    stationDownlink,
    stationUplink,
    stationOnline,
    stationAttached,
    terminalRsrp,
    terminalSinr,
    terminalThroughput,
    terminalQueue,
    terminalOccluded,
  }
}

/** The frames of one run, read a page at a time. */
export class FrameStore {
  #sources: FrameStoreSources
  #meta: PlaybackMetaJson | null = null
  #frames = new Map<number, PlaybackFrameJson>()
  #points = new Map<number, WindowPoint>()
  /** The first window of each page whose frames are held, in the order they were read. */
  #pagesHeld = new Set<number>()
  #pagesInFlight = new Map<number, Promise<void>>()
  #details = new Map<string, PlaybackDetailResponseJson>()
  #detailsInFlight = new Map<string, Promise<PlaybackDetailResponseJson | null>>()
  /** The first window of each page that could not be read, until it is asked for again. */
  #pagesFailed = new Set<number>()
  #listeners = new Set<() => void>()
  #generation = 0

  status: FrameStoreStatus = "idle"
  error: unknown = null
  /** The last refusal of a page of frames read after the run was opened; null when no page is refused. */
  pageFailure: unknown = null

  constructor(sources: FrameStoreSources) {
    this.#sources = sources
  }

  /** The shape of the run and its cast, once read. */
  get meta(): PlaybackMetaJson | null {
    return this.#meta
  }

  /** Whether the store has been let go. */
  get disposed(): boolean {
    return this.status === "disposed"
  }

  /** Told whenever what the store holds changes. Returns the way to stop being told. */
  subscribe(listener: () => void): () => void {
    this.#listeners.add(listener)
    return () => {
      this.#listeners.delete(listener)
    }
  }

  /**
   * Reads the shape of the run and its first page of frames. The promise is kept when both
   * have arrived and when either could not: a failure is in `status` and `error`, never thrown.
   * Asked again after a failure or after the store was let go, it reads the run again.
   */
  load(): Promise<void> {
    if (this.status === "loading" || this.status === "ready") {
      return Promise.resolve()
    }
    this.status = "loading"
    this.error = null
    this.#pagesFailed.clear()
    this.pageFailure = null
    const generation = this.#generation
    return this.#sources
      .meta()
      .then(
        (meta) => {
          if (generation === this.#generation) {
            this.#meta = meta
            this.status = "ready"
          }
          return this.#readPage(0)
        },
        (error: unknown) => {
          if (generation === this.#generation) {
            this.status = "failed"
            this.error = error
          }
        },
      )
      .then(() => this.#notify())
  }

  /**
   * Makes sure the window at `index` is on its way, and that the page after it is too when the
   * playhead is near the end of the page it is in.
   */
  ensureAround(index: number): void {
    const meta = this.#meta
    if (meta === null || index < 0 || index >= meta.frame_count) {
      return
    }
    const pageStart = Math.floor(index / WINDOW_PAGE_SIZE) * WINDOW_PAGE_SIZE
    void this.#readPage(pageStart)
    if (index - pageStart >= WINDOW_PAGE_SIZE * PREFETCH_PAST) {
      void this.#readPage(pageStart + WINDOW_PAGE_SIZE)
    }
  }

  /** The first window of each page that could not be read, in the order they were refused. */
  failedPages(): readonly number[] {
    return [...this.#pagesFailed]
  }

  /** Whether the page holding one window is one that could not be read, and is not asked for again until told. */
  pageFailed(windowIndex: number): boolean {
    return this.#pagesFailed.has(Math.floor(windowIndex / WINDOW_PAGE_SIZE) * WINDOW_PAGE_SIZE)
  }

  /**
   * Asks again for every page that could not be read. Until it is asked, a refused page is not
   * asked for again on its own, so that a gateway that refuses keeps neither the store nor
   * itself busy; the playhead rests at it, and the page says so.
   */
  retryFailedPages(): void {
    const refused = [...this.#pagesFailed]
    this.#pagesFailed.clear()
    this.pageFailure = null
    for (const pageStart of refused) {
      // Nothing of an earlier reading of the page is kept as still on its way: the page is
      // asked for anew, whatever a reading that has answered may have left behind.
      this.#pagesInFlight.delete(pageStart)
      void this.#readPage(pageStart)
    }
  }

  /** The frame of one window, if the store holds it. */
  frameAt(index: number): PlaybackFrameJson | undefined {
    return this.#frames.get(index)
  }

  /** The windows the store holds frames of, from the first to the last, with none missing between. */
  heldRange(): { readonly from: number; readonly to: number } | null {
    const held = [...this.#frames.keys()].sort((first, second) => first - second)
    const from = held[0]
    const to = held.at(-1)
    return from === undefined || to === undefined ? null : { from, to }
  }

  /** How many frames the store holds. */
  heldFrameCount(): number {
    return this.#frames.size
  }

  /** One window's line, if the store has read that window. */
  pointAt(index: number): WindowPoint | undefined {
    return this.#points.get(index)
  }

  /** Every window's line, in the order of the run. */
  series(): readonly WindowPoint[] {
    return [...this.#points.values()].sort((first, second) => first.index - second.index)
  }

  /** How many windows have been read. */
  seriesLength(): number {
    return this.#points.size
  }

  /** Reads a node's detail in one window, and answers it; null when it could not be read. */
  detail(windowIdx: number, nodeId: string): Promise<PlaybackDetailResponseJson | null> {
    const key = `${windowIdx}:${nodeId}`
    const remembered = this.#details.get(key)
    if (remembered !== undefined) {
      return Promise.resolve(remembered)
    }
    const inFlight = this.#detailsInFlight.get(key)
    if (inFlight !== undefined) {
      return inFlight
    }
    const generation = this.#generation
    const reading = this.#sources.detail(windowIdx, nodeId).then(
      (detail) => {
        if (generation !== this.#generation) {
          return null
        }
        this.#details.set(key, detail)
        // The last details asked for are remembered; the first of them give way.
        while (this.#details.size > REMEMBERED_DETAILS) {
          this.#details.delete(this.#details.keys().next().value as string)
        }
        this.#notify()
        return detail
      },
      (error: unknown) => {
        if (generation === this.#generation) {
          this.error = error
          this.#notify()
        }
        return null
      },
    )
    this.#detailsInFlight.set(key, reading)
    void reading.then(() => this.#detailsInFlight.delete(key))
    return reading
  }

  /** A node's detail in one window, if it has been read. */
  detailOf(windowIdx: number, nodeId: string): PlaybackDetailResponseJson | undefined {
    return this.#details.get(`${windowIdx}:${nodeId}`)
  }

  /** Reads the whole run, keeping one line of every window and no frame that is not near the end. */
  async readWholeSeries(): Promise<void> {
    const frameCount = this.#meta?.frame_count ?? 0
    for (let start = 0; start < frameCount; start += WINDOW_PAGE_SIZE) {
      await this.#readPage(start)
    }
  }

  /**
   * Lets the store go: nothing more is held, and no answer that is still on its way is taken.
   * Those told of its changes keep being told, since a store may be started again.
   */
  dispose(): void {
    this.#generation += 1
    this.#frames.clear()
    this.#points.clear()
    this.#pagesHeld.clear()
    this.#pagesInFlight.clear()
    this.#details.clear()
    this.#detailsInFlight.clear()
    this.#pagesFailed.clear()
    this.pageFailure = null
    this.#meta = null
    this.status = "disposed"
  }

  #readPage(pageStart: number): Promise<void> {
    const frameCount = this.#meta?.frame_count ?? 0
    if (pageStart < 0 || pageStart >= frameCount || this.status === "disposed") {
      return Promise.resolve()
    }
    const heldOrRead = this.#pagesInFlight.get(pageStart)
    if (heldOrRead !== undefined) {
      return heldOrRead
    }
    if (this.#pagesHeld.has(pageStart) || this.#pagesFailed.has(pageStart)) {
      return Promise.resolve()
    }
    const generation = this.#generation
    // The reading answers in one of two ways, and in both the page stops being in flight before
    // anything is told of it: a listener that asks for the page again the moment it hears of the
    // refusal must find nothing in flight, or it would be given this reading's answer again and
    // the gateway would never be asked a second time.
    const reading: Promise<void> = this.#sources.page(pageStart, WINDOW_PAGE_SIZE).then(
      (page) => {
        this.#pagesInFlight.delete(pageStart)
        if (generation !== this.#generation) {
          return
        }
        this.#pagesHeld.add(pageStart)
        this.#pagesFailed.delete(pageStart)
        for (const frame of page.frames) {
          this.#frames.set(frame.window_index, frame)
          if (this.#meta !== null) {
            this.#points.set(frame.window_index, compactWindow(frame, this.#meta))
          }
        }
        this.#letGoFarBehind(pageStart)
        if (this.#pagesFailed.size === 0) {
          this.pageFailure = null
        }
        this.#notify()
      },
      (error: unknown) => {
        this.#pagesInFlight.delete(pageStart)
        if (generation === this.#generation) {
          // A run with no frame to show cannot be played. One whose later page could not be read
          // keeps what it has: the page is remembered as refused, and the playhead is told,
          // so that it rests there with the refusal shown instead of waiting for the page.
          this.#pagesFailed.add(pageStart)
          this.pageFailure = error
          this.error = error
          if (this.#frames.size === 0) {
            this.status = "failed"
          }
          this.#notify()
        }
      },
    )
    this.#pagesInFlight.set(pageStart, reading)
    return reading
  }

  /** Lets go of the frames of the pages further behind `pageStart` than are kept. */
  #letGoFarBehind(pageStart: number): void {
    const oldestKept = pageStart - (KEPT_PAGES - 1) * WINDOW_PAGE_SIZE
    for (const held of this.#pagesHeld) {
      if (held >= oldestKept) {
        continue
      }
      this.#pagesHeld.delete(held)
      for (let index = held; index < held + WINDOW_PAGE_SIZE; index += 1) {
        this.#frames.delete(index)
      }
    }
  }

  #notify(): void {
    for (const listener of this.#listeners) {
      listener()
    }
  }
}
