import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { FakeSocket, forgetSockets } from "./fakeSocket"
import { SessionProvider } from "../../session/SessionContext"
import { FakeGateway, fakeAdmin, fakeUser } from "../../testing/fakeGateway"
import type { FakeRequest } from "../../testing/fakeGateway"
import type {
  RealtimeEventRecordJson,
  RealtimeIngestResultJson,
  RealtimePollerResponseJson,
  RealtimeStreamResponseJson,
  RejectedRealtimeEventJson,
} from "../api/types"
import { TwinPageProviders } from "../shared/TwinPageProviders"
import {
  STREAM_ID,
  eventBatchFixture,
  eventFixture,
  entityStateFixture,
  eventRecordFixture,
  ingestResultFixture,
  pollerResponseFixture,
  rejectionFixture,
  streamConfigFixture,
  streamListFixture,
  streamResponseFixture,
  streamSnapshotFixture,
} from "./realtimeFixtures"
import { RealtimePage } from "./RealtimeIngestPanel"

/**
 * The Live Site's data as it reaches the platform (feature 61): a stream configured by its Binding
 * Map, events pushed over HTTP or arriving on the stream's socket, and what the platform made of
 * each once it was bound to a node. The console never decides whether an event counts: it shows the
 * status the platform gave it, and moves a node only when the platform did.
 */

const STREAMS_PATH = "/api/v1/realtime/streams"
const STREAM_PATH = `${STREAMS_PATH}/${STREAM_ID}`
const POLLERS_PATH = "/api/v1/realtime/pollers"

interface Answers {
  readonly streams?: readonly RealtimeStreamResponseJson[]
  readonly streamsStatus?: number
  readonly snapshotStatus?: number
  readonly pushResult?: (body: Record<string, unknown>) => RealtimeIngestResultJson
  readonly pushStatus?: number
  readonly rejections?: readonly RejectedRealtimeEventJson[]
  readonly pollers?: readonly RealtimePollerResponseJson[]
  readonly pollerStatus?: number
  readonly pollerMessage?: string
}

function serve(gateway: FakeGateway, answers: Answers = {}): void {
  gateway.answer("GET", STREAMS_PATH, () =>
    answers.streamsStatus === undefined
      ? { status: 200, body: streamListFixture(answers.streams) }
      : { status: answers.streamsStatus, body: { error_code: "SERVICE_UNAVAILABLE", message: "the realtime service is not ready", details: {} } },
  )
  // The stream has one node so far: agv-01, where it last reported itself.
  gateway.answer("GET", `${STREAM_PATH}/snapshot`, () =>
    answers.snapshotStatus === undefined
      ? { status: 200, body: streamSnapshotFixture([entityStateFixture()]) }
      : { status: answers.snapshotStatus, body: { error_code: "RESOURCE_NOT_FOUND", message: "no such stream", details: {} } },
  )
  gateway.answer("POST", `${STREAM_PATH}/events`, (request) =>
    answers.pushStatus !== undefined
      ? { status: answers.pushStatus, body: { error_code: "SEMANTIC_VALIDATION_ERROR", message: "stream is disabled and takes no events in", details: {} } }
      : { status: 200, body: answers.pushResult?.(request.body as Record<string, unknown>) ?? ingestResultFixture() },
  )
  gateway.answer("GET", `${STREAM_PATH}/rejections`, () => ({ status: 200, body: [...(answers.rejections ?? [rejectionFixture()])] }))
  gateway.answer("GET", POLLERS_PATH, () => ({ status: 200, body: { pollers: [...(answers.pollers ?? [pollerResponseFixture()])] } }))
  gateway.answer("POST", POLLERS_PATH, () =>
    answers.pollerStatus === undefined
      ? { status: 201, body: pollerResponseFixture({ poller_id: "poller-2", header_names: ["Authorization"] }) }
      : {
          status: answers.pollerStatus,
          body: {
            error_code: answers.pollerStatus === 422 ? "REQUEST_VALIDATION_ERROR" : "SCHEMA_VALIDATION_ERROR",
            message: answers.pollerMessage ?? "the address names a host that may not be fetched from",
            details: { reason: "blocked_address" },
          },
        },
  )
  gateway.answer("DELETE", `${POLLERS_PATH}/poller-1`, () => ({ status: 200, body: pollerResponseFixture() }))
}

