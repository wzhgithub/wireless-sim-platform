import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { SessionProvider } from "../../session/SessionContext"
import { FakeGateway } from "../../testing/fakeGateway"
import type { FakeRequest } from "../../testing/fakeGateway"
import { playbackDetailFixture, playbackFramesPageFixture, playbackMetaFixture } from "../api/twinFixtures"
import type { AlgorithmBenchmarkResultJson, DataOriginJson, PlaybackDetailResponseJson, RealtimeEventRecordJson } from "../api/types"
import { captureSavedFiles } from "./testDownloads"
import type { SavedFiles } from "./testDownloads"
import { mcFmResultFixture, raCtcResultFixture, virtRtResultFixture } from "../algorithms/algorithmsFixtures"
import { MC_FM_ID, RA_CTC_ID, VI_RT_ID } from "../algorithms/algorithmsFixtures"
import { FakeSocket, forgetSockets } from "../realtime/fakeSocket"
import { eventRecordFixture, streamListFixture, streamSnapshotFixture } from "../realtime/realtimeFixtures"
import { TwinPageProviders } from "../shared/TwinPageProviders"
import {
  DICTIONARY_PATH,
  RUN_ID,
  SESSION_ID,
  assetSummaryFixture,
  correlationFixture,
  dataRunManifestFixture,
  dictionaryFixture,
  runSummaryFixture,
  snapshotListFixture,
  snapshotResponseFixture,
} from "./datacenterFixtures"
import { errorRowsOf, fieldOriginWords, slotNumberOf } from "./datacenterLogic"
import { DatacenterPage } from "./DatacenterPage"

/**
 * The Run Data Center (features 30–33, 55 and 60, checklist C): what a run left, field by field;
 * its protocol trace stepped through window by window and slot by slot; a reconstruction checked
 * against measured data; the snapshots of a session and where its data comes from; why a metric
 * moved; and its readings as small curves.
 */

const META_PATH = `/api/v1/twin/runs/${RUN_ID}/playback/meta`
const FRAMES_PATH = `/api/v1/twin/runs/${RUN_ID}/playback/frames`
const DETAIL_PATH = `/api/v1/twin/runs/${RUN_ID}/playback/detail`
const CORRELATION_PATH = `/api/v1/twin/runs/${RUN_ID}/correlation`
const SNAPSHOTS_PATH = "/api/v1/twin/snapshots"
const COMPARE_PATH = "/api/v1/twin/algorithms/compare"
const STREAMS_PATH = "/api/v1/realtime/streams"

interface Answers {
  readonly dictionaryStatus?: number
  readonly correlationStatus?: number
  /** What the detail of one node in one window holds; the run's own record unless told otherwise. */
  readonly detail?: (windowIdx: number, nodeId: string) => PlaybackDetailResponseJson
  readonly assets?: readonly ReturnType<typeof assetSummaryFixture>[]
  readonly compareResults?: readonly AlgorithmBenchmarkResultJson[]
}

function serve(gateway: FakeGateway, answers: Answers = {}): void {
  gateway.answer("GET", DICTIONARY_PATH, () =>
    answers.dictionaryStatus === undefined
      ? { status: 200, body: dictionaryFixture() }
      : { status: answers.dictionaryStatus, body: { error_code: "SERVICE_UNAVAILABLE", message: "the dictionary cannot be built now", details: {} } },
  )
  gateway.answer("GET", "/api/v1/runs", () => ({
    status: 200,
    body: [
      runSummaryFixture(),
      runSummaryFixture({ run_id: "run-9", scenario_id: "high-speed-hetero", confidence_level: "hybrid_calibrated" }),
      runSummaryFixture({ run_id: "run-10", scenario_id: "factory-demo-bs-coordination" }),
    ],
  }))
  gateway.answer("GET", `/api/v1/runs/${RUN_ID}`, () => ({ status: 200, body: { manifest: dataRunManifestFixture() } }))
  gateway.answer("GET", META_PATH, () => ({ status: 200, body: playbackMetaFixture({ terminalCount: 6 }) }))
  gateway.answer("GET", FRAMES_PATH, (request) => {
    const query = new URL(request.path, "https://console.local").searchParams
    return { status: 200, body: playbackFramesPageFixture(Number(query.get("from_idx")), Number(query.get("limit")), { terminalCount: 6 }) }
  })
  gateway.answer("GET", DETAIL_PATH, (request) => {
    const query = new URL(request.path, "https://console.local").searchParams
    const windowIdx = Number(query.get("window_idx"))
    const nodeId = query.get("node_id") ?? ""
    return { status: 200, body: answers.detail?.(windowIdx, nodeId) ?? playbackDetailFixture(windowIdx, nodeId) }
  })
  gateway.answer("GET", CORRELATION_PATH, () =>
    answers.correlationStatus === undefined
      ? { status: 200, body: correlationFixture() }
      : { status: answers.correlationStatus, body: { error_code: "RESOURCE_NOT_FOUND", message: "no such run", details: {} } },
  )
  gateway.answer("GET", "/api/v1/assets", () => ({ status: 200, body: [...(answers.assets ?? [assetSummaryFixture(), assetSummaryFixture({ asset_id: "sinr-1", version: "2.0.0", kind: "archive_curve", sha256: "a".repeat(64), usable_as_measured_sinr_trace: true, has_reference_signal_power_s: true, has_noise_plus_interference: true })])] }))
  gateway.answer("GET", "/api/v1/twin/algorithms", () => ({ status: 200, body: { algorithms: [VI_RT_ID, MC_FM_ID, RA_CTC_ID].map((id) => ({ plugin_id: id, plugin_version: "1.0.0", algorithm_id: id, name: id, provenance: "registered", param_schema: {}, metric_names: [] })) } }))
  gateway.answer("POST", COMPARE_PATH, () => ({
    status: 200,
    body: { results: [...(answers.compareResults ?? [virtRtResultFixture(), mcFmResultFixture(), raCtcResultFixture("archive_curve", { input: { run_id: "run-9", venue_id: null, dataset_uri: "sinr-1@2.0.0", dataset_sha256: "a".repeat(64), seed: 42 } })])] },
  }))
  gateway.answer("GET", STREAMS_PATH, () => ({ status: 200, body: streamListFixture() }))
  gateway.answer("GET", "/api/v1/realtime/streams/site-lab-01/snapshot", () => ({ status: 200, body: streamSnapshotFixture([]) }))
}

