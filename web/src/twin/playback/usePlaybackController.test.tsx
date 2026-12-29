import { act, renderHook } from "@testing-library/react"
import { StrictMode } from "react"
import type { ReactNode } from "react"
import { afterEach, describe, expect, it } from "vitest"
import { GatewayError } from "../../api/gatewayClient"
import { SessionProvider } from "../../session/SessionContext"
import { FakeGateway } from "../../testing/fakeGateway"
import { playbackFramesPageFixture, playbackMetaFixture } from "../api/twinFixtures"
import { motionPreferred } from "./playbackFixtures"
import { playbackOptionsFromSearch, usePlaybackController } from "./usePlaybackController"

const shape = { stationCount: 2, terminalCount: 4 }

function serveRun(gateway: FakeGateway): void {
  gateway.answer("GET", "/api/v1/twin/runs/run-1/playback/meta", () => ({ status: 200, body: playbackMetaFixture(shape) }))
  gateway.answer("GET", "/api/v1/twin/runs/run-1/playback/frames", (request) => {
    const url = new URL(request.path, "https://console.local")
    return {
      status: 200,
      body: playbackFramesPageFixture(Number(url.searchParams.get("from_idx")), Number(url.searchParams.get("limit")), shape),
    }
  })
  gateway.answer("GET", "/api/v1/twin/runs/run-1/playback/detail", (request) => {
    const url = new URL(request.path, "https://console.local")
    return {
      status: 200,
      body: { run_id: "run-1", window_idx: Number(url.searchParams.get("window_idx")), node_id: url.searchParams.get("node_id"), prb_allocations: [], packets: [] },
    }
  })
}

async function settled<T>(result: { readonly current: T }, ready: (value: T) => boolean): Promise<T> {
  for (let tick = 0; tick < 40 && !ready(result.current); tick += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
  }
  return result.current
}

describe("the playback of a run in a page", () => {
  // Each case here is about what is read and where the playhead is put. That the playback plays
  // by itself is the matter of the cases after them, so each of these says not to.
  it("reads the run through the console's client: its shape, a page of frames, and a node's detail when asked", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    const { result } = renderHook(() => usePlaybackController("run-1", { autoplay: false }), {
      wrapper: ({ children }: { readonly children: ReactNode }) => <SessionProvider fetch={gateway.fetch}>{children}</SessionProvider>,
    })

    const ready = await settled(result, (playback) => playback.frame !== null)
    expect(ready.meta?.run_id).toBe("run-1")
    expect(ready.frame?.window_index).toBe(0)

    act(() => {
      result.current.selectNode("ue-002")
      result.current.seek(12)
    })
    act(() => result.current.openDetail())
    const drilled = await settled(result, (playback) => playback.detail !== null)
    expect(drilled.detail?.node_id).toBe("ue-002")
    expect(drilled.detail?.window_idx).toBe(120)

    // Exactly four requests: the run's shape, its first page of frames, the page holding the
    // window the playhead was put at, and the node's detail. Of six hundred windows, a hundred
    // were read — never the whole run.
    const sent = gateway.requests.map((request) => request.path).filter((path) => path.includes("/playback/"))
    expect(sent).toEqual([
      "/api/v1/twin/runs/run-1/playback/meta",
      "/api/v1/twin/runs/run-1/playback/frames?from_idx=0&limit=50",
      "/api/v1/twin/runs/run-1/playback/frames?from_idx=100&limit=50",
      "/api/v1/twin/runs/run-1/playback/detail?window_idx=120&node_id=ue-002",
    ])
  })

  it("follows a click on an event marker to the moment it marks", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    const { result } = renderHook(() => usePlaybackController("run-1", { autoplay: false }), {
      wrapper: ({ children }: { readonly children: ReactNode }) => <SessionProvider fetch={gateway.fetch}>{children}</SessionProvider>,
    })
    await settled(result, (playback) => playback.frame !== null)

    act(() => result.current.seekToEvent(result.current.meta?.events[1] ?? null))

    expect(result.current.simTimeS).toBe(15)
    expect(result.current.frameIndex).toBe(150)
  })

  it.each([
    [401, "UNAUTHENTICATED"],
    [403, "FORBIDDEN"],
    [404, "RESOURCE_NOT_FOUND"],
    [503, "ENGINE_UNAVAILABLE"],
  ])("hands a %s from the gateway to the page as one typed error, with nothing to show", async (status, code) => {
    const gateway = new FakeGateway()
    gateway.answer("GET", "/api/v1/twin/runs/run-1/playback/meta", () => ({ status, body: { error_code: code, message: "no run", details: {} } }))
    const { result } = renderHook(() => usePlaybackController("run-1", { autoplay: false }), {
      wrapper: ({ children }: { readonly children: ReactNode }) => <SessionProvider fetch={gateway.fetch}>{children}</SessionProvider>,
    })

    const failed = await settled(result, (playback) => playback.status === "failed")

    expect(failed.error).toBeInstanceOf(GatewayError)
    expect((failed.error as GatewayError).status).toBe(status)
    expect(failed.frame).toBeNull()
    // Nothing is played, and nothing is thrown, when there is nothing to play.
    expect(() => result.current.play()).not.toThrow()
    expect(result.current.playing).toBe(false)
  })

  it("reads another run when the page names another, letting the first go", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    gateway.answer("GET", "/api/v1/twin/runs/run-2/playback/meta", () => ({
      status: 200,
      body: { ...playbackMetaFixture({ ...shape, durationS: 10 }), run_id: "run-2" },
    }))
    gateway.answer("GET", "/api/v1/twin/runs/run-2/playback/frames", (request) => {
      const url = new URL(request.path, "https://console.local")
      return { status: 200, body: playbackFramesPageFixture(Number(url.searchParams.get("from_idx")), Number(url.searchParams.get("limit")), { ...shape, durationS: 10 }) }
    })
    const { result, rerender } = renderHook(({ runId }: { readonly runId: string }) => usePlaybackController(runId, { autoplay: false }), {
      initialProps: { runId: "run-1" },
      wrapper: ({ children }: { readonly children: ReactNode }) => <SessionProvider fetch={gateway.fetch}>{children}</SessionProvider>,
    })
    await settled(result, (playback) => playback.frame !== null)
    expect(result.current.durationS).toBe(60)

    rerender({ runId: "run-2" })

    const second = await settled(result, (playback) => playback.durationS === 10 && playback.frame !== null)
    expect(second.meta?.run_id).toBe("run-2")
    expect(second.frameIndex).toBe(0)
  })
})