function renderRealtime(gateway: FakeGateway, path = `/twin/realtime?stream_id=${STREAM_ID}`): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <SessionProvider fetch={gateway.fetch}>
        <TwinPageProviders>
          <RealtimePage />
        </TwinPageProviders>
      </SessionProvider>
    </MemoryRouter>,
  )
}

const requestsTo = (gateway: FakeGateway, method: string, path: string): FakeRequest[] =>
  gateway.requests.filter((request) => request.method === method && request.path === path)

const bodyOf = (request: FakeRequest): Record<string, unknown> => request.body as Record<string, unknown>

/** The moment of a report counted `seq` seconds into 02:00, as a collector writes it. */
const stampOf = (seq: number): string =>
  `2026-12-26T02:${String(Math.floor(seq / 60)).padStart(2, "0")}:${String(seq % 60).padStart(2, "0")}.000Z`

/** One event the socket sends: a kinematics report of the moment counted `seq` that puts `nodeId` at `position`. */
const moved = (nodeId: string, seq: number, position: readonly [number, number, number], status: RealtimeEventRecordJson["status"] = "live"): RealtimeEventRecordJson =>
  eventRecordFixture({
    index: seq,
    node_id: nodeId,
    status,
    event_time_utc: stampOf(seq),
    event: {
      ...eventFixture(),
      event_id: `evt-${seq}`,
      seq,
      timestamp_utc: stampOf(seq),
      object_id: nodeId,
      payload: { position_m: position, velocity_mps: [1.2, 0, 0], speed_mps: 1.2 },
    },
  })

const rowOf = (table: HTMLElement, nodeId: string): HTMLElement => {
  const rows = within(table).getAllByRole("row")
  const row = rows.find((candidate) => candidate.querySelector("th")?.textContent === nodeId)
  if (row === undefined) {
    throw new Error(`no row for ${nodeId}`)
  }
  return row
}

/** Chooses a file in the upload field; the page reads it a moment later. */
const chooseFile = async (name: string, text: string): Promise<void> => {
  const input = screen.getByLabelText("选择 JSON 文件")
  await act(async () => {
    fireEvent.change(input, { target: { files: [new File([text], name, { type: "application/json" })] } })
  })
}

/** Chooses a file of events and waits until the page has read it and will push it. */
const upload = async (name: string, text: string): Promise<void> => {
  await chooseFile(name, text)
  await waitFor(() => expect(screen.getByRole("button", { name: "推送到数据流" }).hasAttribute("disabled")).toBe(false))
}

beforeEach(() => {
  forgetSockets()
  vi.stubGlobal("WebSocket", FakeSocket)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
  window.localStorage.clear()
})