/** Serves the snapshots of the session the page is opened on, keeping them as the gateway does. */
function serveSnapshots(gateway: FakeGateway, initial: readonly ReturnType<typeof snapshotResponseFixture>[] = [snapshotResponseFixture()]): ReturnType<typeof snapshotResponseFixture>[] {
  const stored = [...initial]
  gateway.answer("GET", SNAPSHOTS_PATH, () => ({ status: 200, body: snapshotListFixture(stored) }))
  gateway.answer("POST", SNAPSHOTS_PATH, (request) => {
    const body = request.body as { name: string; run_id: string | null; sim_time_s: number; state: unknown }
    const saved = snapshotResponseFixture({ snapshot_id: `snap-${stored.length + 1}`, name: body.name, run_id: body.run_id, sim_time_s: body.sim_time_s, state: body.state as Record<string, unknown> })
    stored.push(saved)
    return { status: 201, body: saved }
  })
  gateway.answer("GET", `${SNAPSHOTS_PATH}/snap-1`, () => ({ status: 200, body: stored[0] ?? snapshotResponseFixture() }))
  gateway.answer("DELETE", `${SNAPSHOTS_PATH}/snap-2`, (request) => {
    stored.splice(1, 1)
    request.status = 204
    return { status: 204, body: undefined }
  })
  return stored
}

function renderDatacenter(gateway: FakeGateway, path = `/twin/datacenter?run_id=${RUN_ID}&session_id=${SESSION_ID}`): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <SessionProvider fetch={gateway.fetch}>
        <TwinPageProviders>
          <DatacenterPage />
        </TwinPageProviders>
      </SessionProvider>
    </MemoryRouter>,
  )
}

/** The name of the control that chooses a terminal: the plain word for one, as the default vocabulary gives it. */
const TERMINAL_LABEL = /^终端/

const requestsTo = (gateway: FakeGateway, method: string, path: string): FakeRequest[] =>
  gateway.requests.filter((request) => request.method === method && request.path.startsWith(path))

const bodyOf = (request: FakeRequest): Record<string, unknown> => request.body as Record<string, unknown>

/** Waits until the page has read the run's shape and its first window. */
async function opened(gateway: FakeGateway): Promise<void> {
  await screen.findByRole("table", { name: "字段字典表" })
  await screen.findByRole("region", { name: "窗口回溯" })
  await waitFor(() => expect(requestsTo(gateway, "GET", FRAMES_PATH).length).toBeGreaterThan(0))
}

beforeEach(() => {
  forgetSockets()
  vi.stubGlobal("WebSocket", FakeSocket)
})

afterEach(() => {
  vi.unstubAllGlobals()
  capture?.restore()
  capture = null
  window.localStorage.clear()
})

/** Keeps the files the page saves from now on. */
const captureFiles = (): SavedFiles => {
  capture = captureSavedFiles()
  return capture
}

let capture: SavedFiles | null = null

