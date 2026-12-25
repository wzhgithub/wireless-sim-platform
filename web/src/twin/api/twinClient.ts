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
  ErrorEnvelopeJson,
  PlaybackDetailResponseJson,
  PlaybackFramesPageJson,
  PlaybackMetaJson,
  RealtimeEventBatchJson,
  RealtimeEventRecordJson,
  RealtimeIngestResultJson,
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
  return `${VENUES_PATH}/${encodeURIComponent(venueId)}/versions/${encodeURIComponent(version)}`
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

/**
 * What a stream's socket carries. A subscription sends each event the platform took in, one
 * record a message. A collector's socket answers each batch it pushes with what the platform made
 * of it. A batch of events, or the stream as it stands, is carried too, as the IDL's envelope
 * and the stream's snapshot are what the platform keeps of a stream.
 */
export type RealtimeStreamMessage =
  | RealtimeEventRecordJson
  | RealtimeIngestResultJson
  | RealtimeEventBatchJson
  | RealtimeStreamSnapshotJson

export interface RealtimeStreamHandlers {
  readonly onMessage: (message: RealtimeStreamMessage) => void
  /** Told as the subscription stands: when it opens, and when it fails or ends. */
  readonly onStatus?: (status: RealtimeSocketStatus) => void
  /** Told of a refusal the socket answered as text: the gateway's error envelope, which is no message of the stream. */
  readonly onRefusal?: (envelope: ErrorEnvelopeJson) => void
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
 * stream sends is read as JSON, and handed to `onMessage` when it is one of the shapes the
 * platform sends on a stream's socket — or to `onRefusal` when it is the gateway's refusal of
 * what was pushed. Anything else is dropped, since one malformed message must not end the
 * subscription. The page ends it with `close`.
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
    const parsed = readMessage(event.data)
    if (parsed?.kind === "message") {
      handlers.onMessage(parsed.message)
    } else if (parsed?.kind === "refusal") {
      handlers.onRefusal?.(parsed.envelope)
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

/** What one message of a stream's socket was read as. */
type ReadMessage =
  | { readonly kind: "message"; readonly message: RealtimeStreamMessage }
  | { readonly kind: "refusal"; readonly envelope: ErrorEnvelopeJson }

/**
 * Reads one message of a stream's socket. A message is taken only when it has the shape of one
 * of the things the platform sends on these sockets, told apart by the fields each alone has:
 * nothing else is handed to the page as if it were an event or a result.
 */
function readMessage(data: unknown): ReadMessage | null {
  if (typeof data !== "string") {
    return null
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(data)
  } catch {
    return null
  }
  const envelope = errorEnvelopeOf(parsed)
  if (envelope !== null) {
    return { kind: "refusal", envelope }
  }
  const message = ingestResultOf(parsed) ?? eventRecordOf(parsed) ?? eventBatchOf(parsed) ?? streamSnapshotOf(parsed)
  return message === null ? null : { kind: "message", message }
}

// -- telling the socket's messages apart by their shape ------------------------------------

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value)
const isText = (value: unknown): value is string => typeof value === "string"
const isCount = (value: unknown): value is number => typeof value === "number" && Number.isInteger(value) && value >= 0
const isListOf = (value: unknown, member: (item: unknown) => boolean): value is unknown[] =>
  Array.isArray(value) && value.every(member)
const isOneOf =
  <Word extends string>(words: readonly Word[]) =>
  (value: unknown): value is Word =>
    isText(value) && (words as readonly string[]).includes(value)

const EVENT_TYPES = ["kinematics", "rf_measurement", "link_topology", "fault_or_jammer", "node_status"] as const
const EVENT_STATUSES = ["live", "stale", "future", "rejected"] as const
const SOURCE_KINDS = ["live_field", "replay"] as const

/** Whether `value` is one Realtime Event as a collector wrote it. */
function isEvent(value: unknown): boolean {
  if (!isObject(value) || !isText(value.event_id) || !isCount(value.seq) || !isText(value.timestamp_utc)) {
    return false
  }
  if (!isText(value.object_id) || !isOneOf(EVENT_TYPES)(value.event_type) || !isObject(value.payload)) {
    return false
  }
  return value.interface_id === null || isText(value.interface_id)
}

/** A Realtime Event as the platform took it in, if `value` is one. */
function eventRecordOf(value: unknown): RealtimeEventRecordJson | null {
  if (
    !isObject(value) ||
    !isText(value.stream_id) ||
    !isCount(value.index) ||
    !isEvent(value.event) ||
    !isText(value.node_id) ||
    !isOneOf(EVENT_STATUSES)(value.status) ||
    !isOneOf(SOURCE_KINDS)(value.source_kind) ||
    !isText(value.event_time_utc) ||
    !isText(value.ingested_at_utc) ||
    typeof value.out_of_order !== "boolean"
  ) {
    return null
  }
  if (value.interface_id !== null && !isText(value.interface_id)) {
    return null
  }
  if (value.sim_time_s !== null && typeof value.sim_time_s !== "number") {
    return null
  }
  return value as unknown as RealtimeEventRecordJson
}

/** What the platform made of one pushed batch, if `value` is that: its four statuses account for every event. */
function ingestResultOf(value: unknown): RealtimeIngestResultJson | null {
  if (!isObject(value) || !isText(value.stream_id) || !isCount(value.received) || !isListOf(value.rejections, isObject)) {
    return null
  }
  const counted = ["live", "stale", "future", "rejected"]
  const statuses = counted.map((status) => (value[status] === undefined ? 0 : value[status]))
  if (!statuses.every(isCount) || (statuses as number[]).reduce((sum, count) => sum + count, 0) !== value.received) {
    return null
  }
  return value as unknown as RealtimeIngestResultJson
}

/** A batch of events under the one version of the IDL the platform reads, if `value` is that. */
function eventBatchOf(value: unknown): RealtimeEventBatchJson | null {
  if (!isObject(value) || value.schema_version !== "1.0" || !isText(value.stream_id) || !isListOf(value.events, isEvent)) {
    return null
  }
  return value as unknown as RealtimeEventBatchJson
}

/** A stream as it stands, if `value` is that. */
function streamSnapshotOf(value: unknown): RealtimeStreamSnapshotJson | null {
  if (!isObject(value) || !isText(value.stream_id) || !isCount(value.received) || !isListOf(value.entities, isObject)) {
    return null
  }
  return value as unknown as RealtimeStreamSnapshotJson
}

/** The gateway's refusal of what was pushed, if `value` is that. */
function errorEnvelopeOf(value: unknown): ErrorEnvelopeJson | null {
  if (!isObject(value) || !isText(value.error_code) || !isText(value.message)) {
    return null
  }
  const details = value.details === undefined ? {} : value.details
  return isObject(details) ? { error_code: value.error_code, message: value.message, details } : null
}
