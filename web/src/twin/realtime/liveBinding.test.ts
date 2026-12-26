import { describe, expect, it } from "vitest"
import type { RealtimeEventRecordJson } from "../api/types"
import { LiveBindingStore, envelopeProblemOf, liveSceneOf, readEventDocument, readingsOf } from "./liveBinding"
import { eventFixture, eventRecordFixture, entityStateFixture, streamSnapshotFixture } from "./realtimeFixtures"

/**
 * What a Live Site reports as it happens, bound to the nodes of the scenario (feature 61). The
 * console keeps what the platform made of each event — never deciding for itself whether an event
 * is live, stale, future or rejected — and moves a node only when the platform did.
 */

/** A kinematics event that puts the node at `position`. */
const movedTo = (seq: number, minute: string, position: readonly [number, number, number]): RealtimeEventRecordJson => ({
  ...at(seq, minute),
  event: { ...at(seq, minute).event, payload: { position_m: position, velocity_mps: [1.2, 0, 0] } },
})

const at = (seq: number, minute = "00"): RealtimeEventRecordJson =>
  eventRecordFixture({
    index: seq,
    event: { ...eventRecordFixture().event, event_id: `evt-${seq}`, seq, timestamp_utc: `2026-12-26T02:${minute}:00.000Z` },
    event_time_utc: `2026-12-26T02:${minute}:00.000Z`,
  })

/** The text of a moment so many seconds into 02:00, as a collector writes it. */
const stampOf = (second: number): string => `2026-12-26T02:00:${String(second).padStart(2, "0")}.000Z`

/** A kinematics report of that moment, which puts the node at `position`. */
const reportAt = (second: number, position: readonly [number, number, number]): RealtimeEventRecordJson =>
  eventRecordFixture({
    index: second,
    event_time_utc: stampOf(second),
    event: { ...eventFixture(), event_id: `evt-${second}`, seq: second, timestamp_utc: stampOf(second), payload: { position_m: position, velocity_mps: [1, 0, 0] } },
  })

/** A reading of the stream that holds one node, `node`, and nothing else. */
const snapshotWith = (node: Partial<Parameters<typeof entityStateFixture>[0]>): ReturnType<typeof streamSnapshotFixture> =>
  streamSnapshotFixture([entityStateFixture(node)])