describe("the field dictionary", () => {
  it("lists every field of every kind of data the backend's dictionary names, with the source each belongs to", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderDatacenter(gateway)

    const table = await screen.findByRole("table", { name: "字段字典表" })
    // One row of column names, then one for each of the dictionary's nine fields.
    expect(within(table).getAllByRole("row")).toHaveLength(10)
    expect(table.textContent).toContain("terminals[].rsrp_dbm")
    expect(table.textContent).toContain("knobs.node.enabled.value")
    expect(table.textContent).toContain("events[].payload")
    expect(table.textContent).toContain("Packet trace")
    expect(table.textContent).toContain("dBm")
    const sources = screen.getByRole("combobox", { name: "数据来源" })
    expect(within(sources).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "全部来源",
      "Engine Capability Manifest",
      "Packet trace",
      "Playback window",
      "Realtime event (IDL v1)",
    ])
    // The dictionary is the backend's own: nothing of it is written in the console.
    expect(gateway.requests.filter((request) => request.path === DICTIONARY_PATH)).toHaveLength(1)
  })

  it("searches the fields, and keeps those of one source", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderDatacenter(gateway)
    await screen.findByRole("table", { name: "字段字典表" })

    fireEvent.change(screen.getByRole("searchbox", { name: "搜索字段" }), { target: { value: "rsrp" } })
    expect(within(screen.getByRole("table", { name: "字段字典表" })).getAllByRole("row")).toHaveLength(2)

    fireEvent.change(screen.getByRole("searchbox", { name: "搜索字段" }), { target: { value: "" } })
    fireEvent.change(screen.getByRole("combobox", { name: "数据来源" }), { target: { value: "packet_trace" } })
    expect(within(screen.getByRole("table", { name: "字段字典表" })).getAllByRole("row")).toHaveLength(5)

    fireEvent.change(screen.getByRole("combobox", { name: "数据来源" }), { target: { value: "" } })
    fireEvent.change(screen.getByRole("searchbox", { name: "搜索字段" }), { target: { value: "nothing named so" } })
    expect(screen.getByText(/没有符合这些条件的字段/)).toBeDefined()
  })

  it("says of each field what stands behind it, as the gateway's answer does, and of a field that is not a quantity that nothing does", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderDatacenter(gateway)
    const table = await screen.findByRole("table", { name: "字段字典表" })

    // The glossary's Data Origin is its own column, beside the kind of data a field lies in.
    expect(within(table).getAllByRole("columnheader").map((header) => header.textContent)).toContain("数据来源")
    const cellsOf = (path: string): readonly string[] => {
      // The row of the field asked for, among the rows of the body; the row of column names has no cells.
      for (const row of within(table).getAllByRole("row")) {
        const cells = within(row).queryAllByRole("cell")
        if (cells[0]?.textContent === path) {
          return cells.map((cell) => cell.textContent ?? "")
        }
      }
      throw new Error(`the dictionary lists no field ${path}`)
    }
    // A hop's power is a quantity the engine counted in the run: the five kinds and who computed it, in Chinese.
    expect(cellsOf("rx_power_dbm")).toEqual(["rx_power_dbm", "Packet trace", "number", "dBm", "=HYPERLINK(\"http://x\")", "仿真引擎统计 · 仿真引擎", "查看样例"])
    expect(cellsOf("events[].payload").at(-2)).toBe("网络身份或事件")
    expect(cellsOf("knobs.node.enabled.value").at(-2)).toBe("配置")
    // An identifier names a flow; it is not a quantity, the gateway answers no origin for it, and the page says none.
    expect(cellsOf("flow_id").at(-2)).toBe("—")
    // The dictionary stays the backend's own: the page reads each origin off its answer.
    expect(gateway.requests.filter((request) => request.path === DICTIONARY_PATH)).toHaveLength(1)
  })

  it("shows a field's sample as JSON", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderDatacenter(gateway)
    await screen.findByRole("table", { name: "字段字典表" })

    fireEvent.click(screen.getByRole("button", { name: "查看样例 rx_power_dbm（Packet trace）" }))
    const sample = await screen.findByRole("region", { name: "字段样例" })
    expect(sample.textContent).toContain("rx_power_dbm · 来自 Packet trace")
    expect(sample.textContent).toContain("-88.5")

    fireEvent.click(screen.getByRole("button", { name: "查看样例 events[].payload（Realtime event (IDL v1)）" }))
    await waitFor(() => expect(screen.getByRole("region", { name: "字段样例" }).textContent).toContain('"position_m": ['))
  })

  it("shows the sample of the field that was asked for, where two kinds of data have a field of the same name", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    // The dictionary names a field by where it lies and the data it lies in: `rx_power_dbm` is a field of a packet and of a window alike.
    const dictionary = dictionaryFixture()
    gateway.answer("GET", DICTIONARY_PATH, () => ({
      status: 200,
      body: {
        ...dictionary,
        fields: [
          ...dictionary.fields,
          { source_id: "playback_frame", path: "rx_power_dbm", type: "number", unit: "dBm", description: "A terminal's received power over a window.", sample: -70.25, origin: { kind: "engine_statistic", computed_by: "simulation_engine", asked_of: null, is_estimate: false, note: "" } },
        ],
      },
    }))
    renderDatacenter(gateway)
    await screen.findByRole("table", { name: "字段字典表" })

    fireEvent.click(screen.getByRole("button", { name: "查看样例 rx_power_dbm（Playback window）" }))

    const sample = await screen.findByRole("region", { name: "字段样例" })
    expect(sample.textContent).toContain("rx_power_dbm · 来自 Playback window")
    expect(sample.textContent).toContain("-70.25")
    expect(sample.textContent).not.toContain("-88.5")
  })

  it("downloads the field table as CSV with every cell a spreadsheet would read as a formula written as text, and as JSON", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    const saved = captureFiles()
    renderDatacenter(gateway)
    await screen.findByRole("table", { name: "字段字典表" })

    fireEvent.click(screen.getByRole("button", { name: "下载字段表 CSV" }))
    fireEvent.click(screen.getByRole("button", { name: "下载字段表 JSON" }))

    await waitFor(() => expect(saved.names).toEqual(["data-dictionary.csv", "data-dictionary.json"]))
    const csv = await saved.textOf("data-dictionary.csv")
    expect(csv).toContain("source_id,path,type,unit,description,sample,origin_kind,origin_computed_by,origin_is_estimate")
    // A description and a sample that begin as formulas do are written with an apostrophe; a negative number is not.
    expect(csv).toContain(`'=HYPERLINK(""http://x"")`)
    expect(csv).toContain(`'+SUM(A1:A9)`)
    expect(csv).toContain(",-88.5")
    expect(csv).not.toContain(",-'88.5")
    // What stands behind a field is written in the gateway's own words, as the rest of its row is.
    expect(csv).toContain(",engine_statistic,simulation_engine,false\n")
    expect(csv).toContain(",network_event,,false\n")
    // An identifier is not a quantity: nothing stands behind it, and the three cells are left empty.
    expect(csv).toContain("packet_trace,flow_id,string,,The flow a packet belongs to.,flow-1,,,\n")
    const json = JSON.parse(await saved.textOf("data-dictionary.json")) as {
      fields: { path: string; origin: { kind: string; computed_by: string } | null }[]
      sources: { schema_sha256: string }[]
    }
    expect(json.fields.map((field) => field.path)).toContain("events[].payload")
    expect(json.sources[1]?.schema_sha256).toBe("2".repeat(64))
    // The JSON keeps each field whole, as the gateway answered it.
    expect(json.fields.find((field) => field.path === "rx_power_dbm")?.origin).toEqual({ kind: "engine_statistic", computed_by: "simulation_engine", asked_of: null, is_estimate: false, note: "" })
    expect(json.fields.find((field) => field.path === "flow_id")?.origin).toBeNull()
  })
})

