import { afterEach, describe, expect, it, vi } from "vitest"
import { GatewayClient, GatewayError, GatewayUnreachableError, NotSignedInError } from "../../api/gatewayClient"
import { FakeGateway } from "../../testing/fakeGateway"
import {
  connectRealtimeStream,
  fetchEngineBackends,
  fetchPlaybackDetail,
  fetchPlaybackFrames,
  fetchPlaybackMeta,
  fetchTerminologyProfiles,
  fetchTwinVenue,
  fetchTwinVenues,
  realtimeStreamUrl,
} from "./twinClient"

const RUN_ID = "run-1"

// The client's own text, read as the build would read it. A glob takes only a literal pattern.
const CLIENT_SOURCE: string = Object.values(
  import.meta.glob<string>("./twinClient.ts", { query: "?raw", import: "default", eager: true }),
)[0] ?? ""

function refusal(status: number, code: string, message: string) {
  return { status, body: { error_code: code, message, details: {} } }
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe("the twin client's paths", () => {
  it("reads a run's playback in its three tiers: the meta, a page of frames, and one node's detail", async () => {
    const gateway = new FakeGateway()
    gateway.answer("GET", `/api/v1/twin/runs/${RUN_ID}/playback/meta`, () => ({ status: 200, body: { tier: "meta" } }))
    gateway.answer("GET", `/api/v1/twin/runs/${RUN_ID}/playback/frames`, (request) => ({
      status: 200,
      body: { tier: "frames", path: request.path },
    }))
    gateway.answer("GET", `/api/v1/twin/runs/${RUN_ID}/playback/detail`, (request) => ({
      status: 200,
      body: { tier: "detail", path: request.path },
    }))
    const client = new GatewayClient({ fetch: gateway.fetch })

    await expect(fetchPlaybackMeta(client, RUN_ID)).resolves.toEqual({ tier: "meta" })
    await expect(fetchPlaybackFrames(client, RUN_ID, { fromIdx: 0, limit: 50 })).resolves.toEqual({
      tier: "frames",
      path: `/api/v1/twin/runs/${RUN_ID}/playback/frames?from_idx=0&limit=50`,
    })
    // The detail is read for one node in one window; an id is sent as a query value, not as markup.
    await expect(
      fetchPlaybackDetail(client, RUN_ID, { windowIdx: 120, nodeId: "ue 042&x" }),
    ).resolves.toEqual({
      tier: "detail",
      path: `/api/v1/twin/runs/${RUN_ID}/playback/detail?window_idx=120&node_id=ue%20042%26x`,
    })
  })

  it("sends every request through the console's client: the same origin, with the session's credentials", async () => {
    const gateway = new FakeGateway()
    gateway.answer("GET", `/api/v1/twin/runs/${RUN_ID}/playback/meta`, () => ({ status: 200, body: {} }))
    const client = new GatewayClient({ fetch: gateway.fetch })

    await fetchPlaybackMeta(client, RUN_ID)

    const request = gateway.requests[0]
    expect(request?.path).toBe(`/api/v1/twin/runs/${RUN_ID}/playback/meta`)
    expect(request?.credentials).toBe("include")
  })

  it("reads the terminology profiles, the engine backends and the venues where the gateway keeps them", async () => {
    const gateway = new FakeGateway()
    for (const path of [
      "/api/v1/twin/terminology",
      "/api/v1/twin/engines",
      "/api/v1/twin/venues",
      "/api/v1/twin/venues/lab-studio",
    ]) {
      gateway.answer("GET", path, (request) => ({ status: 200, body: { path: request.path } }))
    }
    const client = new GatewayClient({ fetch: gateway.fetch })

    await expect(fetchTerminologyProfiles(client)).resolves.toEqual({ path: "/api/v1/twin/terminology" })
    await expect(fetchEngineBackends(client)).resolves.toEqual({ path: "/api/v1/twin/engines" })
    await expect(fetchTwinVenues(client)).resolves.toEqual({ path: "/api/v1/twin/venues" })
    await expect(fetchTwinVenue(client, "lab-studio", "2.0.0")).resolves.toEqual({
      path: "/api/v1/twin/venues/lab-studio?version=2.0.0",
    })
  })
})

describe("the twin client's refusals", () => {
  const cases = [
    { status: 401, code: "UNAUTHENTICATED", message: "nobody is signed in" },
    { status: 403, code: "SITE_BOUNDARY_LOCKED", message: "the obstacle belongs to a Live Site" },
    { status: 404, code: "RESOURCE_NOT_FOUND", message: "no such run" },
    { status: 503, code: "ENGINE_UNAVAILABLE", message: "the engine image is not on this host" },
  ]

  for (const refusalCase of cases) {
    it(`hands on the gateway's ${refusalCase.status} as one typed error, with its code and message`, async () => {
      const gateway = new FakeGateway()
      gateway.answer("GET", `/api/v1/twin/runs/${RUN_ID}/playback/meta`, () =>
        refusal(refusalCase.status, refusalCase.code, refusalCase.message),
      )
      const client = new GatewayClient({ fetch: gateway.fetch })

      const error: unknown = await fetchPlaybackMeta(client, RUN_ID).catch((caught: unknown) => caught)

      expect(error).toBeInstanceOf(GatewayError)
      const gatewayError = error as GatewayError
      expect(gatewayError.status).toBe(refusalCase.status)
      expect(gatewayError.code).toBe(refusalCase.code)
      expect(gatewayError.message).toBe(refusalCase.message)
      // Only the one refusal that means "nobody is signed in" is marked as that.
      expect(error instanceof NotSignedInError).toBe(refusalCase.status === 401)
    })
  }

  it("hands on a dead network as the one error the console knows for it", async () => {
    const gateway = new FakeGateway()
    gateway.goDown()
    const client = new GatewayClient({ fetch: gateway.fetch })

    await expect(fetchPlaybackMeta(client, RUN_ID)).rejects.toBeInstanceOf(GatewayUnreachableError)
  })
})

describe("the realtime stream's address", () => {
  it("is the page's own origin: a page served over http subscribes over ws, and one over https over wss", () => {
    expect(realtimeStreamUrl("/api/v1/realtime/streams/site-lab-01/subscribe", { protocol: "http:", host: "gateway.local:8443" })).toBe(
      "ws://gateway.local:8443/api/v1/realtime/streams/site-lab-01/subscribe",
    )
    expect(realtimeStreamUrl("/api/v1/realtime/streams/site-lab-01/subscribe", { protocol: "https:", host: "gateway.local" })).toBe(
      "wss://gateway.local/api/v1/realtime/streams/site-lab-01/subscribe",
    )
  })

  it("names no host of its own", () => {
    expect(CLIENT_SOURCE).not.toMatch(/wss?:\/\/[a-z0-9]/i)
  })
})

describe("a realtime stream's subscription", () => {
  class FakeSocket {
    static last: FakeSocket | null = null
    readonly url: string
    sent: readonly string[] = []
    closedWith: number | null = null
    onopen: (() => void) | null = null
    onclose: (() => void) | null = null
    onerror: (() => void) | null = null
    onmessage: ((event: { data: string }) => void) | null = null

    constructor(url: string) {
      this.url = url
      FakeSocket.last = this
    }

    close(code?: number): void {
      this.closedWith = code ?? null
    }
  }

  function openedStream(onMessage: (message: unknown) => void) {
    const statuses: string[] = []
    const connection = connectRealtimeStream(
      "/api/v1/realtime/streams/site-lab-01/subscribe",
      { onMessage, onStatus: (status) => statuses.push(status) },
      // The stand-in stands where the browser's own socket does.
      { socket: (url) => new FakeSocket(url) as unknown as WebSocket },
    )
    const socket = FakeSocket.last
    if (socket === null) {
      throw new Error("no socket was made")
    }
    return { connection, socket, statuses }
  }

  it("opens on the page's own origin and hands each message to the page as what it carries", () => {
    const received: unknown[] = []
    const { socket, statuses } = openedStream((message) => received.push(message))

    expect(socket.url).toBe(`ws://${window.location.host}/api/v1/realtime/streams/site-lab-01/subscribe`)
    expect(statuses).toEqual(["connecting"])

    socket.onopen?.()
    socket.onmessage?.({
      data: JSON.stringify({ schema_version: "1.0", stream_id: "site-lab-01", events: [] }),
    })

    expect(statuses).toEqual(["connecting", "open"])
    expect(received).toEqual([{ schema_version: "1.0", stream_id: "site-lab-01", events: [] }])
  })

  it("closes the socket when the page lets go of it", () => {
    const { connection, socket } = openedStream(() => undefined)

    connection.close()

    expect(socket.closedWith).toBe(1000)
  })

  it("says so when the stream ends or fails, and a message that is not JSON is dropped without taking the page down", () => {
    const received: unknown[] = []
    const { socket, statuses } = openedStream((message) => received.push(message))

    socket.onopen?.()
    socket.onmessage?.({ data: "not json" })
    socket.onmessage?.({ data: JSON.stringify({ stream_id: "site-lab-01", entities: [] }) })
    socket.onerror?.()
    socket.onclose?.()

    expect(received).toEqual([{ stream_id: "site-lab-01", entities: [] }])
    expect(statuses).toEqual(["connecting", "open", "failed", "closed"])
  })
})