describe("a node as a stream last reported it", () => {
  it("takes the position and the velocity of the newest kinematics event bound to it", () => {
    const store = new LiveBindingStore()
    store.applyRecord(movedTo(1, "01", [8.25, 3.4, 0.5]))

    const [entity] = store.entities()
    expect(entity?.nodeId).toBe("agv-01")
    expect(entity?.positionM).toEqual([8.25, 3.4, 0.5])
    expect(entity?.velocityMps).toEqual([1.2, 0, 0])
    expect(entity?.lastSeq).toBe(1)
    expect(entity?.status).toBe("live")
    expect(entity?.payloads["kinematics"]).toEqual({ position_m: [8.25, 3.4, 0.5], velocity_mps: [1.2, 0, 0] })
  })

  it("keeps the latest payload of each kind of event a node has reported", () => {
    const store = new LiveBindingStore()
    store.applyRecord(at(1, "00"))
    store.applyRecord({
      ...at(2, "01"),
      event: { ...at(2, "01").event, event_type: "rf_measurement", payload: { rsrp_dbm: -88.5, sinr_db: 9.9 } },
    })
    store.applyRecord({
      ...at(3, "02"),
      event: { ...at(3, "02").event, event_type: "node_status", payload: { metrics: { queue_depth: 3, throughput_mbps: 4.5 } } },
    })

    const entity = store.entities()[0]
    expect(Object.keys(entity?.payloads ?? {})).toEqual(["kinematics", "rf_measurement", "node_status"])
    // A reading of another kind does not move the node.
    expect(entity?.positionM).toEqual([1, 2, 0])
    expect(entity?.lastSeq).toBe(3)
  })

  it("is not moved by an event that a newer report of the same node followed, as the platform does not move it", () => {
    const store = new LiveBindingStore()
    const newer = { ...at(9, "05"), event: { ...at(9, "05").event, payload: { position_m: [20, 20, 1] } } }
    const older = { ...at(4, "02"), out_of_order: true, event: { ...at(4, "02").event, payload: { position_m: [2, 2, 0] } } }
    store.applyRecord(newer)
    store.applyRecord(older)

    expect(store.entities()[0]?.positionM).toEqual([20, 20, 1])
    expect(store.entities()[0]?.lastSeq).toBe(9)
    // The refused movement left no reading behind either.
    expect(store.seriesOf("agv-01", "speed_mps")).toEqual([])
  })

  it("is not moved back by a later reading of the stream, nor by an older report that follows that reading", () => {
    const store = new LiveBindingStore()
    store.applyRecord(reportAt(20, [20, 0, 0]))
    // The stream is read again: the platform still holds the report of 20 s, and judges it stale by now.
    store.applySnapshot(snapshotWith({ last_seq: 20, last_event_timestamp_utc: stampOf(20), position_m: [20, 0, 0], status: "stale" }))
    // A report of 2 s arrives late.
    store.applyRecord({ ...reportAt(2, [2, 0, 0]), out_of_order: true })

    const node = store.entities()[0]
    expect(node?.positionM).toEqual([20, 0, 0])
    expect(node?.lastSeq).toBe(20)
    // How far the report still counts is the platform's judgement, read again with the stream.
    expect(node?.status).toBe("stale")
  })

  it("is not moved back by an older state of the stream that arrives after a newer report", () => {
    const store = new LiveBindingStore()
    // The socket's report of 20 s reaches the page before the stream's state, read when the page opened, does.
    store.applyRecord(reportAt(20, [20, 0, 0]))
    store.applySnapshot(snapshotWith({ last_seq: 2, last_event_timestamp_utc: stampOf(2), position_m: [2, 0, 0] }))

    expect(store.entities()[0]?.positionM).toEqual([20, 0, 0])
    expect(store.entities()[0]?.lastSeq).toBe(20)
    // The report of 20 s is still the newest the page knows of: the next one moves the node on from there.
    store.applyRecord(reportAt(25, [25, 0, 0]))
    expect(store.entities()[0]?.positionM).toEqual([25, 0, 0])
  })

  it("is not moved by a report the platform marked as out of order, whatever time it carries", () => {
    const store = new LiveBindingStore()
    store.applyRecord(reportAt(9, [9, 0, 0]))
    store.applyRecord({ ...reportAt(30, [30, 0, 0]), out_of_order: true })

    expect(store.entities()[0]?.positionM).toEqual([9, 0, 0])
    expect(store.entities()[0]?.lastSeq).toBe(9)
  })

  it("takes a newer report from a reading of the stream that the page's socket had not carried", () => {
    const store = new LiveBindingStore()
    store.applyRecord(reportAt(5, [5, 0, 0]))
    store.applySnapshot(snapshotWith({ last_seq: 30, last_event_timestamp_utc: stampOf(30), position_m: [30, 0, 0] }))

    expect(store.entities()[0]?.positionM).toEqual([30, 0, 0])
    expect(store.entities()[0]?.lastSeq).toBe(30)
    // A report older than what the reading said does not move the node back.
    store.applyRecord({ ...reportAt(12, [12, 0, 0]), out_of_order: true })
    expect(store.entities()[0]?.positionM).toEqual([30, 0, 0])
  })

  it("keeps nodes apart by their interface where a node mounts more than one", () => {
    const store = new LiveBindingStore()
    store.applyRecord({ ...at(1, "00"), interface_id: "rf0" })
    store.applyRecord({ ...at(2, "00"), interface_id: "rf1", event: { ...at(2, "00").event, payload: { position_m: [5, 5, 5] } } })

    expect(store.entities().map((entity) => entity.interfaceId)).toEqual(["rf0", "rf1"])
    expect(store.entities().map((entity) => entity.positionM)).toEqual([[1, 2, 0], [5, 5, 5]])
  })

  it("is read back from a snapshot of the stream, with the status the platform judges it by", () => {
    const store = new LiveBindingStore()
    store.applySnapshot(
      streamSnapshotFixture([
        entityStateFixture(),
        entityStateFixture({ node_id: "agv-02", status: "stale", position_m: null, payloads: {} }),
        entityStateFixture({ node_id: "agv-03", status: "future", position_m: [4, 4, 0] }),
      ]),
    )

    expect(store.entities().map((entity) => [entity.nodeId, entity.status])).toEqual([
      ["agv-01", "live"],
      ["agv-02", "stale"],
      ["agv-03", "future"],
    ])
    expect(store.entities()[1]?.positionM).toBeNull()
  })

  it("tells whoever reads it each time a node changes", () => {
    const store = new LiveBindingStore()
    const told: number[] = []
    const stop = store.subscribe(() => told.push(store.entities().length))
    store.applyRecord(at(1, "00"))
    store.applyRecord({ ...at(2, "00"), node_id: "agv-02" })
    stop()
    store.applyRecord({ ...at(3, "00"), node_id: "agv-03" })

    expect(told).toEqual([1, 2])
  })
})