describe("what stands behind a field of the dictionary, in words", () => {
  const origin = (kind: DataOriginJson["kind"], computedBy = "", estimate = false, askedOf: string | null = null): DataOriginJson => ({
    kind,
    computed_by: computedBy,
    asked_of: askedOf,
    is_estimate: estimate,
    note: "",
  })

  it("names each of the five things the glossary says can stand behind a value, and who computed it, in Chinese", () => {
    expect(fieldOriginWords(origin("configuration"))).toBe("配置")
    expect(fieldOriginWords(origin("engine_statistic", "simulation_engine"))).toBe("仿真引擎统计 · 仿真引擎")
    expect(fieldOriginWords(origin("network_event"))).toBe("网络身份或事件")
    expect(fieldOriginWords(origin("collected_data", "measurement"))).toBe("由真实采集数据资产推导 · 实测")
    expect(fieldOriginWords(origin("geometry", "sionna_rt", true))).toBe("由几何推导 · Sionna RT · 估算")
  })

  it("marks an estimate as one, so that it is never read as an exact value", () => {
    // A coverage field's values and a station recommendation are link budgets over geometry: estimates, whatever traced them.
    expect(fieldOriginWords(origin("geometry", "", true))).toBe("由几何推导 · 估算")
    expect(fieldOriginWords(origin("geometry", "builtin_ray_caster", true))).toBe("由几何推导 · 内置射线投射器 · 估算")
    // An engine statistic is not an estimate, and is not marked as one.
    expect(fieldOriginWords(origin("engine_statistic", "simulation_engine"))).not.toContain("估算")
  })

  it("says when a field was asked of a tracer this host did not have, and another traced it", () => {
    expect(fieldOriginWords(origin("geometry", "builtin_ray_caster", true, "sionna_rt"))).toBe("由几何推导 · 内置射线投射器（请求由 Sionna RT 计算，这台主机上没有它） · 估算")
  })

  it("says of nothing, for a field that is not a quantity", () => {
    expect(fieldOriginWords(null)).toBeNull()
  })
})