/** The session provider a page gives the hook, over one gateway. */
function inSession(gateway: FakeGateway) {
  return ({ children }: { readonly children: ReactNode }) => <SessionProvider fetch={gateway.fetch}>{children}</SessionProvider>
}

describe("how the playback of a run starts in a page", () => {
  afterEach(() => {
    // The address is the page's again, with nothing said of how a run starts.
    window.history.replaceState(null, "", "/")
    motionPreferred(false)
  })

  it("plays by itself once the run's first frame has arrived, and is set to start over at the end", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    const { result } = renderHook(() => usePlaybackController("run-1"), { wrapper: inSession(gateway) })

    const playing = await settled(result, (playback) => playback.frame !== null && playback.playing)

    expect(playing.frame?.window_index).toBe(0)
    expect(playing.playing).toBe(true)
    expect(playing.loop).toBe(true)
  })

  it("does not play by itself when the person asks the browser for less motion", async () => {
    motionPreferred(true)
    const gateway = new FakeGateway()
    serveRun(gateway)
    const { result } = renderHook(() => usePlaybackController("run-1"), { wrapper: inSession(gateway) })

    const still = await settled(result, (playback) => playback.frame !== null)

    expect(still.playing).toBe(false)
    expect(still.loop).toBe(true)
  })

  it("does not play by itself, and does not start over, when the page says so", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    const { result } = renderHook(() => usePlaybackController("run-1", { autoplay: false, loop: false }), {
      wrapper: inSession(gateway),
    })

    const still = await settled(result, (playback) => playback.frame !== null)

    expect(still.playing).toBe(false)
    expect(still.loop).toBe(false)
  })

  it("plays by itself when the page is mounted again over the same run after being let go, as a browser in development does", async () => {
    const gateway = new FakeGateway()
    serveRun(gateway)
    const { result } = renderHook(() => usePlaybackController("run-1"), {
      wrapper: ({ children }: { readonly children: ReactNode }) => (
        <StrictMode>
          <SessionProvider fetch={gateway.fetch}>{children}</SessionProvider>
        </StrictMode>
      ),
    })

    // The run is opened once more by the strict mode of development, over the same playback.
    const opened = await settled(result, (playback) => playback.frame !== null && playback.playing)

    expect(opened.frame?.window_index).toBe(0)
    expect(opened.playing).toBe(true)
  })
})

describe("how a run's address says the run starts", () => {
  afterEach(() => {
    window.history.replaceState(null, "", "/")
  })

  it("is read from the address's two names, each as a yes or a no", () => {
    expect(playbackOptionsFromSearch("?preset=overview&autoplay=0&loop=1&pip=false")).toEqual({ autoplay: false, loop: true })
    expect(playbackOptionsFromSearch("?autoplay=true&loop=off")).toEqual({ autoplay: true, loop: false })

    // A name on its own is a yes; a value said another way is no answer; nothing else is read.
    expect(playbackOptionsFromSearch("?autoplay")).toEqual({ autoplay: true })
    expect(playbackOptionsFromSearch("?autoplay=maybe&loop=")).toEqual({ loop: true })
    expect(playbackOptionsFromSearch("?run_id=run-1&preset=overview")).toEqual({})
    expect(playbackOptionsFromSearch("")).toEqual({})
  })

  it("is followed where the page says nothing of its own", async () => {
    window.history.replaceState(null, "", "/?autoplay=0")
    const gateway = new FakeGateway()
    serveRun(gateway)
    const { result } = renderHook(() => usePlaybackController("run-1"), { wrapper: inSession(gateway) })

    const still = await settled(result, (playback) => playback.frame !== null)

    expect(still.playing).toBe(false)
    // What the address leaves unsaid is the playback's own default.
    expect(still.loop).toBe(true)
  })

  it("gives way, name by name, to what the page says of its own", async () => {
    window.history.replaceState(null, "", "/?autoplay=1&loop=0")
    const gateway = new FakeGateway()
    serveRun(gateway)
    const { result } = renderHook(() => usePlaybackController("run-1", { loop: true }), { wrapper: inSession(gateway) })

    const opened = await settled(result, (playback) => playback.frame !== null && playback.playing)

    expect(opened.playing).toBe(true)
    expect(opened.loop).toBe(true)
  })
})