describe("the readings a sparkline is drawn from", () => {
  it("are the numbers of the newest reports, in the order they arrived", () => {
    const store = new LiveBindingStore()
    const radio = (seq: number, rsrp: number): RealtimeEventRecordJson => ({
      ...at(seq, "00"),
      event: { ...at(seq, "00").event, event_type: "rf_measurement", payload: { rsrp_dbm: rsrp, sinr_db: 9 } },
    })
    store.applyRecord(radio(1, -90))
    store.applyRecord(radio(2, -88))
    store.applyRecord(radio(3, -91))

    expect(store.seriesOf("agv-01", "rsrp_dbm")).toEqual([-90, -88, -91])
    expect(store.seriesOf("agv-01", "sinr_db")).toEqual([9, 9, 9])
    expect(store.seriesOf("agv-01", "no_such_reading")).toEqual([])
    expect(store.seriesOf("agv-02", "rsrp_dbm")).toEqual([])
  })

  it("include the metrics of a node's status, and the speed of its kinematics", () => {
    const store = new LiveBindingStore()
    store.applyRecord({
      ...at(1, "00"),
      event: { ...at(1, "00").event, event_type: "node_status", payload: { metrics: { queue_depth: 3, battery_pct: 80, note: "ok" }, prb_used: 12 } },
    })

    expect(store.seriesOf("agv-01", "queue_depth")).toEqual([3])
    expect(store.seriesOf("agv-01", "battery_pct")).toEqual([80])
    expect(store.seriesOf("agv-01", "prb_used")).toEqual([12])
    expect(store.seriesOf("agv-01", "note")).toEqual([])
    store.applyRecord({ ...at(2, "00"), event: { ...at(2, "00").event, payload: { position_m: [1, 1, 0], speed_mps: 1.5 } } })
    expect(store.seriesOf("agv-01", "speed_mps")).toEqual([1.5])
  })

  it("hold a bounded number of readings, the newest kept", () => {
    const store = new LiveBindingStore()
    for (let seq = 1; seq <= 60; seq += 1) {
      store.applyRecord({ ...at(seq, "00"), event: { ...at(seq, "00").event, event_type: "rf_measurement", payload: { rsrp_dbm: seq } } })
    }
    const series = store.seriesOf("agv-01", "rsrp_dbm")
    expect(series.length).toBeLessThanOrEqual(50)
    expect(series.at(-1)).toBe(60)
    expect(series[0]).toBe(60 - series.length + 1)
  })
})

describe("the numbers an event carries", () => {
  it("are those of its payload, and those inside the metrics of a status", () => {
    expect(readingsOf("node_status", { metrics: { queue_depth: 3, throughput_mbps: 4.5 }, prb_used: 12 })).toEqual({
      queue_depth: 3,
      throughput_mbps: 4.5,
      prb_used: 12,
    })
    expect(readingsOf("rf_measurement", { rsrp_dbm: -88.5, serving_cell_id: "bs-1" })).toEqual({ rsrp_dbm: -88.5 })
    // A boolean is not a number, and an array is not a reading.
    expect(readingsOf("node_status", { metrics: { ok: true, position_m: [1, 2, 3] } })).toEqual({})
  })
})

