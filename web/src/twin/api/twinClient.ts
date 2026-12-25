/**
 * The Digital Twin's door to the gateway: the paths its pages send to, the readers that answer
 * them as typed values, and the one subscription the console opens over a WebSocket.
 *
 * Every request goes through the console's own {@link GatewayClient.request}, so it carries the
 * session's credentials and the CSRF header, and every refusal comes back as one typed error
 * (`GatewayError`, `NotSignedInError` for a 401, `GatewayUnreachableError` when no answer
 * arrived). Nothing here reads an answer's fields: the types in `./types.ts` say what the gateway
 * answers, and a page shows what a refusal means.
 *
 * The subscription is opened on the page's own origin — the console is served by the gateway, so
 * the stream is reached where the page came from, over `ws:` or `wss:` as the page was served
 * over `http:` or `https:`. No host is written here.
 *
 * The routes below are the ones the twin pages open. A route of a page of a later slice (the
 * coverage fields, the algorithm benchmark, the job pipeline) is added here when that page
 * sends to it, so that this file stays the one place the twin's paths are named.
 */

import type { GatewayClient } from "../../api/gatewayClient"
import { runPath } from "../../results/runData"
import type {
  EngineBackendListResponseJson,
  PlaybackDetailResponseJson,
  PlaybackFramesPageJson,
  PlaybackMetaJson,
  RealtimeEventBatchJson,
  RealtimeStreamSnapshotJson,
  TerminologyProfileListResponseJson,
  TwinRunManifestJson,
  TwinVenueListResponseJson,
  TwinVenueResponseJson,
} from "./types"

// -- paths -----------------------------------------------------------------------

/** The shape of one run's playback routes. */
const playbackPath = (runId: string): string => `/api/v1/twin/runs/${encodeURIComponent(runId)}/playback`

/** GET: the shape of a run and its static cast, before the first frame. */
export function playbackMetaPath(runId: string): string {
  return `${playbackPath(runId)}/meta`
}

/** GET: one page of a run's frames, read from `from_idx`. */
export function playbackFramesPath(runId: string, query: { readonly fromIdx: number; readonly limit: number }): string {
  return `${playbackPath(runId)}/frames?from_idx=${query.fromIdx}&limit=${query.limit}`
}

/** GET: one node's Physical Resource Blocks and packets in one window. */
export function playbackDetailPath(
  runId: string,
  query: { readonly windowIdx: number; readonly nodeId: string },
): string {
  return `${playbackPath(runId)}/detail?window_idx=${query.windowIdx}&node_id=${encodeURIComponent(query.nodeId)}`
}

/** GET: every terminology profile the signed-in user may label the console with. */
export const TERMINOLOGY_PATH = "/api/v1/twin/terminology"

/** GET: every engine backend the platform knows, and whether this host can run it. */
export const ENGINES_PATH = "/api/v1/twin/engines"

/** GET: the venues the signed-in user may see. */
export const VENUES_PATH = "/api/v1/twin/venues"

/** GET: one version of one venue, with everything the viewport draws of it. */
export function twinVenuePath(venueId: string, version: string): string {
  return `${VENUES_PATH}/${encodeURIComponent(venueId)}?version=${encodeURIComponent(version)}`
}

const realtimeStreamPath = (streamId: string): string =>
  `/api/v1/realtime/streams/${encodeURIComponent(streamId)}`

/** WS: the channel a collector pushes a stream's events into. */
export function realtimeIngestPath(streamId: string): string {
  return `${realtimeStreamPath(streamId)}/ingest`
}

/** WS: the channel the console is sent a stream's events on. */
export function realtimeSubscribePath(streamId: string): string {
  return `${realtimeStreamPath(streamId)}/subscribe`
}

// -- readers ---------------------------------------------------------------------

/** A run's playback meta: its duration, its window, its frame count, its nodes and its events. */
export function fetchPlaybackMeta(client: GatewayClient, runId: string): Promise<PlaybackMetaJson> {
  return client.request<PlaybackMetaJson>("GET", playbackMetaPath(runId))
}

/** One page of a run's frames. A page holds `limit` frames or the rest of the run, whichever is fewer. */
export function fetchPlaybackFrames(
  client: GatewayClient,
  runId: string,
  query: { readonly fromIdx: number; readonly limit: number },
): Promise<PlaybackFramesPageJson> {
  return client.request<PlaybackFramesPageJson>("GET", playbackFramesPath(runId, query))
}

/** One node's detail in one window: read when a person drills into that node and window. */
export function fetchPlaybackDetail(
  client: GatewayClient,
  runId: string,
  query: { readonly windowIdx: number; readonly nodeId: string },
): Promise<PlaybackDetailResponseJson> {
  return client.request<PlaybackDetailResponseJson>("GET", playbackDetailPath(runId, query))
}

