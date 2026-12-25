/**
 * What a Live Site reports as it happens, bound to the nodes of the scenario (feature 61).
 *
 * The platform takes each `Realtime Event` in, binds it to a canonical node through the stream's
 * Binding Map, and marks it live, stale, future or rejected. The console decides none of that: it
 * keeps what the platform answered — on a stream's socket, one record an event — and shows it. A
 * node's place, velocity, status and latest readings are the platform's own words for them.
 *
 * A node is moved only by the newest report of it, as the platform moves its entity only then: an
 * event that a newer report of the same node followed was counted, and does not move the node.
 *
 * The numbers of the newest reports are kept as series, for the sparkline cards drawn beside a
 * node (feature 33). Nothing here reads the clock: whether a reading still counts is the
 * platform's judgement, read again from a snapshot of the stream.
 */

import type { RealtimeEventRecordJson, RealtimeEventStatus, RealtimeStreamSnapshotJson, Vec3 } from "../api/types"
import type { TwinScene } from "../shared/twinScene"

/** A canonical node as a stream last reported it. */
export interface LiveEntity {
  /** The node and the interface that reported: the two together are what a stream keeps apart. */
  readonly key: string
  readonly nodeId: string
  readonly interfaceId: string | null
  /** What the platform made of the newest report: live, stale or future. */
  readonly status: RealtimeEventStatus
  readonly lastSeq: number | null
  /** When the newest event happened, as its collector wrote it. */
  readonly lastEventTimestampUtc: string | null
  /** When the platform took the newest event in. */
  readonly lastIngestedAtUtc: string | null
  readonly positionM: Vec3 | null
  readonly velocityMps: Vec3 | null
  /** The latest payload of each kind of event the node has reported, by event type. */
  readonly payloads: Readonly<Record<string, unknown>>
}

/** One measure of one node, as a sparkline card is drawn from it. */
export interface LiveReading {
  readonly nodeId: string
  readonly field: string
  readonly values: readonly number[]
}

/** How many readings of one measure are kept for a sparkline: the newest. */
const MOST_READINGS = 50

/** The five kinds of Realtime Event the IDL defines. */
export const EVENT_TYPES: readonly string[] = ["kinematics", "rf_measurement", "link_topology", "fault_or_jammer", "node_status"]

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value)

const keyOf = (nodeId: string, interfaceId: string | null): string => `${nodeId}\u0000${interfaceId ?? ""}`

/** The instant an event's text names, in milliseconds from the epoch; text that names none counts as the earliest there is. */
function instantOf(text: string): number {
  const milliseconds = Date.parse(text)
  return Number.isFinite(milliseconds) ? milliseconds : Number.NEGATIVE_INFINITY
}

/** Three finite numbers as a point, or null where the payload does not carry one. */
function vec3Of(value: unknown): Vec3 | null {
  if (!Array.isArray(value) || value.length !== 3 || !value.every((coordinate) => typeof coordinate === "number" && Number.isFinite(coordinate))) {
    return null
  }
  return [value[0] as number, value[1] as number, value[2] as number]
}

/** The numbers a payload carries at its top level. A boolean is not a number, and an array is not a reading. */
function numbersOf(record: Record<string, unknown>): Record<string, number> {
  return Object.fromEntries(
    Object.entries(record).flatMap(([field, value]) => (typeof value === "number" && Number.isFinite(value) ? [[field, value] as const] : [])),
  )
}

/** The unit a reading is written with, read from how the IDL names the measure; nothing where the name does not say. */
export function readingUnit(field: string): string {
  const units: readonly (readonly [string, string])[] = [
    ["_dbm", "dBm"],
    ["_db", "dB"],
    ["_mbps", "Mbit/s"],
    ["_ms", "ms"],
    ["_mps", "m/s"],
  ]
  return units.find(([suffix]) => field.endsWith(suffix))?.[1] ?? ""
}

/** The readings an event carries: the numbers of its payload, and — for a node's status — those inside its `metrics`. */
export function readingsOf(eventType: string, payload: unknown): Record<string, number> {
  if (!isRecord(payload)) {
    return {}
  }
  const { metrics, ...rest } = payload
  const ofMetrics = eventType === "node_status" && isRecord(metrics) ? numbersOf(metrics) : {}
  return { ...numbersOf(rest), ...ofMetrics }
}

/** A node kept by the store, with the place its newest report has among all its reports. */
interface Kept {
  /** The instant and the collector's count of the newest report: a report is newer when both are later in order. */
  readonly newest: readonly [number, number]
  readonly entity: LiveEntity
}

/** Whether the report `one` is newer than `other`: later in time, or at the same time counted later by the collector. A report that is the same is not newer. */
function isLaterThan(one: readonly [number, number], other: readonly [number, number]): boolean {
  return one[0] > other[0] || (one[0] === other[0] && one[1] > other[1])
}

/** Keeps what a stream's socket and snapshots said of the scenario's nodes. */
export class LiveBindingStore {
  readonly #entities = new Map<string, Kept>()
  readonly #series = new Map<string, number[]>()
  readonly #listeners = new Set<() => void>()
  #view: readonly LiveEntity[] = []
  #readingView: readonly LiveReading[] = []

