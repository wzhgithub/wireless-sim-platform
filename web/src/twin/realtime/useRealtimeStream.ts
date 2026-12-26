/**
 * One realtime stream as a page follows it live (feature 61): the stream's state read first, then
 * every event its socket sends from then on, each bound to a node as the platform bound it.
 *
 * The subscription is the console's own `connectRealtimeStream`, opened on the page's origin at the
 * stream's `subscribe` route. A message is taken only when it has the shape of something the
 * platform sends on that socket; the gateway's refusal of what was pushed reaches the page as a
 * refusal. When the page stops following the stream — it goes away, or another stream is chosen —
 * the socket is closed and nothing more is heard of it.
 *
 * The stream's state is read again from time to time, and for one reason: whether a node's last
 * report still counts is the platform's judgement, made against its own clock, so a node that fell
 * silent is shown as stale when the platform says so and not before.
 */

import { useEffect, useRef, useState, useSyncExternalStore } from "react"
import { useGatewayClient } from "../../session/SessionContext"
import { realtimeSubscribePath } from "../api/twinClient"
import { connectRealtimeStream } from "../api/twinClient"
import type { RealtimeStreamHandlers } from "../api/twinClient"
import type {
  ErrorEnvelopeJson,
  RealtimeEventRecordJson,
  RealtimeIngestResultJson,
  RealtimeStreamSnapshotJson,
} from "../api/types"
import { realtimeDisconnectedNotice, realtimeStaleNotice, useToasts } from "../shared/ToastStack"
import { LiveBindingStore } from "./liveBinding"
import type { LiveEntity, LiveReading } from "./liveBinding"
import { fetchStreamSnapshot } from "./realtimeApi"

/** How the subscription stands: not opened, being opened, open, failed, or ended. */
export type LiveSocketState = "idle" | "connecting" | "open" | "failed" | "closed"

/** The word a subscription's state is shown in. */
export const SOCKET_WORD: Readonly<Record<LiveSocketState, string>> = {
  idle: "未选择数据流",
  connecting: "连接中",
  open: "已连接",
  failed: "连接失败",
  closed: "已断开",
}

/** How often the stream's state is read again, so that a node the platform judges stale is shown so. */
const SNAPSHOT_REFRESH_MS = 15_000

/** How many of the newest events are kept for a page to list. */
const MOST_RECENT_EVENTS = 50

/** A realtime stream as a page follows it. */
export interface RealtimeStreamLive {
  /** Every node the stream reported on, by node and then by interface. */
  readonly entities: readonly LiveEntity[]
  /** The readings of the newest reports, for the sparkline cards. */
  readonly readings: readonly LiveReading[]
  /** The newest events the socket sent, oldest first. */
  readonly recent: readonly RealtimeEventRecordJson[]
  readonly socket: LiveSocketState
  /** The gateway's refusal of what was pushed on the socket, as text. */
  readonly refusal: ErrorEnvelopeJson | null
  /** What the platform made of the last batch pushed over HTTP. */
  readonly counts: RealtimeIngestResultJson | null
  readonly snapshot: RealtimeStreamSnapshotJson | null
  /** The refusal of the stream's state, as the typed errors leave it; null when it was read. */
  readonly snapshotFailure: unknown
  /** Notes what the platform answered of a batch pushed over HTTP. */
  readonly noteCounts: (result: RealtimeIngestResultJson) => void
  /** Reads the stream's state again now. */
  readonly refresh: () => void
}

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value)

/** Whether a message of the socket is one event as the platform took it in. */
export function isEventRecord(message: unknown): message is RealtimeEventRecordJson {
  return isRecord(message) && isRecord(message["event"]) && typeof message["node_id"] === "string" && "index" in message
}

const NO_READINGS: readonly LiveReading[] = []
const NO_RECENT: readonly RealtimeEventRecordJson[] = []

export type { LiveReading }

