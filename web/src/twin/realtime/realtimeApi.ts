/**
 * The Live Site's door to the gateway (feature 61): the Real-Time Event IDL v1 as its routes carry
 * it. A stream is configured by its Binding Map; events are pushed to it over HTTP; what the
 * platform made of them is read from the stream's state, its newest events and the rejections it
 * kept. The socket a page subscribes on is opened by the console's own `connectRealtimeStream`.
 *
 * Each request goes through the console's own {@link GatewayClient.request}, so it carries the
 * session's credentials and the CSRF header, and every refusal comes back as one typed error. A
 * stream of another user is not found (404), never refused, so that the answer does not say whose
 * it is. The pollers are an Administrator's alone: a poller makes the gateway send requests to an
 * address, so the gateway refuses anyone else with 403 and checks every address first.
 */

import type { GatewayClient } from "../../api/gatewayClient"
import type {
  RealtimeEventBatchJson,
  RealtimeEventRecordJson,
  RealtimeIngestResultJson,
  RealtimePollerConfigJson,
  RealtimePollerResponseJson,
  RealtimeStreamConfigJson,
  RealtimeStreamListResponseJson,
  RealtimeStreamResponseJson,
  RealtimeStreamSnapshotJson,
  RejectedRealtimeEventJson,
} from "../api/types"

export const REALTIME_STREAMS_PATH = "/api/v1/realtime/streams"
export const REALTIME_POLLERS_PATH = "/api/v1/realtime/pollers"

const streamPath = (streamId: string): string => `${REALTIME_STREAMS_PATH}/${encodeURIComponent(streamId)}`

/** The realtime streams the signed-in user may read. */
export function fetchStreams(client: GatewayClient): Promise<RealtimeStreamListResponseJson> {
  return client.request<RealtimeStreamListResponseJson>("GET", REALTIME_STREAMS_PATH)
}

/** Configures a stream: a new one, or one the user may read written again. */
export function saveStream(client: GatewayClient, config: RealtimeStreamConfigJson): Promise<RealtimeStreamResponseJson> {
  return client.request<RealtimeStreamResponseJson>("POST", REALTIME_STREAMS_PATH, { config })
}

/** A stream as it stands: its nodes, how many events it has taken in, and when the last one came. */
export function fetchStreamSnapshot(client: GatewayClient, streamId: string): Promise<RealtimeStreamSnapshotJson> {
  return client.request<RealtimeStreamSnapshotJson>("GET", `${streamPath(streamId)}/snapshot`)
}

/** Pushes a batch of events over HTTP. Within a push every event stands alone: a malformed one is refused on its own. */
export function pushEvents(client: GatewayClient, streamId: string, batch: RealtimeEventBatchJson): Promise<RealtimeIngestResultJson> {
  return client.request<RealtimeIngestResultJson>("POST", `${streamPath(streamId)}/events`, batch)
}

/** The newest events a stream took in, oldest first. */
export function fetchStreamEvents(client: GatewayClient, streamId: string, limit = 100): Promise<RealtimeEventRecordJson[]> {
  return client.request<RealtimeEventRecordJson[]>("GET", `${streamPath(streamId)}/events?limit=${limit}`)
}

/** The newest events a stream refused, each with its reason. */
export function fetchRejections(client: GatewayClient, streamId: string, limit = 100): Promise<RejectedRealtimeEventJson[]> {
  return client.request<RejectedRealtimeEventJson[]>("GET", `${streamPath(streamId)}/rejections?limit=${limit}`)
}

/** Every poller, as the console is allowed to see one. An Administrator's alone. */
export function fetchPollers(client: GatewayClient): Promise<RealtimePollerResponseJson[]> {
  return client.request<{ readonly pollers: RealtimePollerResponseJson[] }>("GET", REALTIME_POLLERS_PATH).then((answer) => answer.pollers)
}

/**
 * Sets up a poller. The gateway checks the address for a public host before anything is stored:
 * the loopback, a private network, a link-local address or a host that cannot be resolved is
 * refused (400), and an address that is not http or https is not a well-formed request (422).
 * An Administrator's alone.
 */
export function savePoller(client: GatewayClient, config: RealtimePollerConfigJson): Promise<RealtimePollerResponseJson> {
  return client.request<RealtimePollerResponseJson>("POST", REALTIME_POLLERS_PATH, { config })
}

/** Removes a poller. The stream it fetched for stays configured. An Administrator's alone. */
export function deletePoller(client: GatewayClient, pollerId: string): Promise<RealtimePollerResponseJson> {
  return client.request<RealtimePollerResponseJson>("DELETE", `${REALTIME_POLLERS_PATH}/${encodeURIComponent(pollerId)}`)
}