  /**
   * Takes in one event as the platform did: counted, and — when it is the newest report of its
   * node — made what the node shows.
   */
  applyRecord(record: RealtimeEventRecordJson): void {
    const event = record.event
    const key = keyOf(record.node_id, record.interface_id)
    const kept = this.#entities.get(key)
    const instant = instantOf(record.event_time_utc)
    // The platform says of each record whether a newer report of the same node had arrived before
    // it. Such a record was counted, and did not move the node; neither does it here, whatever its
    // own time says. A record the platform took in order moves the node only if it is the newest
    // report the page knows of.
    const isNewest = record.out_of_order !== true && (kept === undefined || isLaterThan([instant, event.seq], kept.newest))
    if (isNewest) {
      const previous = kept?.entity
      const kinematics = event.event_type === "kinematics"
      this.#entities.set(key, {
        newest: [instant, event.seq],
        entity: {
          key,
          nodeId: record.node_id,
          interfaceId: record.interface_id,
          status: record.status,
          lastSeq: event.seq,
          lastEventTimestampUtc: record.event_time_utc,
          lastIngestedAtUtc: record.ingested_at_utc,
          // A kinematics event says where the node is and how it moves; one without a velocity says it stands still.
          positionM: kinematics ? (vec3Of(event.payload["position_m"]) ?? previous?.positionM ?? null) : (previous?.positionM ?? null),
          velocityMps: kinematics ? vec3Of(event.payload["velocity_mps"]) : (previous?.velocityMps ?? null),
          payloads: { ...previous?.payloads, [event.event_type]: event.payload },
        },
      })
      for (const [field, value] of Object.entries(readingsOf(event.event_type, event.payload))) {
        this.#appendReading(record.node_id, field, value)
      }
    }
    this.#changed()
  }

  /**
   * Takes in a reading of the stream as it stands: every node as the stream last reported it,
   * and whether that still counts.
   *
   * A reading tells what the platform holds for a node, but not where that report stands among
   * all the page has seen of the node. Where the page already holds a report of the node that is
   * newer than the one the reading shows, the page's is kept: a reading asked for before that
   * report arrived, or one that reached the page after it, does not move the node back. A reading
   * that shows the newer report — one the page's socket did not carry — is taken, and becomes the
   * report later records are measured against.
   */
  applySnapshot(snapshot: RealtimeStreamSnapshotJson): void {
    for (const entity of snapshot.entities) {
      const key = keyOf(entity.node_id, entity.interface_id)
      const kept = this.#entities.get(key)
      const reported: readonly [number, number] = [instantOf(entity.last_event_timestamp_utc ?? ""), entity.last_seq ?? Number.NEGATIVE_INFINITY]
      if (kept !== undefined && isLaterThan(kept.newest, reported)) {
        continue
      }
      this.#entities.set(key, {
        newest: reported,
        entity: {
          key,
          nodeId: entity.node_id,
          interfaceId: entity.interface_id,
          status: entity.status,
          lastSeq: entity.last_seq,
          lastEventTimestampUtc: entity.last_event_timestamp_utc,
          lastIngestedAtUtc: entity.last_ingested_at_utc,
          positionM: entity.position_m,
          velocityMps: entity.velocity_mps,
          payloads: entity.payloads,
        },
      })
    }
    this.#changed()
  }

  /** Every node a stream reported on, by node and then by interface. Kept as a function of the store itself, so that it can be handed to a reader unbound. */
  readonly entities = (): readonly LiveEntity[] => this.#view

  /** The newest readings of one measure of one node, in the order they arrived. */
  seriesOf(nodeId: string, field: string): readonly number[] {
    return this.#series.get(keyOf(nodeId, field)) ?? []
  }

  /** Every measure of every node that has readings, by node and then by the order the measures arrived in. */
  readings(): readonly LiveReading[] {
    return this.#readingView
  }

  /** Tells `listener` each time a node changes, until the function it answers is called. */
  readonly subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener)
    return () => {
      this.#listeners.delete(listener)
    }
  }

  #appendReading(nodeId: string, field: string, value: number): void {
    const key = keyOf(nodeId, field)
    const series = this.#series.get(key) ?? []
    series.push(value)
    if (series.length > MOST_READINGS) {
      series.splice(0, series.length - MOST_READINGS)
    }
    this.#series.set(key, series)
  }

  #changed(): void {
    this.#readingView = [...this.#series.entries()]
      .map(([key, values]) => {
        const [nodeId = "", field = ""] = key.split("\u0000")
        return { nodeId, field, values: [...values] }
      })
      .sort((earlier, later) => earlier.nodeId.localeCompare(later.nodeId) || earlier.field.localeCompare(later.field))
    this.#view = [...this.#entities.values()]
      .map((kept) => kept.entity)
      .sort((earlier, later) => earlier.nodeId.localeCompare(later.nodeId) || (earlier.interfaceId ?? "").localeCompare(later.interfaceId ?? ""))
    for (const listener of this.#listeners) {
      listener()
    }
  }
}