/** Follows one realtime stream live; with null, no stream is followed and nothing is opened. */
export function useRealtimeStream(streamId: string | null): RealtimeStreamLive {
  const client = useGatewayClient()
  const { push: pushNotice } = useToasts()
  const [readings, setReadings] = useState<readonly LiveReading[]>(NO_READINGS)
  const [recent, setRecent] = useState<readonly RealtimeEventRecordJson[]>([])
  const [socket, setSocket] = useState<LiveSocketState>("idle")
  const [refusal, setRefusal] = useState<ErrorEnvelopeJson | null>(null)
  const [counts, setCounts] = useState<RealtimeIngestResultJson | null>(null)
  const [snapshot, setSnapshot] = useState<RealtimeStreamSnapshotJson | null>(null)
  const [snapshotFailure, setSnapshotFailure] = useState<unknown>(null)
  const [tick, setTick] = useState(0)
  const staleTold = useRef(false)

  // Everything kept here belongs to the one stream followed. When another stream is chosen, all of
  // it is let go at once — the store with every node and reading of the first stream, and what was
  // kept of its events and answers — so that nothing of one stream is ever shown under another.
  const [belonging, setBelonging] = useState(() => ({ streamId, store: new LiveBindingStore() }))
  if (belonging.streamId !== streamId) {
    setBelonging({ streamId, store: new LiveBindingStore() })
    setReadings(NO_READINGS)
    setRecent(NO_RECENT)
    setRefusal(null)
    setCounts(null)
    setSnapshot(null)
    setSnapshotFailure(null)
  }
  const store = belonging.store
  const entities = useSyncExternalStore(store.subscribe, store.entities, store.entities)

  // The stream's state: read when the stream is chosen, when a page asks, and now and then after.
  useEffect(() => {
    if (streamId === null) {
      setSnapshot(null)
      setSnapshotFailure(null)
      return
    }
    let current = true
    const read = (): void => {
      fetchStreamSnapshot(client, streamId).then(
        (answer) => {
          if (current) {
            store.applySnapshot(answer)
            setSnapshot(answer)
            setSnapshotFailure(null)
          }
        },
        (error: unknown) => {
          if (current) {
            setSnapshotFailure(error)
          }
        },
      )
    }
    read()
    const timer = window.setInterval(read, SNAPSHOT_REFRESH_MS)
    return () => {
      current = false
      window.clearInterval(timer)
    }
  }, [client, streamId, tick, store])

  // The subscription: one socket for the stream followed, closed when the page stops following it.
  useEffect(() => {
    if (streamId === null) {
      setSocket("idle")
      return
    }
    let following = true
    staleTold.current = false
    const handlers: RealtimeStreamHandlers = {
      onMessage: (message) => {
        if (isEventRecord(message)) {
          store.applyRecord(message)
          setReadings(store.readings())
          setRecent((kept) => [...kept, message].slice(-MOST_RECENT_EVENTS))
          if (message.status === "live") {
            staleTold.current = false
          } else if (message.status === "stale" && !staleTold.current) {
            // Said once for as long as the stream stays stale, and again after it was live once more.
            staleTold.current = true
            pushNotice(realtimeStaleNotice(streamId))
          }
          return
        }
        if (isRecord(message) && Array.isArray(message["rejections"]) && "received" in message) {
          setCounts(message as unknown as RealtimeIngestResultJson)
          return
        }
        if (isRecord(message) && Array.isArray(message["entities"])) {
          const answer = message as unknown as RealtimeStreamSnapshotJson
          store.applySnapshot(answer)
          setSnapshot(answer)
        }
      },
      onStatus: (status) => {
        setSocket(status)
        // The page's own close reports nothing; a socket that ended otherwise is told of once.
        if (following && (status === "closed" || status === "failed")) {
          pushNotice(realtimeDisconnectedNotice(streamId))
        }
      },
      onRefusal: (envelope) => {
        setRefusal(envelope)
      },
    }
    const connection = connectRealtimeStream(realtimeSubscribePath(streamId), handlers)
    return () => {
      following = false
      connection.close()
    }
  }, [client, streamId, store, pushNotice])

  return {
    entities,
    readings,
    recent,
    socket,
    refusal,
    counts,
    snapshot,
    snapshotFailure,
    noteCounts: setCounts,
    refresh: () => setTick((tries) => tries + 1),
  }
}