describe("the trace of a run, window by window and slot by slot", () => {
  it("reads the window the playhead is on when it moves there", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderDatacenter(gateway)
    await opened(gateway)

    // The window the playhead is on, and the first fifty windows for the curves.
    expect(requestsTo(gateway, "GET", FRAMES_PATH).map((request) => request.path).sort()).toEqual([`${FRAMES_PATH}?from_idx=0&limit=1`, `${FRAMES_PATH}?from_idx=0&limit=50`])
    fireEvent.click(screen.getByRole("button", { name: "下一窗" }))
    await waitFor(() => expect(requestsTo(gateway, "GET", FRAMES_PATH).at(-1)?.path).toBe(`${FRAMES_PATH}?from_idx=1&limit=1`))
    expect(screen.getByRole("button", { name: "上一窗" }).hasAttribute("disabled")).toBe(false)

    fireEvent.click(screen.getByRole("button", { name: "上一窗" }))
    await waitFor(() => expect(screen.getByRole("button", { name: "上一窗" }).hasAttribute("disabled")).toBe(true))
    fireEvent.click(screen.getByRole("button", { name: "下一窗" }))
    await waitFor(() => expect(screen.getByRole("button", { name: "下一窗" }).hasAttribute("disabled")).toBe(false))
  })

  it("steps one millisecond slot at a time through a node's resource blocks, numbered across the whole run", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderDatacenter(gateway)
    await opened(gateway)

    fireEvent.change(screen.getByRole("spinbutton", { name: "窗口序号" }), { target: { value: "120" } })
    fireEvent.click(screen.getByRole("button", { name: "跳到窗口" }))
    fireEvent.change(await screen.findByRole("combobox", { name: TERMINAL_LABEL }), { target: { value: "ue-002" } })

    await waitFor(() => expect(requestsTo(gateway, "GET", DETAIL_PATH).at(-1)?.path).toBe(`${DETAIL_PATH}?window_idx=120&node_id=ue-002`))
    const slot = await screen.findByRole("status", { name: "当前时隙" })
    // The engine numbers a slot across the whole run: the first slot of window 120 is slot 12000, not 0.
    expect(slot.textContent).toContain("时隙 12000")
    expect(slot.textContent).toContain("窗口内第 1 个")
    const bar = within(screen.getByRole("region", { name: "窗口回溯" })).getByRole("img", { name: "时隙资源分配" })
    expect(bar.querySelectorAll("[data-prb-span]").length).toBeGreaterThan(0)

    fireEvent.click(screen.getByRole("button", { name: "下一时隙" }))
    await waitFor(() => expect(screen.getByRole("status", { name: "当前时隙" }).textContent).toContain("时隙 12001"))
    // The node is given blocks in every other slot of this window: the second slot holds none for it.
    expect(screen.getByRole("img", { name: "时隙资源分配" }).getAttribute("aria-description")).toContain("没有分配给该节点")

    fireEvent.click(screen.getByRole("button", { name: "下一时隙" }))
    await waitFor(() => expect(screen.getByRole("status", { name: "当前时隙" }).textContent).toContain("时隙 12002"))
    expect(screen.getByRole("img", { name: "时隙资源分配" }).getAttribute("aria-description")).toContain("4 个资源块")
  })

  it("leaves the resource bar empty and says why when a run kept no record of resource blocks", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { detail: (windowIdx) => ({ run_id: RUN_ID, window_idx: windowIdx, node_id: "ue-002", prb_allocations: [], packets: [] }) })
    renderDatacenter(gateway)
    await opened(gateway)

    fireEvent.change(await screen.findByRole("combobox", { name: TERMINAL_LABEL }), { target: { value: "ue-002" } })

    await screen.findByText(/没有保留这一窗口的资源块分配记录/)
    expect(screen.getByRole("img", { name: "时隙资源分配" }).querySelectorAll("[data-prb-span]")).toHaveLength(0)
    fireEvent.click(screen.getByRole("button", { name: "下一时隙" }))
    expect(screen.getByRole("status", { name: "当前时隙" }).textContent).toContain("时隙 1")
  })

  it("filters the events of the window by their kind", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderDatacenter(gateway)
    await opened(gateway)

    fireEvent.change(await screen.findByRole("combobox", { name: TERMINAL_LABEL }), { target: { value: "ue-002" } })
    // Window 0 holds two packets of the node, the second of which failed its CRC.
    const events = await screen.findByRole("table", { name: "窗口内的事件表" })
    await waitFor(() => expect(within(events).getAllByRole("row")).toHaveLength(2))
    expect(events.textContent).toContain("CRC_FAILED")

    fireEvent.change(screen.getByRole("combobox", { name: "事件类型" }), { target: { value: "handover" } })
    // The first window holds no handover: the list says so instead of showing an empty table.
    await screen.findByText(/这个窗口里没有这一类事件/)
    expect(screen.queryByRole("table", { name: "窗口内的事件表" })).toBeNull()

    // Window 120 is where terminal ue-004 changes its serving station.
    fireEvent.change(screen.getByRole("combobox", { name: "事件类型" }), { target: { value: "" } })
    fireEvent.change(screen.getByRole("spinbutton", { name: "窗口序号" }), { target: { value: "120" } })
    fireEvent.click(screen.getByRole("button", { name: "跳到窗口" }))
    await waitFor(() => expect(screen.getByRole("table", { name: "窗口内的事件表" }).textContent).toContain("ue-004"))
    fireEvent.change(screen.getByRole("combobox", { name: "事件类型" }), { target: { value: "occlusion" } })
    await screen.findByText(/这个窗口里没有这一类事件/)
    fireEvent.change(screen.getByRole("spinbutton", { name: "窗口序号" }), { target: { value: "150" } })
    fireEvent.click(screen.getByRole("button", { name: "跳到窗口" }))
    await waitFor(() => expect(within(screen.getByRole("table", { name: "窗口内的事件表" })).getAllByRole("row")).toHaveLength(2))
  })

  it("exports the whole window as CSV and as JSON, with the run's confidence in every file", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    const saved = captureFiles()
    renderDatacenter(gateway)
    await opened(gateway)

    fireEvent.click(screen.getByRole("button", { name: "导出本窗口 CSV" }))
    fireEvent.click(screen.getByRole("button", { name: "导出本窗口 JSON" }))

    await waitFor(() => expect(saved.names).toEqual([`run-1-window-000000-terminals.csv`, `run-1-window-000000-terminals.json`]))
    const csv = await saved.textOf("run-1-window-000000-terminals.csv")
    expect(csv).toContain("run_id,confidence_level,estimated")
    expect(csv).toContain("model_assumption")
    // Six terminals of the window, one line each.
    expect(csv.split("\n").filter((line) => line.includes("ue-00"))).toHaveLength(6)
    const json = JSON.parse(await saved.textOf("run-1-window-000000-terminals.json")) as { provenance: { confidence_level: string }; rows: { node_id: string }[] }
    expect(json.provenance.confidence_level).toBe("model_assumption")
    expect(json.rows).toHaveLength(6)
  })
})