describe("a file of events a person has offline", () => {
  const problemOf = (event: unknown): string | null => envelopeProblemOf(event)

  it("is read as the IDL's batch envelope", () => {
    const document = readEventDocument({ schema_version: "1.0", stream_id: "site-lab-01", events: [{ event_id: "e1" }] })
    expect(document).toEqual({ kind: "batch", events: [{ event_id: "e1" }] })
  })

  it("is read as an array of events, as one event, or as NDJSON — one event a line", () => {
    expect(readEventDocument([{ event_id: "e1" }, { event_id: "e2" }])).toEqual({ kind: "array", events: [{ event_id: "e1" }, { event_id: "e2" }] })
    expect(readEventDocument({ event_id: "e1" })).toEqual({ kind: "event", events: [{ event_id: "e1" }] })
    expect(readEventDocument('not json\n{"event_id":"e2"}\n\n{"event_id":"e3"}\n')).toEqual({ kind: "ndjson", events: [{ event_id: "e2" }, { event_id: "e3" }] })
  })

  it("is refused as a whole when it holds no event, or text that is not JSON", () => {
    expect(readEventDocument("")).toEqual({ kind: "unreadable", reason: "文件是空的。" })
    expect(readEventDocument("just words")).toEqual({ kind: "unreadable", reason: "文件既不是 JSON，也不是每行一个事件的 NDJSON。" })
    expect(readEventDocument(42)).toEqual({ kind: "unreadable", reason: "文件的顶层必须是一个批次信封、一个事件数组或一个事件。" })
    expect(readEventDocument({ schema_version: "1.0", stream_id: "x", events: "nope" })).toEqual({ kind: "unreadable", reason: "批次信封的 events 必须是一个事件数组。" })
  })

  it("names an event whose envelope the contract would refuse, before it is pushed", () => {
    const document = readEventDocument([{ event_id: "e1", seq: 1, timestamp_utc: "2026-12-26T02:00:00Z", object_id: "dog-01", event_type: "kinematics", payload: {} }])
    expect(document.kind).toBe("array")
    if (document.kind === "unreadable") {
      throw new Error("an array of events is readable")
    }
    const event: Record<string, unknown> = { ...(document.events[0] as Record<string, unknown>) }
    expect(problemOf({ ...event, event_type: "teleport" })).toBe("event_type 不是五类实时事件之一")
    expect(problemOf({ ...event, seq: -1 })).toBe("seq 必须是从 0 起的整数")
    expect(problemOf({ ...event, timestamp_utc: "" })).toBe("timestamp_utc 不能为空")
    expect(problemOf({ ...event, payload: [] })).toBe("payload 必须是一个对象")
    expect(problemOf({ ...event, object_id: 7 })).toBe("object_id 必须是非空的文本")
    expect(problemOf(event)).toBeNull()
  })
})

describe("the plan a stream's nodes are drawn on", () => {
  it("stands the nodes where the stream last reported them, and spreads the plan over where they are", () => {
    const store = new LiveBindingStore()
    store.applySnapshot(streamSnapshotFixture([entityStateFixture({ position_m: [2, 3, 0] }), entityStateFixture({ node_id: "agv-02", position_m: [10, 1, 0] })]))
    const scene = liveSceneOf(store.entities())

    expect(scene.nodes.map((node) => [node.id, node.position])).toEqual([
      ["agv-01", [2, 3, 0]],
      ["agv-02", [10, 1, 0]],
    ])
    expect([scene.bounds.minX, scene.bounds.maxX, scene.bounds.minY, scene.bounds.maxY]).toEqual([-3, 15, -4, 8])
    expect(scene.nodes[1]?.id).toBe("agv-02")
  })

  it("is a plan with room to stand on where nothing has reported a position yet", () => {
    const scene = liveSceneOf([])
    expect(scene.nodes).toEqual([])
    expect([scene.bounds.minX, scene.bounds.maxX]).toEqual([-10, 10])
  })
})