/** The terminology profiles: the platform's own, and the ones stored for the signed-in user. */
export function fetchTerminologyProfiles(client: GatewayClient): Promise<TerminologyProfileListResponseJson> {
  return client.request<TerminologyProfileListResponseJson>("GET", TERMINOLOGY_PATH)
}

/** The engine backends and whether this host can run each. */
export function fetchEngineBackends(client: GatewayClient): Promise<EngineBackendListResponseJson> {
  return client.request<EngineBackendListResponseJson>("GET", ENGINES_PATH)
}

/** The venues the signed-in user may see, one line for each version of each. */
export function fetchTwinVenues(client: GatewayClient): Promise<TwinVenueListResponseJson> {
  return client.request<TwinVenueListResponseJson>("GET", VENUES_PATH)
}

/** One version of one venue, as the gateway answers it with its digest. */
export function fetchTwinVenue(client: GatewayClient, venueId: string, version: string): Promise<TwinVenueResponseJson> {
  return client.request<TwinVenueResponseJson>("GET", twinVenuePath(venueId, version))
}

/** A run's manifest, with the fields the Digital Twin adds to it (its engine, its venue, its digests). */
export async function fetchTwinRunManifest(client: GatewayClient, runId: string): Promise<TwinRunManifestJson> {
  const answer = await client.request<{ readonly manifest: TwinRunManifestJson }>("GET", runPath(runId))
  return answer.manifest
}

// -- the subscription --------------------------------------------------------------

/** How a subscription stands: it is being opened, it is open, it failed, or it ended. */
export type RealtimeSocketStatus = "connecting" | "open" | "failed" | "closed"

/** What a subscription carries: a batch of the stream's events, or the stream as it stands. */
export type RealtimeStreamMessage = RealtimeEventBatchJson | RealtimeStreamSnapshotJson

export interface RealtimeStreamHandlers {
  readonly onMessage: (message: RealtimeStreamMessage) => void
  /** Told as the subscription stands: when it opens, and when it fails or ends. */
  readonly onStatus?: (status: RealtimeSocketStatus) => void
}

export interface RealtimeStreamOptions {
  /** Makes the socket: the browser's own, unless a test or another host gives its own. */
  readonly socket?: (url: string) => WebSocket
}

export interface RealtimeStreamConnection {
  /** Ends the subscription; the page hears nothing more of it. */
  close(): void
}

/** Where a page came from: enough of the browser's `location` to reach the same host again. */
export interface PageOrigin {
  readonly protocol: string
  readonly host: string
}

/** The address of a stream's channel on the page's own origin: `ws:` under `http:`, `wss:` under `https:`. */
export function realtimeStreamUrl(path: string, page: PageOrigin = window.location): string {
  const scheme = page.protocol === "https:" ? "wss:" : "ws:"
  return `${scheme}//${page.host}${path}`
}

/**
 * Subscribes to a realtime stream over a WebSocket on the page's own origin. Each message the
 * stream sends is read as JSON and handed to `onMessage`; a message that is not JSON is dropped,
 * since one malformed message must not end the subscription. The page ends it with `close`.
 */
export function connectRealtimeStream(
  path: string,
  handlers: RealtimeStreamHandlers,
  options: RealtimeStreamOptions = {},
): RealtimeStreamConnection {
  const report = (status: RealtimeSocketStatus): void => {
    handlers.onStatus?.(status)
  }
  report("connecting")
  let socket: WebSocket
  try {
    socket = (options.socket ?? ((url: string) => new WebSocket(url)))(realtimeStreamUrl(path))
  } catch {
    // The browser would not open the socket (the page's policy forbids it, say): the page is
    // told the stream ended, as it is of any other end.
    report("failed")
    report("closed")
    return { close: () => undefined }
  }
  socket.onopen = () => report("open")
  socket.onerror = () => report("failed")
  socket.onclose = () => report("closed")
  socket.onmessage = (event: MessageEvent<unknown>) => {
    const parsed = parseMessage(event.data)
    if (parsed !== null) {
      handlers.onMessage(parsed)
    }
  }
  return {
    close: () => {
      // The page asked for the end: the socket's own report of it would tell it nothing.
      socket.onopen = null
      socket.onmessage = null
      socket.onerror = null
      socket.onclose = null
      socket.close(1000)
    },
  }
}

function parseMessage(data: unknown): RealtimeStreamMessage | null {
  if (typeof data !== "string") {
    return null
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(data)
  } catch {
    return null
  }
  return typeof parsed === "object" && parsed !== null ? (parsed as RealtimeStreamMessage) : null
}