describe("a reconstruction checked against measured data", () => {
  it("pairs a measured asset and a historical run with the registered algorithms, and lists MAE, NMAE and RMSE by method", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderDatacenter(gateway)
    await opened(gateway)

    const assets = screen.getByRole("combobox", { name: "实测采样资产" })
    expect(within(assets).getAllByRole("option").map((option) => option.textContent)).toEqual(["不绑定资产", "walk-1@1.0.0 · link_loss_or_snr", "sinr-1@2.0.0 · archive_curve"])
    fireEvent.change(assets, { target: { value: "sinr-1@2.0.0" } })
    const runs = screen.getByRole("combobox", { name: "历史运行" })
    expect(within(runs).getAllByRole("option").length).toBe(4)
    fireEvent.change(runs, { target: { value: "run-9" } })
    fireEvent.click(screen.getByRole("button", { name: "验证重构" }))

    await waitFor(() => expect(requestsTo(gateway, "POST", COMPARE_PATH)).toHaveLength(1))
    expect(bodyOf(requestsTo(gateway, "POST", COMPARE_PATH)[0]!)).toEqual({
      algorithm_ids: [VI_RT_ID, MC_FM_ID, RA_CTC_ID],
      input: { run_id: "run-9", venue_id: null, dataset_uri: "sinr-1@2.0.0", dataset_sha256: "a".repeat(64), seed: 42 },
      params: {},
    })

    const table = await screen.findByRole("table", { name: "重构误差表" })
    // MC-FM scores four reconstructions and its own result; RA-CTC was set beside the archived curve.
    expect(table.textContent).toContain("2.35 dB")
    expect(table.textContent).toContain("0.047")
    expect(table.textContent).toContain("3.12 dB")
    expect(table.textContent).toContain("mc_fm")
    expect(table.textContent).toContain("idw")
    expect(table.textContent).toContain("archive_queue")
    expect(table.textContent).toContain("1.2 packets")
    // Where each error comes from is said: the scripts' own model, or the archived curve.
    expect(table.textContent).toContain("脚本模型估算")
    expect(table.textContent).toContain("归档曲线")
    await screen.findByRole("img", { name: "mc_fm error" })
    expect(screen.getByRole("table", { name: "历史运行表" }).textContent).toContain("hybrid_calibrated")
  })
})