describe("the streams a user may read", () => {
  it("lists them, follows the one named in the address, and opens its socket on the console's own origin", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { streams: [streamResponseFixture(streamConfigFixture({ stream_id: "site-other", name: "另一处现场" })), streamResponseFixture()] })
    renderRealtime(gateway)

    const streams = (await screen.findByRole("combobox", { name: "数据流" })) as HTMLSelectElement
    await waitFor(() => expect(streams.value).toBe(STREAM_ID))
    expect(within(streams).getAllByRole("option").map((option) => option.textContent)).toEqual(["另一处现场", "实验室现场"])

    const socket = FakeSocket.newest()
    expect(String(socket.url)).toMatch(/^ws:\/\/[^/]+\/api\/v1\/realtime\/streams\/site-lab-01\/subscribe$/)
    expect(requestsTo(gateway, "GET", `${STREAM_PATH}/snapshot`)).toHaveLength(1)
  })

  it("configures a stream as the contract asks, and follows it once the gateway has stored it", async () => {
    const gateway = new FakeGateway()
    const streams: RealtimeStreamResponseJson[] = []
    gateway.answer("GET", STREAMS_PATH, () => ({ status: 200, body: streamListFixture(streams) }))
    gateway.answer("POST", STREAMS_PATH, (request) => {
      const config = (request.body as { config: RealtimeStreamResponseJson["config"] }).config
      streams.push(streamResponseFixture(config))
      return { status: 201, body: streamResponseFixture(config) }
    })
    gateway.answer("GET", `${STREAMS_PATH}/site-2/snapshot`, () => ({ status: 200, body: streamSnapshotFixture([]) }))
    renderRealtime(gateway, "/twin/realtime")

    fireEvent.change(await screen.findByRole("textbox", { name: "数据流 ID" }), { target: { value: "site-2" } })
    fireEvent.change(screen.getByRole("textbox", { name: "名称" }), { target: { value: "二号厂房" } })
    fireEvent.change(screen.getByRole("combobox", { name: "事件来源" }), { target: { value: "replay" } })
    fireEvent.change(screen.getByRole("spinbutton", { name: "多久算过期（毫秒）" }), { target: { value: "5000" } })
    fireEvent.change(screen.getByRole("spinbutton", { name: "未来容差（毫秒）" }), { target: { value: "250" } })
    fireEvent.change(screen.getByRole("textbox", { name: "绑定映射（JSON）" }), {
      target: { value: JSON.stringify({ raw_to_node_id: { "AGV-9": "agv-09" }, raw_to_interface_id: {}, raw_time_origin_iso: "" }) },
    })
    fireEvent.click(screen.getByRole("button", { name: "保存数据流" }))

    await waitFor(() => expect(requestsTo(gateway, "POST", STREAMS_PATH)).toHaveLength(1))
    expect(bodyOf(requestsTo(gateway, "POST", STREAMS_PATH)[0]!)).toEqual({
      config: {
        stream_id: "site-2",
        name: "二号厂房",
        source_kind: "replay",
        binding_map: { raw_to_node_id: { "AGV-9": "agv-09" }, raw_to_interface_id: {}, raw_time_origin_iso: "" },
        stale_after_ms: 5000,
        future_tolerance_ms: 250,
        enabled: true,
      },
    })
    await screen.findByText(/已保存数据流 site-2/)
    await waitFor(() => expect((screen.getByRole("combobox", { name: "数据流" }) as HTMLSelectElement).value).toBe("site-2"))
    expect(String(FakeSocket.newest().url)).toMatch(/\/streams\/site-2\/subscribe$/)
  })

  it("says when the streams cannot be read, and leaves the rest of the page standing", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { streamsStatus: 503 })
    renderRealtime(gateway, "/twin/realtime")

    await screen.findByText(/无法读取数据流列表/)
    expect(screen.getByRole("textbox", { name: "数据流 ID" })).toBeDefined()
    expect(FakeSocket.instances).toHaveLength(0)
  })
})

describe("events a person has offline", () => {
  it("are previewed before anything is pushed, and one the contract would refuse is named", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderRealtime(gateway)
    await screen.findByRole("combobox", { name: "数据流" })

    await upload(
      "events.json",
      JSON.stringify(
        eventBatchFixture([
          eventFixture(),
          eventFixture({ event_id: "evt-2", seq: 183, object_id: "AGV-02", event_type: "teleport" as never }),
          eventFixture({ event_id: "evt-3", seq: 184, object_id: "AGV-02", event_type: "rf_measurement", payload: { rsrp_dbm: -90 } }),
        ]),
      ),
    )

    const preview = await screen.findByRole("table", { name: "事件预览" })
    expect(within(preview).getAllByRole("row")).toHaveLength(4)
    expect(screen.getByText(/共 3 个事件/).textContent).toContain("批次信封")
    expect(preview.textContent).toContain("evt-000182")
    expect(preview.textContent).toContain("event_type 不是五类实时事件之一")
    // Nothing is pushed until the person asks for it.
    expect(requestsTo(gateway, "POST", `${STREAM_PATH}/events`)).toHaveLength(0)
  })

  it("are pushed as the IDL's envelope of the stream chosen, and what the platform made of them is shown", async () => {
    const gateway = new FakeGateway()
    serve(gateway, {
      pushResult: () =>
        ingestResultFixture({
          received: 3,
          live: 1,
          stale: 1,
          future: 0,
          rejected: 1,
          rejections: [rejectionFixture()],
        }),
    })
    renderRealtime(gateway)
    await screen.findByRole("combobox", { name: "数据流" })
    await upload("events.json", JSON.stringify(eventBatchFixture([eventFixture(), eventFixture({ event_id: "evt-2", seq: 183 }), eventFixture({ event_id: "evt-3", seq: 184 })])))

    fireEvent.click(screen.getByRole("button", { name: "推送到数据流" }))

    await waitFor(() => expect(requestsTo(gateway, "POST", `${STREAM_PATH}/events`)).toHaveLength(1))
    expect(bodyOf(requestsTo(gateway, "POST", `${STREAM_PATH}/events`)[0]!)).toEqual({
      schema_version: "1.0",
      stream_id: STREAM_ID,
      source_kind: "live_field",
      events: [eventFixture(), eventFixture({ event_id: "evt-2", seq: 183 }), eventFixture({ event_id: "evt-3", seq: 184 })],
    })
    const result = await screen.findByRole("status", { name: "推送结果" })
    expect(result.textContent).toBe("收到 3 条：live 1、stale 1、future 0、rejected 1。")
    // Each refused event is listed with the reason the platform gave.
    expect(screen.getByRole("table", { name: "本次推送被拒绝的事件" }).textContent).toContain("unknown_object")
  })

  it("say why a file cannot be read, instead of pushing it", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderRealtime(gateway)
    await screen.findByRole("combobox", { name: "数据流" })

    await chooseFile("notes.json", "just some words")

    await screen.findByText(/文件既不是 JSON，也不是每行一个事件的 NDJSON/)
    expect(screen.getByRole("button", { name: "推送到数据流" }).hasAttribute("disabled")).toBe(true)
  })

  it("say what the gateway answered when it took nothing in", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { pushStatus: 400 })
    renderRealtime(gateway)
    await screen.findByRole("combobox", { name: "数据流" })
    await upload("events.json", JSON.stringify(eventBatchFixture([eventFixture()])))

    fireEvent.click(screen.getByRole("button", { name: "推送到数据流" }))

    await screen.findByText(/网关没有收下这批事件/)
  })
})

