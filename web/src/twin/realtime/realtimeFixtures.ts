/**
 * Fixtures of the Real-Time Event IDL v1 and of the realtime routes, in the exact JSON the
 * contracts of `wsim/contracts/realtime.py` document and `wsim/realtime` answers: a stream's
 * configuration, the events a collector sends, what the platform made of each once it was bound to
 * a node, a stream as it stands, and a poller as the console is allowed to see one.
 */

import type {
  RealtimeEntityStateJson,
  RealtimeEventBatchJson,
  RealtimeEventJson,
  RealtimeEventRecordJson,
  RealtimeIngestResultJson,
  RealtimePollerResponseJson,
  RealtimeStreamConfigJson,
  RealtimeStreamListResponseJson,
  RealtimeStreamResponseJson,
  RealtimeStreamSnapshotJson,
  RejectedRealtimeEventJson,
} from "../api/types"

export const STREAM_ID = "site-lab-01"

/** A stream configured as the laboratory's: its Binding Map names three things, and an event ten seconds old is stale. */
export function streamConfigFixture(overrides: Partial<RealtimeStreamConfigJson> = {}): RealtimeStreamConfigJson {
  return {
    stream_id: STREAM_ID,
    name: "实验室现场",
    source_kind: "live_field",
    binding_map: {
      raw_to_node_id: { "dog-01": "agv-01", "AGV-02": "agv-02", "FL-01": "forklift-01" },
      raw_to_interface_id: { rf: "rf0" },
      raw_time_origin_iso: "2026-11-20T08:00:00.000Z",
    },
    stale_after_ms: 10_000,
    future_tolerance_ms: 0,
    enabled: true,
    ...overrides,
  }
}

export function streamResponseFixture(config: RealtimeStreamConfigJson = streamConfigFixture()): RealtimeStreamResponseJson {
  return { config, created_at: "2026-12-26T02:00:00Z", updated_at: "2026-12-26T02:00:00Z" }
}

/** The streams a user may read, as `GET /api/v1/realtime/streams` lists them. */
export function streamListFixture(streams: readonly RealtimeStreamResponseJson[] = [streamResponseFixture()]): RealtimeStreamListResponseJson {
  return { streams: [...streams] }
}

/** One event as a collector writes it. */
export function eventFixture(overrides: Partial<RealtimeEventJson> = {}): RealtimeEventJson {
  return {
    event_id: "evt-000182",
    seq: 182,
    timestamp_utc: "2026-12-26T02:00:00.100Z",
    object_id: "dog-01",
    interface_id: null,
    event_type: "kinematics",
    payload: { position_m: [1, 2, 0], velocity_mps: [1.2, 0, 0] },
    ...overrides,
  }
}

/** The IDL's batch envelope around some events. */
export function eventBatchFixture(events: readonly RealtimeEventJson[], streamId = STREAM_ID): RealtimeEventBatchJson {
  return { schema_version: "1.0", stream_id: streamId, source_kind: "live_field", events: [...events] }
}

/** An event as the platform took it in: bound to a node, marked, and stamped with two times. */
export function eventRecordFixture(overrides: Partial<RealtimeEventRecordJson> = {}): RealtimeEventRecordJson {
  return {
    stream_id: STREAM_ID,
    index: 0,
    event: eventFixture(),
    node_id: "agv-01",
    interface_id: null,
    status: "live",
    source_kind: "live_field",
    event_time_utc: "2026-12-26T02:00:00.100Z",
    ingested_at_utc: "2026-12-26T02:00:00.105Z",
    sim_time_s: 5181600.1,
    out_of_order: false,
    ...overrides,
  }
}

/** What the platform made of one pushed batch. */
export function ingestResultFixture(overrides: Partial<RealtimeIngestResultJson> = {}): RealtimeIngestResultJson {
  return { stream_id: STREAM_ID, received: 0, live: 0, stale: 0, future: 0, rejected: 0, rejections: [], ...overrides }
}

/** An event the platform refused, and why. */
export function rejectionFixture(overrides: Partial<RejectedRealtimeEventJson> = {}): RejectedRealtimeEventJson {
  return { index: 1, event_id: "evt-bad", object_id: "nobody-99", reason: "unknown_object", message: "The Binding Map does not name this object.", ...overrides }
}

/** A canonical node as a stream last reported it. */
export function entityStateFixture(overrides: Partial<RealtimeEntityStateJson> = {}): RealtimeEntityStateJson {
  return {
    node_id: "agv-01",
    stream_id: STREAM_ID,
    interface_id: null,
    status: "live",
    last_seq: 182,
    last_event_timestamp_utc: "2026-12-26T02:00:00.100Z",
    last_ingested_at_utc: "2026-12-26T02:00:00.105Z",
    position_m: [1, 2, 0],
    velocity_mps: [1.2, 0, 0],
    payloads: { kinematics: { position_m: [1, 2, 0], velocity_mps: [1.2, 0, 0] } },
    ...overrides,
  }
}

/** A stream as it stands. */
export function streamSnapshotFixture(entities: readonly RealtimeEntityStateJson[] = [], overrides: Partial<RealtimeStreamSnapshotJson> = {}): RealtimeStreamSnapshotJson {
  return {
    stream_id: STREAM_ID,
    source_kind: "live_field",
    enabled: true,
    received: entities.length,
    live: entities.filter((entity) => entity.status === "live").length,
    stale: entities.filter((entity) => entity.status === "stale").length,
    future: entities.filter((entity) => entity.status === "future").length,
    rejected: 0,
    last_event_timestamp_utc: null,
    last_ingested_at_utc: null,
    entities: [...entities],
    ...overrides,
  }
}

/** A poller as the console is allowed to see it: the names of its headers, never what they hold. */
export function pollerResponseFixture(overrides: Partial<RealtimePollerResponseJson> = {}): RealtimePollerResponseJson {
  return {
    poller_id: "poller-1",
    stream_id: STREAM_ID,
    url: "https://collector.example.com/events",
    poll_interval_ms: 1000,
    timeout_ms: 2000,
    header_names: ["Authorization", "X-Collector-Key"],
    enabled: true,
    created_at: "2026-12-26T02:00:00Z",
    updated_at: "2026-12-26T02:00:00Z",
    ...overrides,
  }
}