describe("the snapshots of a session, and where its data comes from", () => {
  it("are saved, listed, restored to the page, downloaded and deleted", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    serveSnapshots(gateway)
    renderDatacenter(gateway)
    await opened(gateway)

    const table = screen.getByRole("table", { name: "快照表" })
    expect(table.textContent).toContain("第十秒的视角")
    expect(requestsTo(gateway, "GET", SNAPSHOTS_PATH)[0]?.path).toBe(`${SNAPSHOTS_PATH}?session_id=${SESSION_ID}`)

    fireEvent.change(screen.getByRole("textbox", { name: "快照名称" }), { target: { value: "第二十秒" } })
    fireEvent.change(screen.getByRole("spinbutton", { name: "时刻（秒）" }), { target: { value: "20" } })
    fireEvent.click(screen.getByRole("button", { name: "保存快照" }))
    await waitFor(() => expect(requestsTo(gateway, "POST", SNAPSHOTS_PATH)).toHaveLength(1))
    const saved = bodyOf(requestsTo(gateway, "POST", SNAPSHOTS_PATH)[0]!)
    expect(saved["session_id"]).toBe(SESSION_ID)
    expect(saved["name"]).toBe("第二十秒")
    expect(saved["run_id"]).toBe(RUN_ID)
    expect(saved["sim_time_s"]).toBe(20)
    expect(saved["state"]).toEqual({ run_id: RUN_ID, window_index: 0, terminal_id: null })
    await waitFor(() => expect(within(screen.getByRole("table", { name: "快照表" })).getAllByRole("row")).toHaveLength(3))

    // Restoring puts the page back where the snapshot was taken: at the tenth second, in window 100.
    fireEvent.click(screen.getByRole("button", { name: "恢复「第十秒的视角」" }))
    await waitFor(() => expect(requestsTo(gateway, "GET", `${SNAPSHOTS_PATH}/snap-1`)).toHaveLength(1))
    await waitFor(() => expect(requestsTo(gateway, "GET", FRAMES_PATH).at(-1)?.path).toBe(`${FRAMES_PATH}?from_idx=100&limit=1`))
    await screen.findByText(/已恢复快照「第十秒的视角」/)

    const files = captureFiles()
    fireEvent.click(screen.getByRole("button", { name: "下载「第十秒的视角」" }))
    await waitFor(() => expect(files.names).toEqual(["snap-1.json"]))
    expect(await files.textOf("snap-1.json")).toContain('"name": "第十秒的视角"')

    fireEvent.click(screen.getByRole("button", { name: "删除「第二十秒」" }))
    await waitFor(() => expect(requestsTo(gateway, "DELETE", `${SNAPSHOTS_PATH}/snap-2`)).toHaveLength(1))
    await waitFor(() => expect(within(screen.getByRole("table", { name: "快照表" })).getAllByRole("row")).toHaveLength(2))
  })

  it("lists where a run's data comes from, by digest, with the channel authority an asset can carry and how far it may be trusted", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    serveSnapshots(gateway, [])
    renderDatacenter(gateway)

    const panel = await screen.findByRole("region", { name: "数据来源与适用范围" })
    const table = await within(panel).findByRole("table", { name: "数据来源表" })
    const text = table.textContent ?? ""
    expect(text).toContain("场景规格")
    expect(text).toContain("构建计划")
    expect(text).toContain("walk-1@1.0.0")
    expect(text).toContain("bbbbbbbb")
    // An asset a measured SINR trace may be built on is told from a plain measured loss trace.
    expect(text).toContain("measured_sinr_trace")
    expect(text).toContain("measured_loss_trace")
    expect(text).toContain("physical_model")
    // Every row says how far the run's numbers may be trusted, in the run's own confidence level.
    expect(text).toContain("模型假定")
    expect(panel.textContent).toContain("未经实测校准")
    expect(panel.textContent).toContain("plugins_examples.handover_a3@1.0.0")
  })
})

describe("why a metric moved", () => {
  it("shows the factors the platform weighed, how each lines up with the metric, and the one that explains most", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderDatacenter(gateway)
    await opened(gateway)

    const metric = screen.getByRole("combobox", { name: "指标" })
    fireEvent.change(metric, { target: { value: "sinr_db" } })
    fireEvent.change(await screen.findByRole("combobox", { name: "分析的终端" }), { target: { value: "ue-002" } })
    fireEvent.click(screen.getByRole("button", { name: "分析原因" }))

    await waitFor(() => expect(requestsTo(gateway, "GET", CORRELATION_PATH).at(-1)?.path).toBe(`${CORRELATION_PATH}?metric=sinr_db&node_id=ue-002`))
    const panel = screen.getByRole("region", { name: "关联分析" })
    await within(panel).findByText(/ue-002 fell in 24 windows/)
    const table = within(panel).getByRole("table", { name: "关联因子表" })
    expect(within(table).getAllByRole("row")).toHaveLength(4)
    expect(table.textContent).toContain("遮挡")
    expect(table.textContent).toContain("小区切换")
    expect(table.textContent).toContain("干扰")
    expect(table.textContent).toContain("-0.82")
    expect(table.textContent).toContain("61%")
    expect(table.textContent).toContain("主要因子")
    // The report is a correlation; the page never calls it a cause.
    expect(panel.textContent).toContain("相关不等于因果")
  })

  it("says when the gateway has no report for a run, and keeps the rest of the page", async () => {
    const gateway = new FakeGateway()
    serve(gateway, { correlationStatus: 404, dictionaryStatus: 503 })
    renderDatacenter(gateway)

    await screen.findByText(/无法读取字段字典/)
    fireEvent.click(await screen.findByRole("button", { name: "分析原因" }))
    await screen.findByText(/无法分析这次运行/)
    expect(screen.getByRole("region", { name: "窗口回溯" })).toBeDefined()
  })
})