describe("the binding of live data to terminals", () => {
  it("shows each node as the stream last reported it, with the status the platform gave its report", async () => {
    const gateway = new FakeGateway()
    gateway.answer("GET", STREAMS_PATH, () => ({ status: 200, body: streamListFixture() }))
    gateway.answer("GET", `${STREAM_PATH}/snapshot`, () => ({
      status: 200,
      body: streamSnapshotFixture([
        { node_id: "agv-01", stream_id: STREAM_ID, interface_id: null, status: "live", last_seq: 182, last_event_timestamp_utc: "2026-12-26T02:00:00.100Z", last_ingested_at_utc: "2026-12-26T02:00:00.105Z", position_m: [1, 2, 0], velocity_mps: [1.2, 0, 0], payloads: {} },
        { node_id: "agv-02", stream_id: STREAM_ID, interface_id: null, status: "stale", last_seq: 9, last_event_timestamp_utc: "2026-12-26T01:59:00.000Z", last_ingested_at_utc: "2026-12-26T01:59:00.005Z", position_m: null, velocity_mps: null, payloads: {} },
        { node_id: "agv-03", stream_id: STREAM_ID, interface_id: "rf1", status: "future", last_seq: 77, last_event_timestamp_utc: "2026-12-26T02:05:00.000Z", last_ingested_at_utc: "2026-12-26T02:00:00.105Z", position_m: [4, 4, 0], velocity_mps: null, payloads: {} },
      ]),
    }))
    renderRealtime(gateway)

    const table = await screen.findByRole("table", { name: "实时绑定表" })
    await waitFor(() => expect(within(table).getAllByRole("row")).toHaveLength(4))
    expect(rowOf(table, "agv-01").textContent).toContain("live")
    expect(rowOf(table, "agv-01").textContent).toContain("1, 2, 0")
    expect(rowOf(table, "agv-02").textContent).toContain("stale")
    expect(rowOf(table, "agv-02").textContent).toContain("尚未上报位置")
    expect(rowOf(table, "agv-03").textContent).toContain("future")
    expect(rowOf(table, "agv-03").textContent).toContain("rf1")
    expect(table.textContent).toContain("实测（实时）")
  })

  it("moves a terminal to where the socket says it is, and keeps its readings as a curve", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderRealtime(gateway)

    const table = await screen.findByRole("table", { name: "实时绑定表" })
    await waitFor(() => expect(within(table).getAllByRole("row")).toHaveLength(2))

    const socket = FakeSocket.newest()
    await act(async () => {
      socket.receive(moved("agv-01", 183, [8.25, 3.4, 0.5]))
      socket.receive(moved("agv-01", 184, [9.1, 3.4, 0.5]))
    })

    await waitFor(() => expect(rowOf(screen.getByRole("table", { name: "实时绑定表" }), "agv-01").textContent).toContain("9.1, 3.4, 0.5"))
    const curve = await screen.findByRole("img", { name: "agv-01 · speed_mps 迷你曲线" })
    expect(curve.getAttribute("aria-description")).toContain("1.2")
    // The reading is the Live Site's own, not the engine's.
    const card = curve.closest("li")
    expect(card?.textContent).toContain("实测（实时）")
    expect(card?.textContent).not.toContain("引擎计算")
  })

  it("does not move a terminal when an older report follows a newer one, as the platform does not", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderRealtime(gateway)
    await waitFor(() => expect(within(screen.getByRole("table", { name: "实时绑定表" })).getAllByRole("row")).toHaveLength(2))

    const socket = FakeSocket.newest()
    await act(async () => {
      socket.receive(moved("agv-01", 20, [20, 20, 1]))
      socket.receive({ ...moved("agv-01", 4, [2, 2, 0]), out_of_order: true })
    })

    const row = rowOf(screen.getByRole("table", { name: "实时绑定表" }), "agv-01")
    expect(row.textContent).toContain("20, 20, 1")
    expect(row.textContent).not.toContain("2, 2, 0")
  })

  it("draws the terminals that reported a place on a plan, where the stream says they are", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderRealtime(gateway)

    const plan = await screen.findByRole("application", { name: "场所平面图" })
    await waitFor(() => expect(plan.querySelectorAll('[data-node-id="agv-01"]').length).toBeGreaterThan(0))
    await act(async () => {
      FakeSocket.newest().receive(moved("agv-02", 1, [12, 6, 0]))
    })
    await waitFor(() => expect(plan.querySelectorAll('[data-node-id="agv-02"]').length).toBe(1))
  })

  it("shows nothing of the stream it stopped following once another one is chosen", async () => {
    const gateway = new FakeGateway()
    gateway.answer("GET", STREAMS_PATH, () => ({
      status: 200,
      body: streamListFixture([
        streamResponseFixture(streamConfigFixture({ stream_id: "site-a", name: "A 处现场" })),
        streamResponseFixture(streamConfigFixture({ stream_id: "site-b", name: "B 处现场" })),
      ]),
    }))
    for (const streamId of ["site-a", "site-b"]) {
      gateway.answer("GET", `${STREAMS_PATH}/${streamId}/snapshot`, () => ({ status: 200, body: streamSnapshotFixture([], { stream_id: streamId }) }))
    }
    renderRealtime(gateway, "/twin/realtime?stream_id=site-a")

    const first = await waitFor(() => {
      expect(FakeSocket.instances).toHaveLength(1)
      return FakeSocket.instances[0]
    })
    await act(async () => {
      first?.receive(moved("node-a", 1, [9, 9, 9]))
    })
    await waitFor(() => expect(screen.getByRole("table", { name: "实时绑定表" }).textContent).toContain("node-a"))
    expect(screen.getByRole("img", { name: "node-a · speed_mps 迷你曲线" })).toBeDefined()

    fireEvent.change(screen.getByRole("combobox", { name: "数据流" }), { target: { value: "site-b" } })
    const second = await waitFor(() => {
      expect(FakeSocket.instances).toHaveLength(2)
      return FakeSocket.instances[1]
    })
    await act(async () => {
      second?.receive(moved("node-b", 1, [2, 2, 2]))
    })

    const table = screen.getByRole("table", { name: "实时绑定表" })
    await waitFor(() => expect(table.textContent).toContain("node-b"))
    expect(table.textContent).toContain("2, 2, 2")
    // The first stream's node, and the readings drawn from it, went with the first stream's socket.
    expect(table.textContent).not.toContain("node-a")
    expect(screen.queryByRole("img", { name: /node-a/ })).toBeNull()
    expect(first?.close).toHaveBeenCalledWith(1000)
  })

  it("closes the socket when the page goes away, and asks for nothing more", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] })
    const view = renderRealtime(gateway)

    await waitFor(() => expect(FakeSocket.instances).toHaveLength(1))
    const socket = FakeSocket.newest()
    // The stream is read again now and then, so that a node that fell silent is shown as the platform judges it.
    expect(vi.getTimerCount()).toBe(1)
    view.unmount()

    expect(socket.close).toHaveBeenCalledTimes(1)
    expect(socket.close).toHaveBeenCalledWith(1000)
    expect([socket.onopen, socket.onmessage, socket.onerror, socket.onclose]).toEqual([null, null, null, null])
    expect(vi.getTimerCount()).toBe(0)
  })

  it("tells the page when the socket answered a refusal, when live data grew stale, and when the connection ended", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderRealtime(gateway)
    await waitFor(() => expect(FakeSocket.instances).toHaveLength(1))
    const socket = FakeSocket.newest()

    await act(async () => {
      socket.receive({ error_code: "SCHEMA_VALIDATION_ERROR", message: "a push holds at most 8388608 bytes", details: { reason: "too_many_bytes" } })
    })
    const refusal = await screen.findByRole("status", { name: "数据流的拒绝" })
    expect(refusal.textContent).toContain("a push holds at most 8388608 bytes")

    await act(async () => {
      socket.receive(moved("agv-02", 3, [1, 1, 0], "stale"))
    })
    expect(await screen.findByText("实时数据已过期")).toBeDefined()

    await act(async () => {
      socket.onclose?.()
    })
    expect(await screen.findByText("实时数据连接已断开")).toBeDefined()
    expect(screen.getByRole("status", { name: "连接状态" }).textContent).toContain("已断开")
  })

  it("says when the stream's state cannot be read, and still takes what the socket sends", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { snapshotStatus: 404 })
    renderRealtime(gateway)

    await screen.findByText(/无法读取数据流的状态/)
    await act(async () => {
      FakeSocket.newest().receive(moved("agv-01", 1, [3, 3, 0]))
    })
    expect(rowOf(await screen.findByRole("table", { name: "实时绑定表" }), "agv-01").textContent).toContain("3, 3, 0")
  })

  it("shows the rejections the gateway kept for the stream, each with its reason", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { rejections: [rejectionFixture(), rejectionFixture({ index: 4, event_id: "", object_id: "dog-07", reason: "invalid_payload", message: "kinematics: position_m, three finite numbers" })] })
    renderRealtime(gateway)

    fireEvent.click(await screen.findByRole("button", { name: "查看拒绝明细" }))

    const drawer = await screen.findByRole("complementary", { name: "拒绝明细" })
    await waitFor(() => expect(within(drawer).getAllByRole("row")).toHaveLength(3))
    expect(drawer.textContent).toContain("unknown_object")
    expect(drawer.textContent).toContain("nobody-99")
    expect(drawer.textContent).toContain("invalid_payload")
    expect(drawer.textContent).toContain("position_m, three finite numbers")

    fireEvent.click(within(drawer).getByRole("button", { name: "关闭拒绝明细" }))
    expect(screen.queryByRole("complementary", { name: "拒绝明细" })).toBeNull()
  })
})

