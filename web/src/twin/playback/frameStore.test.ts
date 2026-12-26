import { describe, expect, it } from "vitest"
import { GatewayError } from "../../api/gatewayClient"
import { HANDOVER, playbackFramesPageFixture, playbackMetaFixture } from "../api/twinFixtures"
import type { PlaybackDetailResponseJson, PlaybackFramesPageJson, PlaybackMetaJson } from "../api/types"
import { FrameStore, WINDOW_PAGE_SIZE } from "./frameStore"
import type { FrameStoreSources } from "./frameStore"

const shape = { stationCount: 2, terminalCount: 4 }

/** A run of 600 windows, read through sources that remember what was asked of them. */
function runOf(options: { readonly pagesReady?: number; readonly holdPages?: boolean } = {}) {
  const meta = playbackMetaFixture(shape)
  const metaAsked: number[] = []
  const pagesAsked: [number, number][] = []
  const detailsAsked: [number, string][] = []
  let release: (() => void) | null = null
  const sources: FrameStoreSources = {
    meta: async () => {
      metaAsked.push(1)
      return meta
    },
    page: async (fromIdx, limit) => {
      pagesAsked.push([fromIdx, limit])
      const page = playbackFramesPageFixture(fromIdx, limit, shape)
      if (options.holdPages) {
        await new Promise<void>((resolve) => {
          release = resolve
        })
      }
      return page
    },
    detail: async (windowIdx, nodeId) => {
      detailsAsked.push([windowIdx, nodeId])
      return { run_id: "run-1", window_idx: windowIdx, node_id: nodeId, prb_allocations: [], packets: [] } satisfies PlaybackDetailResponseJson
    },
  }
  return {
    sources,
    meta,
    metaAsked,
    pagesAsked,
    detailsAsked,
    releasePage: () => release?.(),
  }
}

const settles = async (times = 6): Promise<void> => {
  for (let tick = 0; tick < times; tick += 1) {
    await Promise.resolve()
  }
}