/** A file of events read for a preview: what kind of document it was, and the events it holds as written. */
export type EventDocument =
  | { readonly kind: "batch" | "array" | "event" | "ndjson"; readonly events: readonly unknown[] }
  | { readonly kind: "unreadable"; readonly reason: string }

const unreadable = (reason: string): EventDocument => ({ kind: "unreadable", reason })

/** A JSON document that holds events, as the gateway reads one: a batch envelope, an array of events, or one event. */
function readDocument(parsed: unknown): EventDocument {
  if (Array.isArray(parsed)) {
    return { kind: "array", events: parsed }
  }
  if (isRecord(parsed)) {
    if ("events" in parsed) {
      return Array.isArray(parsed.events) ? { kind: "batch", events: parsed.events } : unreadable("批次信封的 events 必须是一个事件数组。")
    }
    return { kind: "event", events: [parsed] }
  }
  return unreadable("文件的顶层必须是一个批次信封、一个事件数组或一个事件。")
}

/**
 * Reads a file of events a person has offline, as the gateway's push route reads one: one JSON
 * document — the IDL's batch envelope, an array of events, or one event — or else NDJSON, one
 * event a line. A file that holds no event is refused as a whole and says why.
 */
export function readEventDocument(text: unknown): EventDocument {
  if (typeof text !== "string") {
    return readDocument(text)
  }
  if (text.trim() === "") {
    return unreadable("文件是空的。")
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch {
    const events = text
      .split("\n")
      .map((line) => line.trim())
      .filter((line) => line !== "")
      .flatMap((line) => {
        try {
          return [JSON.parse(line) as unknown]
        } catch {
          return []
        }
      })
    return events.length === 0 ? unreadable("文件既不是 JSON，也不是每行一个事件的 NDJSON。") : { kind: "ndjson", events }
  }
  return readDocument(parsed)
}

/**
 * What would make the platform refuse an event's envelope, in a sentence; null when nothing would.
 *
 * Only what the frozen `RealtimeEvent` requires is named here. What the five kinds of payload must
 * hold is checked by the gateway when the event is taken in, one event at a time, and its answer is
 * the one that counts.
 */
export function envelopeProblemOf(event: unknown): string | null {
  if (!isRecord(event)) {
    return "事件必须是一个对象"
  }
  const { event_id: eventId, seq, timestamp_utc: timestamp, object_id: objectId, interface_id: interfaceId, event_type: eventType, payload } = event
  if (typeof eventId !== "string" || eventId === "") {
    return "event_id 必须是非空的文本"
  }
  if (typeof seq !== "number" || !Number.isInteger(seq) || seq < 0) {
    return "seq 必须是从 0 起的整数"
  }
  if (typeof timestamp !== "string" || timestamp === "") {
    return "timestamp_utc 不能为空"
  }
  if (typeof objectId !== "string" || objectId === "") {
    return "object_id 必须是非空的文本"
  }
  if (interfaceId !== null && interfaceId !== undefined && typeof interfaceId !== "string") {
    return "interface_id 必须是文本"
  }
  if (typeof eventType !== "string" || !EVENT_TYPES.includes(eventType)) {
    return "event_type 不是五类实时事件之一"
  }
  return isRecord(payload) ? null : "payload 必须是一个对象"
}

/** Room left around the nodes a plan shows, in metres. */
const ROOM_AROUND_NODES_M = 5

/** Half of the plan shown where no node has reported a place yet, in metres. */
const EMPTY_PLAN_HALF_M = 10

/**
 * The plan a stream's nodes are drawn on (features 2 and 61): every node that has reported where
 * it is, standing where its newest report put it. A node that has reported no place is not drawn.
 */
export function liveSceneOf(entities: readonly LiveEntity[]): TwinScene {
  const nodes = entities.flatMap((entity) =>
    entity.positionM === null
      ? []
      : [
          {
            id: entity.nodeId,
            kind: "terminal" as const,
            terminalType: "",
            position: entity.positionM,
            servingId: null,
            online: true,
            siteLocked: false,
            occluded: false,
            occludingObstacleIds: [],
            rsrpDbm: null,
            sinrDb: null,
            throughputMbps: 0,
            prbUtilization: null,
            attachedTerminals: null,
          },
        ],
  )
  const xs = nodes.map((node) => node.position[0])
  const ys = nodes.map((node) => node.position[1])
  const spread = (values: readonly number[]): readonly [number, number] =>
    values.length === 0 ? [-EMPTY_PLAN_HALF_M, EMPTY_PLAN_HALF_M] : [Math.min(...values) - ROOM_AROUND_NODES_M, Math.max(...values) + ROOM_AROUND_NODES_M]
  const [minX, maxX] = spread(xs)
  const [minY, maxY] = spread(ys)
  return {
    bounds: { minX, maxX, minY, maxY, minZ: -1, maxZ: 5 },
    obstacles: [],
    scenery: [],
    nodes,
    accessLines: [],
    propagationRays: [],
    highlightedObstacleIds: [],
    handoverPulses: [],
  }
}