describe("the pollers that make the gateway fetch a stream", () => {
  it("are an Administrator's alone: an ordinary user is shown nothing of them and the gateway is asked nothing", async () => {
    const gateway = new FakeGateway(fakeUser())
    serve(gateway)
    renderRealtime(gateway)
    await screen.findByRole("combobox", { name: "数据流" })

    expect(screen.queryByRole("region", { name: "拉取器" })).toBeNull()
    expect(screen.queryByRole("button", { name: "新建拉取器" })).toBeNull()
    expect(gateway.requests.filter((request) => request.path.startsWith("/api/v1/realtime/pollers"))).toHaveLength(0)
  })

  it("list a poller's headers by their names alone, and never by what they hold", async () => {
    const gateway = new FakeGateway(fakeAdmin())
    serve(gateway)
    renderRealtime(gateway)

    const panel = await screen.findByRole("region", { name: "拉取器" })
    await within(panel).findByText("Authorization")
    expect(within(panel).getByText("X-Collector-Key")).toBeDefined()
    expect(within(panel).getByText("https://collector.example.com/events")).toBeDefined()
  })

  it("are created with the headers a person gives, and shown afterwards by their names only", async () => {
    const gateway = new FakeGateway(fakeAdmin())
    const pollers: RealtimePollerResponseJson[] = []
    gateway.answer("GET", STREAMS_PATH, () => ({ status: 200, body: streamListFixture() }))
    gateway.answer("GET", POLLERS_PATH, () => ({ status: 200, body: { pollers: [...pollers] } }))
    gateway.answer("POST", POLLERS_PATH, (request) => {
      const config = (request.body as { config: { poller_id: string } }).config
      const stored = pollerResponseFixture({ poller_id: config.poller_id, header_names: ["Authorization"] })
      pollers.push(stored)
      return { status: 201, body: stored }
    })
    renderRealtime(gateway)
    await screen.findByRole("region", { name: "拉取器" })

    fireEvent.change(screen.getByRole("textbox", { name: "拉取器 ID" }), { target: { value: "poller-2" } })
    fireEvent.change(screen.getByRole("combobox", { name: "拉取的数据流" }), { target: { value: STREAM_ID } })
    fireEvent.change(screen.getByRole("textbox", { name: "拉取地址" }), { target: { value: "https://collector.example.com/events" } })
    fireEvent.change(screen.getByRole("spinbutton", { name: "拉取周期（毫秒）" }), { target: { value: "500" } })
    fireEvent.change(screen.getByRole("spinbutton", { name: "超时（毫秒）" }), { target: { value: "1500" } })
    fireEvent.click(screen.getByRole("button", { name: "添加请求头" }))
    fireEvent.change(screen.getByRole("textbox", { name: "请求头 1 的名称" }), { target: { value: "Authorization" } })
    fireEvent.change(screen.getByLabelText("请求头 1 的值"), { target: { value: "Bearer s3cr3t-token" } })
    fireEvent.click(screen.getByRole("button", { name: "新建拉取器" }))

    await waitFor(() => expect(requestsTo(gateway, "POST", POLLERS_PATH)).toHaveLength(1))
    expect(bodyOf(requestsTo(gateway, "POST", POLLERS_PATH)[0]!)).toEqual({
      config: {
        poller_id: "poller-2",
        stream_id: STREAM_ID,
        url: "https://collector.example.com/events",
        poll_interval_ms: 500,
        timeout_ms: 1500,
        headers: { Authorization: "Bearer s3cr3t-token" },
        enabled: true,
      },
    })
    const stored = await screen.findByText("poller-2")
    expect(stored.closest("tr")?.textContent).toContain("Authorization")
    // The values of the headers are secrets: the form is emptied, and no answer repeats them.
    await waitFor(() => expect(screen.getByLabelText("请求头 1 的值")).toHaveProperty("value", ""))
    expect(document.body.textContent).not.toContain("s3cr3t-token")
  })

  it("say what the gateway refused: an address it may not fetch from, and a request that is not well formed", async () => {
    for (const [status, message, address] of [
      [400, "the address names a private network, which a poller may not fetch from", "http://169.254.169.254/latest"],
      [422, "a poller fetches from an http or https address", "ftp://collector.example.com/events"],
    ] as const) {
      const gateway = new FakeGateway(fakeAdmin())
      serve(gateway, { pollers: [], pollerStatus: status, pollerMessage: message })
      const view = renderRealtime(gateway)
      await screen.findByRole("region", { name: "拉取器" })

      fireEvent.change(screen.getByRole("textbox", { name: "拉取器 ID" }), { target: { value: "poller-x" } })
      fireEvent.change(screen.getByRole("combobox", { name: "拉取的数据流" }), { target: { value: STREAM_ID } })
      fireEvent.change(screen.getByRole("textbox", { name: "拉取地址" }), { target: { value: address } })
      fireEvent.click(screen.getByRole("button", { name: "新建拉取器" }))

      const notice = await screen.findByText(new RegExp(`网关拒绝了这个拉取器`))
      expect(notice.closest("section")?.textContent).toContain(message)
      expect(requestsTo(gateway, "POST", POLLERS_PATH)).toHaveLength(1)
      view.unmount()
    }
  })

  it("are removed on request, and the stream they fetched for stays", async () => {
    const gateway = new FakeGateway(fakeAdmin())
    const pollers: RealtimePollerResponseJson[] = [pollerResponseFixture()]
    gateway.answer("GET", STREAMS_PATH, () => ({ status: 200, body: streamListFixture() }))
    gateway.answer("GET", POLLERS_PATH, () => ({ status: 200, body: { pollers: [...pollers] } }))
    gateway.answer("DELETE", `${POLLERS_PATH}/poller-1`, () => {
      pollers.splice(0, 1)
      return { status: 200, body: pollerResponseFixture() }
    })
    renderRealtime(gateway)

    const panel = await screen.findByRole("region", { name: "拉取器" })
    fireEvent.click(await within(panel).findByRole("button", { name: "移除拉取器 poller-1" }))

    await waitFor(() => expect(requestsTo(gateway, "DELETE", `${POLLERS_PATH}/poller-1`)).toHaveLength(1))
    await waitFor(() => expect(within(panel).queryByText("poller-1")).toBeNull())
    await within(panel).findByText(/没有拉取器/)
  })
})