describe("the readings of a run as small curves", () => {
  it("are drawn from the playback's windows, and each says it is the engine's own measure", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderDatacenter(gateway)

    const curve = await screen.findByRole("img", { name: "全网平均 SINR 迷你曲线" })
    const card = curve.closest("li")
    expect(card?.textContent).toContain("模型假定")
    expect(card?.textContent).toContain("引擎计算")
    expect(card?.textContent).not.toContain("实测（实时）")
  })

  it("are drawn from a live stream's events when asked, and each says it was measured live", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    renderDatacenter(gateway)
    await screen.findByRole("img", { name: "全网平均 SINR 迷你曲线" })

    fireEvent.change(screen.getByRole("combobox", { name: "读数来源" }), { target: { value: "live" } })
    fireEvent.change(await screen.findByRole("combobox", { name: "实时数据流" }), { target: { value: "site-lab-01" } })
    await waitFor(() => expect(FakeSocket.instances.length).toBeGreaterThan(0))
    const radio = (seq: number, second: string, rsrp: number): RealtimeEventRecordJson => {
      const stamp = `2026-12-26T02:00:${second}.000Z`
      return eventRecordFixture({
        index: seq,
        event_time_utc: stamp,
        event: { ...eventRecordFixture().event, event_id: `evt-${seq}`, seq, timestamp_utc: stamp, event_type: "rf_measurement", payload: { rsrp_dbm: rsrp, sinr_db: 9.9 } },
      })
    }
    await act(async () => {
      FakeSocket.newest().receive(radio(182, "01", -88.5))
      FakeSocket.newest().receive(radio(183, "02", -87.1))
    })

    const curve = await screen.findByRole("img", { name: "agv-01 · rsrp_dbm 迷你曲线" })
    const card = curve.closest("li")
    expect(card?.textContent).toContain("实测（实时）")
    expect(card?.textContent).toContain("-87.1 dBm")
    expect(card?.textContent).not.toContain("引擎计算")
  })
})

describe("the errors of a reconstruction", () => {
  it("are grouped by the method each belongs to, whatever the algorithm names it", () => {
    const rows = errorRowsOf([mcFmResultFixture()])
    expect(rows.map((row) => [row.method, row.mae?.value, row.nmae?.value, row.rmse?.value])).toEqual([
      ["本算法", 2.35, 0.047, 3.12],
      ["mc_fm", 2.35, undefined, undefined],
      ["idw", 3.41, undefined, undefined],
    ])
  })
})

describe("where a slot is numbered", () => {
  it("counts a slot across the whole run, as the engine does: the first slot of window 120 is 12000", () => {
    const detail = playbackDetailFixture(120, "ue-002")
    expect(slotNumberOf(detail, 0, 12, 100)).toBe(12000)
    expect(slotNumberOf(detail, 37, 12, 100)).toBe(12037)
    // A window of 250 ms holds 250 slots.
    expect(slotNumberOf(playbackDetailFixture(4, "ue-002", 0.001), 249, 0.4, 250)).toBe(649)
  })

  it("is still numbered by the clock where the run kept no record of resource blocks", () => {
    const empty = { run_id: RUN_ID, window_idx: 120, node_id: "ue-002", prb_allocations: [], packets: [] }
    expect(slotNumberOf(empty, 0, 12, 100)).toBe(12000)
    expect(slotNumberOf(empty, 99, 12, 100)).toBe(12099)
  })
})

describe("when the gateway has no runs yet", () => {
  it("asks for neither playback frames nor slot detail for an empty run id", async () => {
    const gateway = new FakeGateway()
    serve(gateway)
    gateway.answer("GET", "/api/v1/runs", () => ({ status: 200, body: [] }))

    renderDatacenter(gateway, "/twin/datacenter")

    await screen.findByText(/共 \d+ 个字段/)
    const playbackCalls = gateway.requests.filter((request) => request.path.includes("/playback/"))
    expect(playbackCalls).toEqual([])
  })
})