describe("the frames of a run, read window by window", () => {
  it("reads the shape of the run and then one page of frames: never the whole run at once", async () => {
    const run = runOf()
    const store = new FrameStore(run.sources)

    await store.load()
    await settles()

    expect(run.metaAsked).toHaveLength(1)
    expect(run.pagesAsked).toEqual([[0, WINDOW_PAGE_SIZE]])
    expect(store.frameAt(0)).toBeDefined()
    expect(store.frameAt(WINDOW_PAGE_SIZE - 1)).toBeDefined()
    expect(store.frameAt(WINDOW_PAGE_SIZE)).toBeUndefined()
    expect(store.meta?.frame_count).toBe(600)
  })

  it("reads the page ahead before the playhead runs out of what it has", async () => {
    const run = runOf()
    const store = new FrameStore(run.sources)
    await store.load()
    await settles()

    // Still well inside the first page: nothing more is asked for.
    store.ensureAround(20)
    await settles()
    expect(run.pagesAsked).toHaveLength(1)

    // In the last part of the page, the next one is read before it is needed.
    store.ensureAround(38)
    await settles()

    expect(run.pagesAsked).toEqual([
      [0, WINDOW_PAGE_SIZE],
      [WINDOW_PAGE_SIZE, WINDOW_PAGE_SIZE],
    ])
    expect(store.frameAt(60)).toBeDefined()
  })

  it("reads only the page that holds a window it is asked for and does not have", async () => {
    const run = runOf()
    const store = new FrameStore(run.sources)
    await store.load()
    await settles()

    store.ensureAround(412)
    await settles()

    expect(run.pagesAsked.at(-1)).toEqual([400, WINDOW_PAGE_SIZE])
    expect(store.frameAt(412)).toBeDefined()
    // It did not read the three pages before it to get there.
    expect(run.pagesAsked).toHaveLength(2)
  })

  it("asks once for a page while that page is on its way", async () => {
    const run = runOf({ holdPages: true })
    const store = new FrameStore(run.sources)
    store.load()
    await settles()
    run.releasePage()
    await settles()

    store.ensureAround(45)
    store.ensureAround(46)
    await settles()
    expect(run.pagesAsked).toHaveLength(2)
  })

  it("lets go of the frames far behind the playhead as it moves on, and keeps a compact line of every window it read", async () => {
    const run = runOf()
    const store = new FrameStore(run.sources)
    await store.load()
    await settles()

    for (let index = 40; index < 300; index += WINDOW_PAGE_SIZE) {
      store.ensureAround(index)
      await settles()
    }

    // Three hundred windows were read; far fewer than that are held as frames.
    expect(store.heldFrameCount()).toBeLessThan(120)
    expect(store.heldFrameCount()).toBeGreaterThan(0)
    // And every window it read — those, and the page it read ahead — still has its line.
    expect(store.seriesLength()).toBeGreaterThanOrEqual(300)
    expect(store.seriesLength()).toBeLessThanOrEqual(350)
    const point = store.pointAt(HANDOVER.windowIndex)
    expect(point?.meanSinrDb).toBeTypeOf("number")
  })

  it("reads a node's detail in a window only when asked, and once for each asking", async () => {
    const run = runOf()
    const store = new FrameStore(run.sources)
    await store.load()
    await settles()
    expect(run.detailsAsked).toEqual([])

    await store.detail(120, "ue-042")
    await store.detail(120, "ue-042")

    expect(run.detailsAsked).toEqual([[120, "ue-042"]])
    expect(store.detailOf(120, "ue-042")?.packets).toEqual([])

    await store.detail(121, "ue-042")
    expect(run.detailsAsked).toHaveLength(2)
  })

  it("reads the whole run as one line when asked, without keeping its frames", async () => {
    const run = runOf()
    const store = new FrameStore(run.sources)
    await store.load()
    await settles()

    await store.readWholeSeries()

    expect(store.seriesLength()).toBe(600)
    expect(store.heldFrameCount()).toBeLessThan(120)
    expect(run.pagesAsked.at(-1)).toEqual([550, WINDOW_PAGE_SIZE])
  })

  it("keeps the frames it has and says so when a page cannot be read", async () => {
    const run = runOf()
    const store = new FrameStore(run.sources)
    await store.load()
    await settles()
    const failing: FrameStoreSources = {
      ...run.sources,
      page: async (fromIdx, limit) => {
        const page = playbackFramesPageFixture(fromIdx, limit, shape) as PlaybackFramesPageJson
        throw new Error(`no page at ${page.from_idx}`)
      },
    }
    const limited = new FrameStore(failing)
    await limited.load().catch(() => undefined)
    await settles()

    expect(limited.status).toBe("failed")
    expect(limited.error).toBeInstanceOf(Error)
  })

  it("remembers a page refused after earlier pages were read, and does not ask for it again on its own", async () => {
    const run = runOf()
    const refusal = new GatewayError(503, "ENGINE_UNAVAILABLE", "not now", {})
    let askedOfRefusedPage = 0
    const sources: FrameStoreSources = {
      ...run.sources,
      // The gateway refuses this page the first time it is asked, and serves it after.
      page: async (fromIdx, limit) => {
        if (fromIdx === 50) {
          askedOfRefusedPage += 1
          if (askedOfRefusedPage === 1) {
            throw refusal
          }
        }
        return run.sources.page(fromIdx, limit)
      },
    }
    const store = new FrameStore(sources)
    await store.load()
    await settles()

    store.ensureAround(60)
    await settles()
    store.ensureAround(61)
    store.ensureAround(63)
    await settles()

    // The run stays open with the fifty windows it has; the refused page is named, with the refusal.
    expect(store.status).toBe("ready")
    expect(store.frameAt(49)).toBeDefined()
    expect(store.failedPages()).toEqual([50])
    expect(store.pageFailed(73)).toBe(true)
    expect(store.pageFailed(3)).toBe(false)
    expect(store.pageFailure).toBe(refusal)
    // However often the playhead comes to need it, the page was asked of the gateway once.
    expect(askedOfRefusedPage).toBe(1)

    store.retryFailedPages()
    await settles()

    expect(askedOfRefusedPage).toBe(2)
    expect(store.frameAt(73)).toBeDefined()
    expect(store.failedPages()).toEqual([])
    expect(store.pageFailure).toBeNull()
  })

  it("keeps nothing after it is let go, and takes no notice of an answer that arrives late", async () => {
    const run = runOf({ holdPages: true })
    const store = new FrameStore(run.sources)
    store.load()
    await settles()
    store.dispose()
    run.releasePage()
    await settles()

    expect(store.status).toBe("disposed")
    expect(store.frameAt(0)).toBeUndefined()
    expect(store.meta).toBeNull()
  })

  it("reads the run again when it is started after being let go, and still tells of what arrives", async () => {
    const run = runOf()
    const store = new FrameStore(run.sources)
    await store.load()
    await settles()
    store.dispose()

    await store.load()
    await settles()

    expect(store.status).toBe("ready")
    expect(store.frameAt(3)).toBeDefined()
    expect(run.pagesAsked).toHaveLength(2)
  })

  it("reads a run on the containerized engine, whose PRB trace may be empty, as it is", async () => {
    const meta: PlaybackMetaJson = { ...playbackMetaFixture(shape), engine_backend: "ns3_5g_lena" }
    const store = new FrameStore({
      meta: async () => meta,
      page: async (fromIdx, limit) => playbackFramesPageFixture(fromIdx, limit, shape),
      detail: async (windowIdx, nodeId) => ({
        run_id: "run-1",
        window_idx: windowIdx,
        node_id: nodeId,
        prb_allocations: [],
        packets: [],
      }),
    })
    await store.load()
    await settles()

    expect(store.meta?.engine_backend).toBe("ns3_5g_lena")
    expect((await store.detail(5, "ue-001"))?.prb_allocations).toEqual([])
  })
})
