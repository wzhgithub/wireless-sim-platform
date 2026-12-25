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
    for (const path of ["/api/v1/twin/terminology", "/api/v1/twin/engines", "/api/v1/twin/venues"]) {
      gateway.answer("GET", path, (request) => ({ status: 200, body: { path: request.path } }))
    }
    const client = new GatewayClient({ fetch: gateway.fetch })

    await expect(fetchTerminologyProfiles(client)).resolves.toEqual({ path: "/api/v1/twin/terminology" })
    await expect(fetchEngineBackends(client)).resolves.toEqual({ path: "/api/v1/twin/engines" })
    await expect(fetchTwinVenues(client)).resolves.toEqual({ path: "/api/v1/twin/venues" })
  })

  it("reads one version of one venue where the gateway keeps it: under the venue, by its version", async () => {
    const gateway = new FakeGateway()
    // The gateway's route for a venue document; nothing else answers for a venue.
    const VENUE_DOCUMENT = "/api/v1/twin/venues/lab-studio/versions/2.0.0"
    gateway.answer("GET", VENUE_DOCUMENT, () => ({ status: 200, body: { venue: { venue_id: "lab-studio" } } }))
    const client = new GatewayClient({ fetch: gateway.fetch })

    await expect(fetchTwinVenue(client, "lab-studio", "2.0.0")).resolves.toEqual({ venue: { venue_id: "lab-studio" } })

    // Exactly one request, to exactly that address: the stand-in answers anything else with a 404.
    expect(gateway.requests.map((request) => request.path)).toEqual([VENUE_DOCUMENT])
  })

  it("sends a venue's id and version as path values, so that one naming a slash or a space asks for that venue only", async () => {
    const gateway = new FakeGateway()
    const client = new GatewayClient({ fetch: gateway.fetch })

    await fetchTwinVenue(client, "lab/1", "2 0.0").catch(() => undefined)

    expect(gateway.requests[0]?.path).toBe("/api/v1/twin/venues/lab%2F1/versions/2%200.0")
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

  /** A realtime event as the platform took it in: what a subscription sends, one message each. */
  const EVENT_RECORD = {
    stream_id: "site-lab-01",
    index: 182,
    event: {
      event_id: "evt-000182",
      seq: 182,
      timestamp_utc: "2026-12-25T10:30:00.100Z",
      object_id: "dog-01",
      interface_id: "rf0",
      event_type: "kinematics",
      payload: { position_m: [8.25, 3.4, 0.5] },
    },
    node_id: "dog-01",
    interface_id: "rf0",
    status: "live",
    source_kind: "live_field",
    event_time_utc: "2026-12-25T10:30:00.100Z",
    ingested_at_utc: "2026-12-25T10:30:00.250Z",
    sim_time_s: null,
    out_of_order: false,
  }

  /** What the ingest socket answers a pushed batch with. */
  const INGEST_RESULT = { stream_id: "site-lab-01", received: 3, live: 2, stale: 1, future: 0, rejected: 0, rejections: [] }

  function openedStream(
    onMessage: (message: unknown) => void,
    onRefusal?: (envelope: unknown) => void,
    path = "/api/v1/realtime/streams/site-lab-01/subscribe",
  ) {
    const statuses: string[] = []
    const connection = connectRealtimeStream(
      path,
      { onMessage, onStatus: (status) => statuses.push(status), onRefusal },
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

  it("hands a subscription each event the platform took in, as it sends them: one record a message", () => {
    const received: unknown[] = []
    const { socket } = openedStream((message) => received.push(message))

    socket.onmessage?.({ data: JSON.stringify(EVENT_RECORD) })

    expect(received).toEqual([EVENT_RECORD])
  })

  it("hands a collector the result of the batch it pushed", () => {
    const received: unknown[] = []
    const { socket } = openedStream((message) => received.push(message), undefined, "/api/v1/realtime/streams/site-lab-01/ingest")

    socket.onmessage?.({ data: JSON.stringify(INGEST_RESULT) })

    expect(received).toEqual([INGEST_RESULT])
  })

  it("tells the page of a refusal the socket answered, apart from the stream's messages", () => {
    const received: unknown[] = []
    const refusals: unknown[] = []
    const { socket } = openedStream((message) => received.push(message), (envelope) => refusals.push(envelope), "/api/v1/realtime/streams/site-lab-01/ingest")

    socket.onmessage?.({
      data: JSON.stringify({ error_code: "REALTIME_BATCH_TOO_LARGE", message: "a batch holds at most 5000 events", details: { limit: 5000 } }),
    })

    expect(refusals).toEqual([
      { error_code: "REALTIME_BATCH_TOO_LARGE", message: "a batch holds at most 5000 events", details: { limit: 5000 } },
    ])
    expect(received).toEqual([])
  })

  it.each([
    ["an array", [1, 2]],
    ["an empty object", {}],
    ["an object with only a stream id", { stream_id: "site-lab-01" }],
    ["a batch of another version of the IDL", { schema_version: "2.0", stream_id: "site-lab-01", events: [] }],
    ["a batch whose events are not a list", { schema_version: "1.0", stream_id: "site-lab-01", events: "none" }],
    ["a record without the platform's marks", { ...EVENT_RECORD, status: "perhaps" }],
    ["a snapshot without its entities", { stream_id: "site-lab-01", received: 4 }],
    ["a result whose counts disagree", { ...INGEST_RESULT, received: 9 }],
    ["a bare word", '"hello"'],
    ["nothing", "null"],
    ["text that is not JSON", "not json"],
  ])("drops %s, since nothing can be made of it", (_what, payload) => {
    const received: unknown[] = []
    const refusals: unknown[] = []
    const { socket } = openedStream((message) => received.push(message), (envelope) => refusals.push(envelope))

    socket.onmessage?.({ data: typeof payload === "string" ? payload : JSON.stringify(payload) })

    expect(received).toEqual([])
    expect(refusals).toEqual([])
  })

  it("says so when the stream ends or fails, and a message that is not JSON is dropped without taking the page down", () => {
    const received: unknown[] = []
    const { socket, statuses } = openedStream((message) => received.push(message))

    socket.onopen?.()
    socket.onmessage?.({ data: "not json" })
    const snapshot = {
      stream_id: "site-lab-01",
      source_kind: "live_field",
      enabled: true,
      received: 0,
      live: 0,
      stale: 0,
      future: 0,
      rejected: 0,
      last_event_timestamp_utc: null,
      last_ingested_at_utc: null,
      entities: [],
    }
    socket.onmessage?.({ data: JSON.stringify(snapshot) })
    socket.onerror?.()
    socket.onclose?.()

    expect(received).toEqual([snapshot])
    expect(statuses).toEqual(["connecting", "open", "failed", "closed"])
  })
})
