import { configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter } from "react-router-dom"
import { afterEach, describe, expect, it, vi } from "vitest"
import { SessionProvider } from "../../session/SessionContext"
import { FakeGateway } from "../../testing/fakeGateway"
import type { FakeRequest } from "../../testing/fakeGateway"
import type { TwinRecomputeResponseJson } from "../../twin/api/types"
import {
  BASE_RUN_ID,
  DOG,
  EDIT_RUN_ID,
  SECOND_RUN_ID,
  OTHER_STATION,
  SESSION_ID,
  VIRTUAL_STATION,
  biasFitFixture,
  comparisonFixture,
  coverageFieldFixture,
  estimateFixture,
  labFieldRefsFixture,
  recommendationFixture,
  runSummaryFixture,
  walkRoutesFixture,
  workbenchBundleFixture,
  workbenchFrame,
  workbenchMeta,
  workbenchVenueFixture,
} from "../../twin/workbench/workbenchFixtures"
import { readSceneBundleFile as readScene, sceneExportDocument as exportDocument } from "../../twin/workbench/workbenchApi"

const metaOfRun = workbenchMeta
import { TwinWorkbenchPage } from "./TwinWorkbenchPage"

// The simulated browser draws a coverage field of a thousand cells and every panel for each step a test takes.
vi.setConfig({ testTimeout: 30000 })

/** How long a lookup may take: the machine the tests run on is shared, and a second is not always enough. */
const LOOKUP_MS = 10000
configure({ asyncUtilTimeout: LOOKUP_MS })

/**
 * The workbench against the gateway's documented answers. Every request goes through the stand-in
 * network exactly as it would through the gateway's routes in `wsim/gateway/twin_routes.py`.
 */

const SESSIONS = "/api/v1/twin/sessions"
const sessionRoute = (part: string): string => `${SESSIONS}/${SESSION_ID}/${part}`

interface Answers {
  /** How the recomputation of an edit stands, by the edit's number; an edit named here is answered as given, every time. */
  readonly recompute?: Readonly<Record<number, Readonly<Record<string, unknown>>>>
  /** The first edit's recomputation waits until the second edit has been sent, and is then cancelled as superseded. */
  readonly supersedeFirst?: boolean
  /** While this answers false, every recomputation is answered as pending: a test holds the engine until it has looked at the estimate. */
  readonly hold?: () => boolean
  /** Refuse the edits with these numbers as the gateway would. */
  readonly refused?: Readonly<Record<number, { readonly status: number; readonly code: string }>>
  /** What the gateway answers the first run of the session with. */
  readonly firstRun?: { readonly status: number; readonly body: unknown }
  readonly venueStatus?: number
  /** The venue ships the laboratory's eleven ray fields and three measured walks. */
  readonly labFields?: boolean
}

/** Whether a box is ticked, a control is disabled, and what an element says: this console's tests use no matcher library. */
const checked = (element: HTMLElement): boolean => (element as HTMLInputElement).checked
const isDisabled = (element: HTMLElement): boolean => (element as HTMLButtonElement).disabled
const textOf = (element: HTMLElement): string => element.textContent ?? ""

const sent = (gateway: FakeGateway, method: string, path: string): FakeRequest[] =>
  gateway.requests.filter((request) => request.method === method && request.path === path)

const bodyOf = (request: FakeRequest | undefined): Record<string, unknown> =>
  typeof request?.body === "object" && request.body !== null ? (request.body as Record<string, unknown>) : {}

/** Serves the scene library, the small laboratory, its sessions, runs and playback. */
function serveWorkbench(gateway: FakeGateway, answers: Answers = {}): void {
  const bundle = workbenchBundleFixture()
  const venue = workbenchVenueFixture(
    answers.labFields ? { precomputed_fields: labFieldRefsFixture(), routes: [...workbenchVenueFixture().routes, ...walkRoutesFixture()] } : {},
  )
  gateway.answer("GET", "/api/v1/twin/scenes", () => ({
    status: 200,
    body: {
      bundles: [
        {
          bundle_id: bundle.bundle_id,
          name: bundle.name,
          venue_id: bundle.venue.venue_id,
          venue_version: bundle.venue.version,
          sha256: "e".repeat(64),
          owner_user_id: null,
          created_at: "2026-12-25T08:00:00Z",
        },
      ],
    },
  }))
  gateway.answer("GET", `/api/v1/twin/scenes/${bundle.bundle_id}`, () => ({
    status: 200,
    body: { bundle, sha256: "e".repeat(64), owner_user_id: null, created_at: "2026-12-25T08:00:00Z" },
  }))
  gateway.answer("GET", "/api/v1/twin/venues/lab-studio/versions/1.0.0", () =>
    answers.venueStatus === undefined
      ? { status: 200, body: { venue, sha256: "d".repeat(64), owner_user_id: null, created_at: "2026-12-25T08:00:00Z" } }
      : { status: answers.venueStatus, body: { error_code: "RESOURCE_NOT_FOUND", message: "no venue", details: {} } },
  )
  gateway.answer("POST", SESSIONS, () => ({
    status: 201,
    body: {
      session_id: SESSION_ID,
      owner_user_id: "usr-researcher",
      engine_backend: "python_ref",
      window_ms: 100,
      venue: bundle.venue,
      latest_edit_seq: null,
      base_run_id: null,
      created_at: "2026-12-25T08:00:00Z",
      updated_at: "2026-12-25T08:00:00Z",
    },
  }))
  gateway.answer("GET", SESSIONS, () => ({ status: 200, body: [] }))
  gateway.answer("GET", `/api/v1/twin/sessions/${SESSION_ID}`, () => ({
    status: 200,
    body: {
      session_id: SESSION_ID,
      owner_user_id: "usr-researcher",
      engine_backend: "python_ref",
      window_ms: 100,
      venue: bundle.venue,
      latest_edit_seq: sent(gateway, "POST", sessionRoute("recompute")).length,
      base_run_id: BASE_RUN_ID,
      created_at: "2026-12-25T08:00:00Z",
      updated_at: "2026-12-25T08:00:00Z",
    },
  }))
  let runsQueued = 0
  gateway.answer("POST", sessionRoute("run"), () => {
    runsQueued += 1
    const runId = runsQueued === 1 ? BASE_RUN_ID : `run-scene-${runsQueued}`
    return answers.firstRun === undefined
      ? { status: 202, body: { job_id: runsQueued === 1 ? "job-base" : `job-${runId}`, status: "pending", target_ref_id: "", error_code: null, result: {} } }
      : answers.firstRun
  })
  gateway.answer("GET", "/api/v1/jobs/job-base", () => ({
    status: 200,
    body: { job_id: "job-base", status: "succeeded", target_ref_id: "", error_code: null, result: { run_id: BASE_RUN_ID } },
  }))
  for (const runId of ["run-scene-2", "run-scene-3", "run-scene-4", "run-now"]) {
    gateway.answer("GET", `/api/v1/jobs/job-${runId}`, () => ({
      status: 200,
      body: { job_id: `job-${runId}`, status: "succeeded", target_ref_id: "", error_code: null, result: { run_id: runId } },
    }))
  }
  gateway.answer("POST", sessionRoute("estimate"), (request) => ({
    status: 200,
    body: {
      session_id: SESSION_ID,
      edit_seq: bodyOf(request)["edit_seq"],
      base_run_id: bodyOf(request)["base_run_id"],
      edit_time_s: bodyOf(request)["edit_time_s"],
      engine_backend: "python_ref",
      is_estimate: true,
      provenance: "estimate",
      estimate: estimateFixture(),
    },
  }))
  gateway.answer("POST", sessionRoute("recompute"), (request) => {
    const seq = Number(bodyOf(request)["edit_seq"])
    const refusal = answers.refused?.[seq]
    if (refusal !== undefined) {
      return { status: refusal.status, body: { error_code: refusal.code, message: "the gateway's own words", details: { reason: "live_site_changed" } } }
    }
    return {
      status: 202,
      body: {
        session_id: SESSION_ID,
        edit_seq: seq,
        job_id: `job-edit-${seq}`,
        superseded_job_ids: seq > 1 ? [`job-edit-${seq - 1}`] : [],
        resumed_from_s: null,
        estimate: estimateFixture(),
      },
    }
  })
  // The stand-in matches a route by its path alone, so every edit's status route is registered by its number.
  for (const seq of [1, 2, 3, 4, 5, 6]) {
    gateway.answer("GET", `${sessionRoute("recompute")}/${seq}`, (): { readonly status: number; readonly body: unknown } => {
      const custom = answers.recompute?.[seq]
      const runId = seq === 1 ? EDIT_RUN_ID : seq === 2 ? SECOND_RUN_ID : `run-edit-${seq}`
      if (custom !== undefined) {
        return { status: 200, body: custom }
      }
      if (answers.supersedeFirst && seq === 1) {
        // The gateway cancels the recomputation of an edit a later one supersedes, whatever it had reached.
        return sent(gateway, "POST", sessionRoute("recompute")).length < 2
          ? { status: 200, body: standOf(1, "pending", null) }
          : { status: 200, body: standOf(1, "cancelled", null) }
      }
      if (answers.hold?.() === false) {
        return { status: 200, body: standOf(seq, "pending", null) }
      }
      return { status: 200, body: standOf(seq, "succeeded", runId) }
    })
  }
  const runs: readonly string[] = [BASE_RUN_ID, EDIT_RUN_ID, SECOND_RUN_ID, "run-edit-3", "run-scene-2", "run-scene-3", "run-scene-4", "run-now"]
  for (const runId of runs) {
    const meta = metaOfRun(runId)
    gateway.answer("GET", `/api/v1/twin/runs/${runId}/playback/meta`, () => ({ status: 200, body: meta }))
    gateway.answer("GET", `/api/v1/twin/runs/${runId}/playback/frames`, (request) => {
      const url = new URL(request.path, "https://console.local")
      const fromIdx = Number(url.searchParams.get("from_idx"))
      const limit = Number(url.searchParams.get("limit"))
      const count = Math.max(0, Math.min(limit, meta.frame_count - fromIdx))
      return {
        status: 200,
        body: {
          run_id: runId,
          from_idx: fromIdx,
          limit,
          total_frames: meta.frame_count,
          frames: Array.from({ length: count }, (_, index) => workbenchFrame("", fromIdx + index)),
          next_from_idx: fromIdx + count < meta.frame_count ? fromIdx + count : null,
        },
      }
    })
    gateway.answer("GET", `/api/v1/twin/runs/${runId}/playback/detail`, () => ({ status: 200, body: { run_id: runId, window_idx: 0, node_id: "dog-01", prb_allocations: [], packets: [] } }))
  }
  gateway.answer("POST", "/api/v1/twin/coverage", (request) => {
    const body = bodyOf(request)
    const grid = body["grid"] as { method?: "builtin_ray_caster" | "sionna_rt" } | undefined
    const index = gateway.requests.filter((asked) => asked.method === "POST" && asked.path.startsWith("/api/v1/twin/coverage?")).length
    return { status: 200, body: coverageFieldFixture(`coverage-${index}`, 0, grid?.method ?? "builtin_ray_caster") }
  })
  gateway.answer("POST", "/api/v1/twin/coverage/delta", (request) => ({
    status: 200,
    body: {
      baseline_field_id: bodyOf(request)["baseline_field_id"],
      field_id: bodyOf(request)["current_field_id"],
      grid: { bounds_m: [0, 40, 0, 24], step_m: 1, height_m: 1.5, method: "builtin_ray_caster" },
      delta_db: Array.from({ length: 25 }, () => Array.from({ length: 41 }, () => 2.5)),
      mean_delta_db: 2.5,
      min_delta_db: 2.5,
      max_delta_db: 2.5,
      confidence_level: "model_assumption",
    },
  }))
  gateway.answer("POST", "/api/v1/twin/coverage/bias-regression", (request) => ({
    status: 200,
    body: biasFitFixture(String(bodyOf(request)["field_id"]), String(bodyOf(request)["asset_id"])),
  }))
  gateway.answer("POST", "/api/v1/twin/compare", (request) => ({ status: 200, body: comparisonFixture(bodyOf(request)["run_ids"] as string[]) }))
  gateway.answer("POST", "/api/v1/twin/recommend-stations", () => ({ status: 200, body: recommendationFixture() }))
  gateway.answer("GET", "/api/v1/runs", () => ({ status: 200, body: [runSummaryFixture(BASE_RUN_ID), runSummaryFixture(EDIT_RUN_ID)] }))
  gateway.answer("POST", "/api/v1/twin/scenes", (request) => ({
    status: 201,
    body: { bundle: bodyOf(request)["bundle"], sha256: "9".repeat(64), owner_user_id: "usr-researcher", created_at: "2026-12-25T09:00:00Z" },
  }))
  gateway.answer("POST", "/api/v1/twin/venues/lab-studio/gltf", () => ({
    status: 201,
    body: { uri: "objects/gltf/ab/hall", sha256: "a".repeat(64), size_bytes: 4 },
  }))
}

function standOf(seq: number, status: string, runId: string | null): TwinRecomputeResponseJson {
  return {
    session_id: SESSION_ID,
    edit_seq: seq,
    job_id: `job-edit-${seq}`,
    status: status as TwinRecomputeResponseJson["status"],
    run_id: runId,
    base_run_id: BASE_RUN_ID,
    resumed_from_s: null,
    error_code: null,
    error_message: "",
  }
}

async function openWorkbench(gateway: FakeGateway, path = "/twin/workbench"): Promise<void> {
  vi.stubGlobal("fetch", gateway.fetch)
  render(
    <MemoryRouter initialEntries={[path]}>
      <SessionProvider fetch={gateway.fetch}>
        <TwinWorkbenchPage />
      </SessionProvider>
    </MemoryRouter>,
  )
  // The scene is open once its first exact run is being read.
  await waitFor(() => expect(sent(gateway, "GET", `/api/v1/twin/runs/${BASE_RUN_ID}/playback/meta`)).toHaveLength(1), {
    timeout: 15000,
  })
}

const switches = (): HTMLUListElement => screen.getByRole("list", { name: "基站开关" }) as HTMLUListElement

const switchOf = (nodeId: string): HTMLElement => within(switches()).getByRole("checkbox", { name: `开关 ${nodeId}` })

afterEach(() => {
  vi.unstubAllGlobals()
})

describe("opening the workbench", () => {
  it("opens the first scene of the library in a session and computes it exactly", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    expect(screen.getByRole("heading", { level: 1, name: "孪生工作台" })).not.toBeNull()
    expect(within(screen.getByRole("combobox", { name: "场景" })).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "实验室：工作台",
    ])
    const [opened] = sent(gateway, "POST", SESSIONS)
    expect(bodyOf(opened)).toMatchObject({ engine_backend: "python_ref", window_ms: 100, bundle: { bundle_id: "lab-workbench" } })
    expect(sent(gateway, "POST", sessionRoute("run"))).toHaveLength(1)
    expect(sent(gateway, "GET", "/api/v1/jobs/job-base")).toHaveLength(1)
    // The plan draws the venue's bodies and the run's cast.
    const plan = screen.getByRole("application", { name: "场所平面图" })
    expect(plan.querySelector('[data-obstacle-id="partition"]')).not.toBeNull()
    expect(plan.querySelector('[data-node-id="rru-live-1"]')).not.toBeNull()
    expect(screen.queryByText(/估算中/)).toBeNull()
  })

  it("says so when the gateway has no scene to open, and offers to try again", async () => {
    const gateway = new FakeGateway()
    gateway.answer("GET", "/api/v1/twin/scenes", () => ({ status: 401, body: { error_code: "UNAUTHENTICATED", message: "nobody", details: {} } }))
    render(
      <MemoryRouter initialEntries={["/twin/workbench"]}>
        <SessionProvider fetch={gateway.fetch}>
          <TwinWorkbenchPage />
        </SessionProvider>
      </MemoryRouter>,
    )
    expect(await waitFor(() => screen.getByText(/重新登录/), { timeout: LOOKUP_MS })).not.toBeNull()
    expect(sent(gateway, "POST", SESSIONS)).toHaveLength(0)
  })
})

describe("opening the workbench", () => {
  it("says when the scene's venue is not there, and offers to try again", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway, { venueStatus: 404 })
    render(
      <MemoryRouter initialEntries={["/twin/workbench"]}>
        <SessionProvider fetch={gateway.fetch}>
          <TwinWorkbenchPage />
        </SessionProvider>
      </MemoryRouter>,
    )
    const notice = await waitFor(() => screen.getByRole("status"), { timeout: LOOKUP_MS })
    expect(textOf(notice)).toContain("无法打开这个场景")
    expect(textOf(notice)).toContain("没有这条记录")
    expect(isDisabled(screen.getByRole("button", { name: "重试" }))).toBe(false)
    expect(sent(gateway, "POST", SESSIONS)).toHaveLength(0)
  })

  it("says when the engine cannot compute the scene, and keeps the page whole", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway, { firstRun: { status: 503, body: { error_code: "ENGINE_UNAVAILABLE", message: "no engine", details: {} } } })
    vi.stubGlobal("fetch", gateway.fetch)
    render(
      <MemoryRouter initialEntries={["/twin/workbench"]}>
        <SessionProvider fetch={gateway.fetch}>
          <TwinWorkbenchPage />
        </SessionProvider>
      </MemoryRouter>,
    )
    expect(textOf(await waitFor(() => screen.getByRole("alert"), { timeout: LOOKUP_MS }))).toContain("引擎当前不可用")
    expect(screen.getByRole("heading", { level: 1, name: "孪生工作台" })).not.toBeNull()
    expect(isDisabled(switchOf("rru-5"))).toBe(true)
  })
})

describe("a change made to the scene", () => {
  it("switches a station at once: the estimate is shown while the engine recomputes, and is replaced by the exact run", async () => {
    const gateway = new FakeGateway()
    // The engine is held until the estimate has been read, so that the test does not race its exact result.
    let released = false
    serveWorkbench(gateway, { hold: () => released })
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(switchOf("rru-5"))

    // No confirmation stands between the change and the request.
    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("estimate"))).toHaveLength(1))
    const estimate = bodyOf(sent(gateway, "POST", sessionRoute("estimate"))[0])
    expect(estimate).toMatchObject({ session_id: SESSION_ID, edit_seq: 1, base_run_id: BASE_RUN_ID, engine_backend: "python_ref" })
    expect(estimate["delta_patch"]).toEqual([
      { target_kind: "node", target_id: "rru-5", field: "enabled", op: "set", value: false },
    ])
    const recomputes = sent(gateway, "POST", sessionRoute("recompute"))
    expect(recomputes).toHaveLength(1)
    expect(bodyOf(recomputes[0])).toMatchObject({ edit_seq: 1, edit_time_s: 0 })
    expect(checked(switchOf("rru-5"))).toBe(false)
    expect(screen.queryByRole("dialog")).toBeNull()

    // The estimate is on screen, and says of itself that it is one.
    await waitFor(() => expect(screen.getAllByText(/估算中/).length).toBeGreaterThan(0))
    expect(textOf(screen.getByRole("region", { name: "关键指标" }))).toContain("-70.0 dBm")

    released = true
    await waitFor(() => screen.getByText("精确结果已替换估算"), { timeout: LOOKUP_MS })
    expect(screen.queryByText(/估算中/)).toBeNull()
    expect(sent(gateway, "GET", `/api/v1/twin/runs/${EDIT_RUN_ID}/playback/meta`)).toHaveLength(1)
    expect(textOf(screen.getByRole("region", { name: "关键指标" }))).toContain("-82.0 dBm")
  })

  it("ignores what the gateway answers of an edit that a later one has superseded", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway, { supersedeFirst: true })
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(switchOf("rru-5"))
    await user.click(switchOf("rru-3"))

    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(2))
    const seqs = sent(gateway, "POST", sessionRoute("recompute")).map((request) => bodyOf(request)["edit_seq"])
    expect(seqs).toEqual([1, 2])
    await waitFor(() => expect(sent(gateway, "GET", `/api/v1/twin/runs/${SECOND_RUN_ID}/playback/meta`)).toHaveLength(1))
    // The first edit's run was superseded before it could be shown.
    expect(sent(gateway, "GET", `/api/v1/twin/runs/${EDIT_RUN_ID}/playback/meta`)).toHaveLength(0)
    expect(textOf(screen.getByRole("region", { name: "关键指标" }))).not.toMatch(/估算/)
  })

  it("refuses before any request the change of a station the Live Site owns", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    expect(checked(switchOf("rru-live-1"))).toBe(true)
    expect(isDisabled(switchOf("rru-live-1"))).toBe(true)
    expect(within(switches()).getByText("现场锁定 · 只读")).not.toBeNull()
    expect(sent(gateway, "POST", sessionRoute("estimate"))).toHaveLength(0)
  })

  it("takes an edit back when the gateway refuses it, and says why the Live Site is protected", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway, { refused: { 1: { status: 403, code: "SITE_BOUNDARY_LOCKED" } } })
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(switchOf("rru-5"))

    const refusal = await waitFor(() => screen.getByRole("alert"), { timeout: LOOKUP_MS })
    expect(textOf(refusal)).toContain("现场设备只读")
    // The scene is as it was: the station is still on and nothing is estimated.
    await waitFor(() => expect(checked(switchOf("rru-5"))).toBe(true))
    await waitFor(() => expect(screen.queryByText(/估算中/)).toBeNull())
    expect(isDisabled(screen.getByRole("button", { name: "撤销" }))).toBe(true)
  })
})

describe("the playhead and an edit", () => {
  const clockText = (): string => textOf(screen.getByRole("status", { name: "虚拟时钟" }))

  it("makes an edit where the playhead stands, and carries the playhead over to the exact run that replaces it", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    const user = userEvent.setup()

    fireEvent.change(screen.getByRole("slider", { name: "时间轴" }), { target: { value: "30" } })
    await waitFor(() => expect(clockText()).toContain("00:30.0"))

    await user.click(switchOf("rru-5"))

    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(1))
    expect(bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[0])).toMatchObject({ edit_time_s: 30 })
    await waitFor(() => screen.getByText("精确结果已替换估算"), { timeout: LOOKUP_MS })
    // The new run is taken up where the playhead was left, so that nothing jumps back to the start.
    await waitFor(() => expect(clockText()).toContain("00:30.0"))
    // The run before is read at the same window, and each card says how far it moved from it.
    expect((await screen.findAllByText(/较对照/)).length).toBeGreaterThan(0)
    expect(sent(gateway, "GET", "/api/v1/twin/runs/run-base/playback/frames?from_idx=300&limit=1").length).toBeGreaterThan(0)
  })
})

describe("undo, redo and the way back", () => {
  it("undoes a switch by asking the gateway for the opposite, and makes the edit again", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(switchOf("rru-5"))
    await waitFor(() => screen.getByText("精确结果已替换估算"), { timeout: LOOKUP_MS })

    await user.click(screen.getByRole("button", { name: "撤销" }))

    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(2))
    const undone = bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[1])
    expect(undone).toMatchObject({ edit_seq: 2, base_run_id: EDIT_RUN_ID })
    expect(undone["delta_patch"]).toEqual([{ target_kind: "node", target_id: "rru-5", field: "enabled", op: "set", value: true }])
    await waitFor(() => expect(checked(switchOf("rru-5"))).toBe(true))
    expect(isDisabled(screen.getByRole("button", { name: "撤销" }))).toBe(true)

    await user.click(screen.getByRole("button", { name: "重做" }))

    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(3))
    expect(bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[2])["delta_patch"]).toEqual([
      { target_kind: "node", target_id: "rru-5", field: "enabled", op: "set", value: false },
    ])
    await waitFor(() => expect(checked(switchOf("rru-5"))).toBe(false))
  })

  it("restores the defaults by taking every edit back in one edit", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(switchOf("rru-5"))
    await user.click(switchOf("rru-3"))
    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(2))

    await user.click(screen.getByRole("button", { name: "恢复默认" }))

    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(3))
    expect(bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[2])["delta_patch"]).toEqual([
      { target_kind: "node", target_id: "rru-3", field: "enabled", op: "set", value: true },
      { target_kind: "node", target_id: "rru-5", field: "enabled", op: "set", value: true },
    ])
    await waitFor(() => expect(checked(switchOf("rru-5"))).toBe(true))
    await waitFor(() => expect(checked(switchOf("rru-3"))).toBe(true))
    expect(isDisabled(screen.getByRole("button", { name: "撤销" }))).toBe(true)
  })

  it("puts the Live Site back through the gateway, and says what it found", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    gateway.answer("POST", sessionRoute("restore-site"), () => ({
      status: 200,
      body: {
        session_id: SESSION_ID,
        restored_node_ids: ["rru-live-1"],
        factory_default_snapshot_sha256: "f".repeat(64),
        live_site_snapshot_sha256: "f".repeat(64),
        at_factory_default: true,
        changed: false,
      },
    }))
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(screen.getByRole("button", { name: "恢复现场" }))

    expect(await waitFor(() => screen.getByText("现场与出厂状态一致"), { timeout: LOOKUP_MS })).not.toBeNull()
    expect(sent(gateway, "POST", sessionRoute("restore-site"))).toHaveLength(1)
  })

  it("computes the scene exactly from the beginning when asked", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(screen.getByRole("button", { name: "立即应用并重算" }))

    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("run"))).toHaveLength(2))
    await waitFor(() => expect(sent(gateway, "GET", "/api/v1/twin/runs/run-scene-2/playback/meta")).toHaveLength(1))
  })
})

describe("a station's parameters and an experiment's", () => {
  it("changes a station's transmitting power as the field is left, with no dialog to confirm", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    const user = userEvent.setup()

    expect(isDisabled(screen.getByRole("button", { name: "工参 rru-live-1" }))).toBe(true)
    await user.click(screen.getByRole("button", { name: "工参 rru-5" }))
    const drawer = screen.getByRole("dialog", { name: "基站工参 rru-5" })
    const power = within(drawer).getByRole("spinbutton", { name: "发射功率 (dBm)" }) as HTMLInputElement
    expect(power.value).toBe("10")
    await user.clear(power)
    await user.type(power, "18")
    await user.keyboard("{Enter}")

    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(1))
    expect(bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[0])["delta_patch"]).toEqual([
      { target_kind: "radio_interface", target_id: "rru-5/rf0", field: "tx_power_dbm", op: "set", value: 18 },
    ])
    expect(screen.queryByRole("alertdialog")).toBeNull()
  })

  it("raises a flow's rate and a body's attenuation from sliders as they are let go", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)

    const rate = screen.getByRole("slider", { name: "业务速率 (包/秒)" }) as HTMLInputElement
    fireEvent.change(rate, { target: { value: "40" } })
    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute")).length + sent(gateway, "POST", sessionRoute("estimate")).length).toBeGreaterThan(0))
    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(1))
    expect(bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[0])["delta_patch"]).toEqual([
      { target_kind: "traffic_flow", target_id: "dog-01-video", field: "rate_pps", op: "set", value: 40 },
    ])
  })
})

describe("the place itself: bodies, routes and terminals", () => {
  const plan = (): HTMLElement => screen.getByRole("application", { name: "场所平面图" })
  const bodies = (): HTMLElement => screen.getByRole("list", { name: "遮挡物" })
  const press = (element: Element, type: "pointerDown" | "pointerUp", x: number, y: number): void => {
    fireEvent[type](element, { pointerId: 7, clientX: x, clientY: y, button: 0, buttons: 1 })
  }

  it("adds a body where the plan is clicked, changes what it costs a wave, and takes it away", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(screen.getByRole("button", { name: "添加遮挡物" }))
    expect(screen.getByRole("button", { name: "添加遮挡物" }).getAttribute("aria-pressed")).toBe("true")
    const catcher = plan().querySelector(".workbench-catcher")
    expect(catcher).not.toBeNull()
    press(catcher as Element, "pointerDown", 160, 90)
    press(catcher as Element, "pointerUp", 160, 90)

    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(1))
    const added = bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[0])["delta_patch"] as Record<string, unknown>[]
    expect(added[0]).toMatchObject({ target_kind: "obstacle", op: "add" })
    const body = added[0]?.["value"] as Record<string, unknown>
    expect(body).toMatchObject({ shape: "box", site_locked: false, editable: true })
    const [x, y] = body["position_m"] as number[]
    expect(x).toBeGreaterThanOrEqual(0)
    expect(x).toBeLessThanOrEqual(40)
    expect(y).toBeGreaterThanOrEqual(0)
    expect(y).toBeLessThanOrEqual(24)
    // The tool gives itself up after one body is placed.
    expect(plan().querySelector(".workbench-catcher")).toBeNull()
    await waitFor(() => expect(within(bodies()).getByText(body["obstacle_id"] as string)).not.toBeNull(), { timeout: LOOKUP_MS })

    fireEvent.change(screen.getByRole("slider", { name: "遮挡损耗 (dB)" }), { target: { value: "30" } })
    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(2))
    expect(bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[1])["delta_patch"]).toEqual([
      { target_kind: "obstacle", target_id: body["obstacle_id"], field: "attenuation_db", op: "set", value: 30 },
    ])

    await user.click(screen.getByRole("button", { name: `删除遮挡物 ${String(body["obstacle_id"])}` }))
    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(3))
    expect(bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[2])["delta_patch"]).toEqual([
      { target_kind: "obstacle", target_id: body["obstacle_id"], field: "", op: "remove", value: null },
    ])
  })

  it("marks the partition the Live Site owns as read-only, with no way to change it", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    const row = within(bodies()).getByText("现场隔断").closest("li") as HTMLElement
    expect(within(row).getByText("现场锁定 · 只读")).not.toBeNull()
    expect(within(row).queryByRole("button", { name: /删除遮挡物/ })).toBeNull()
    expect(within(row).queryByRole("radio", { name: /选择遮挡物/ })).toBeNull()
  })

  it("appends a corner to a route where the plan is clicked, opens the loop and sets its speed", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(screen.getByRole("button", { name: "添加航点" }))
    press(plan().querySelector(".workbench-catcher") as Element, "pointerDown", 200, 120)
    press(plan().querySelector(".workbench-catcher") as Element, "pointerUp", 200, 120)

    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(1))
    const corners = bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[0])["delta_patch"] as { value: number[][] }[]
    expect(corners[0]).toMatchObject({ target_kind: "route", target_id: "dog-01-patrol", field: "waypoints_m", op: "set" })
    expect(corners[0]?.["value"]).toHaveLength(5)

    await user.click(screen.getByRole("checkbox", { name: "闭环路线" }))
    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(2))
    expect(bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[1])["delta_patch"]).toEqual([
      { target_kind: "route", target_id: "dog-01-patrol", field: "closed_loop", op: "set", value: false },
    ])

    fireEvent.change(screen.getByRole("slider", { name: "路线速度 (m/s)" }), { target: { value: "1.5" } })
    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(3))
    expect(bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[2])["delta_patch"]).toEqual([
      { target_kind: "route", target_id: "dog-01-patrol", field: "default_speed_mps", op: "set", value: 1.5 },
    ])
  })

  it("moves a terminal by dragging its mark on the plan, and leaves one of the Live Site where it is", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)

    const handle = plan().querySelector('[data-drag-node="dog-01"]')
    expect(handle).not.toBeNull()
    press(handle as Element, "pointerDown", 100, 100)
    fireEvent.pointerMove(window, { pointerId: 7, clientX: 112, clientY: 100, buttons: 1 })
    fireEvent.pointerUp(window, { pointerId: 7, clientX: 112, clientY: 100 })

    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(1))
    const moved = bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[0])["delta_patch"] as { target_id: string; value: number[] }[]
    expect(moved[0]?.["target_id"]).toBe(DOG)
    expect(moved[0]?.["value"][0]).toBeGreaterThan(3)
    expect(moved[0]?.["value"]).toHaveLength(3)
  })

  it("locks the target being watched and injects disturbances at the playhead", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(within(screen.getByRole("list", { name: "终端" })).getByRole("button", { name: `选择 ${DOG}` }))
    await user.click(screen.getByRole("checkbox", { name: "锁定监测对象" }))
    expect(screen.getByText("已锁定监测对象")).not.toBeNull()

    await user.click(screen.getByRole("button", { name: "突发业务" }))
    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(1))
    expect(bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[0])["delta_patch"]).toEqual([
      { target_kind: "traffic_flow", target_id: "dog-01-video", field: "rate_pps", op: "set", value: 40 },
    ])

    await user.click(screen.getByRole("button", { name: "注入遮挡" }))
    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(2))
    const block = bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[1])["delta_patch"] as Record<string, unknown>[]
    expect(block[0]).toMatchObject({ target_kind: "obstacle", op: "add" })

    await user.click(screen.getByRole("button", { name: "邻区干扰" }))
    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(3))
    expect(bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[2])["delta_patch"]).toEqual([
      { target_kind: "jammer", target_id: "jam-1", field: "enabled", op: "set", value: true },
    ])
  })
})

describe("the coverage of the place", () => {
  /** Every coverage field asked for: the route carries its query in the path, so the match is by the path alone. */
  const coverageAsks = (gateway: FakeGateway): FakeRequest[] =>
    gateway.requests.filter((request) => request.method === "POST" && request.path.split("?")[0] === "/api/v1/twin/coverage")
  const plan = (): HTMLElement => screen.getByRole("application", { name: "场所平面图" })

  it("draws the coverage field over the plan, with its legend and who traced it", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)

    await waitFor(() => expect(coverageAsks(gateway).length).toBeGreaterThan(0))
    expect(coverageAsks(gateway)[0]?.path).toBe("/api/v1/twin/coverage?session_id=sess-1")
    expect(bodyOf(coverageAsks(gateway)[0])).toMatchObject({
      venue_id: "lab-studio",
      grid: { bounds_m: [0, 40, 0, 24], height_m: 1.5, method: "builtin_ray_caster" },
    })
    expect(plan().querySelectorAll('[data-layer="coverage"] rect')).toHaveLength(41 * 25)
    expect(screen.getByRole("group", { name: "RSRP 色标（dBm）" })).not.toBeNull()
    // The source badge says which of the gateway's two ways traced the field (the method list names it too).
    expect(screen.getAllByText("内置射线追踪").length).toBeGreaterThan(1)
  })

  it("keeps a field as the baseline and draws how the next one differs from it", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    const user = userEvent.setup()
    await waitFor(() => expect(coverageAsks(gateway)).toHaveLength(1))

    // The field is on the page, with the word of who traced it, before it is kept as the one to compare with.
    await waitFor(() => expect(screen.getAllByText("内置射线追踪").length).toBeGreaterThan(0))
    await user.click(screen.getByRole("button", { name: "设为对照" }))
    expect(textOf(screen.getByRole("status", { name: "对照场" }))).toContain("coverage-1")

    await user.click(screen.getByRole("button", { name: "重算射线" }))

    await waitFor(() => expect(coverageAsks(gateway)).toHaveLength(2))
    await waitFor(() => expect(sent(gateway, "POST", "/api/v1/twin/coverage/delta")).toHaveLength(1))
    expect(bodyOf(sent(gateway, "POST", "/api/v1/twin/coverage/delta")[0])).toEqual({
      current_field_id: "coverage-2",
      baseline_field_id: "coverage-1",
    })
    await waitFor(() => expect(plan().querySelectorAll('[data-layer="coverage-delta"] rect')).toHaveLength(41 * 25))
    expect(plan().querySelector('[data-layer="coverage"]')).toBeNull()
    expect(screen.getByRole("group", { name: "覆盖差值色标（dB）" })).not.toBeNull()
    expect(textOf(screen.getByRole("status", { name: "差值读数" }))).toContain("+2.5")
  })

  it("retraces the rays through Sionna RT when asked, and says which of the two answered", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    await waitFor(() => expect(coverageAsks(gateway)).toHaveLength(1))

    fireEvent.change(screen.getByRole("combobox", { name: "射线追踪方法" }), { target: { value: "sionna_rt" } })

    await waitFor(() => expect(coverageAsks(gateway)).toHaveLength(2))
    expect((bodyOf(coverageAsks(gateway)[1])["grid"] as Record<string, unknown>)["method"]).toBe("sionna_rt")
    expect((await screen.findAllByText("Sionna RT")).length).toBeGreaterThan(1)
  })

  it("fits the field to the laboratory's three measured walks and shows how far it was off", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway, { labFields: true })
    await openWorkbench(gateway)
    const user = userEvent.setup()
    await waitFor(() => expect(coverageAsks(gateway)).toHaveLength(1))

    await user.click(screen.getByRole("checkbox", { name: "实测偏置回归" }))

    await waitFor(() => expect(sent(gateway, "POST", "/api/v1/twin/coverage/bias-regression")).toHaveLength(3))
    const fits = sent(gateway, "POST", "/api/v1/twin/coverage/bias-regression").map((request) => bodyOf(request))
    expect(fits.map((fit) => fit["asset_id"])).toEqual(["walk-test-1", "walk-test-2", "walk-test-3"])
    expect(fits[0]).toMatchObject({ venue_id: "lab-studio", field_id: "coverage-1", asset_version: "1.0.0" })
    const table = screen.getByRole("table", { name: "实测步行对照" })
    expect(within(table).getAllByRole("row")).toHaveLength(4)
    for (const word of ["1.02", "-3.2", "1.1", "1.6"]) {
      expect(textOf(table)).toContain(word)
    }
    expect(screen.getAllByText("混合校准（HYBRID_CALIBRATED）").length).toBeGreaterThan(0)
  })

  it("reads the walks against one of the laboratory's precomputed ray fields when one is chosen", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway, { labFields: true })
    await openWorkbench(gateway)
    await waitFor(() => expect(coverageAsks(gateway)).toHaveLength(1))

    const picker = screen.getByRole("combobox", { name: "预计算射线场" })
    expect(within(picker).getAllByRole("option").map((option) => option.getAttribute("value"))).toContain("rt-live-2g4")
    fireEvent.change(picker, { target: { value: "rt-live-2g4" } })
    fireEvent.click(screen.getByRole("checkbox", { name: "实测偏置回归" }))

    await waitFor(() => expect(sent(gateway, "POST", "/api/v1/twin/coverage/bias-regression")).toHaveLength(3))
    const fields = sent(gateway, "POST", "/api/v1/twin/coverage/bias-regression").map((request) => bodyOf(request)["field_id"])
    expect(fields).toEqual(["rt-live-2g4", "rt-live-2g4", "rt-live-2g4"])
  })

  it("draws each walk's route against the model field, and the line fitted to what was measured", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway, { labFields: true })
    await openWorkbench(gateway)
    const user = userEvent.setup()
    await waitFor(() => expect(coverageAsks(gateway)).toHaveLength(1))
    await user.click(screen.getByRole("checkbox", { name: "实测偏置回归" }))
    await waitFor(() => expect(sent(gateway, "POST", "/api/v1/twin/coverage/bias-regression")).toHaveLength(3))

    await user.click(screen.getByRole("button", { name: "实测步行对照 walk-test-2" }))

    const chart = screen.getByRole("img", { name: "步行曲线 walk-test-2" })
    expect(chart.querySelectorAll("polyline")).toHaveLength(2)
    expect(textOf(screen.getByRole("status", { name: "步行读数" }))).toContain("m")
  })
})

/** What the page hands the browser to save, and the way a test reads it back. */
function catchDownloads(): { readonly blobs: Blob[] } {
  const blobs: Blob[] = []
  Object.defineProperty(URL, "createObjectURL", {
    configurable: true,
    writable: true,
    value: (blob: Blob): string => {
      blobs.push(blob)
      return "blob:workbench-test"
    },
  })
  Object.defineProperty(URL, "revokeObjectURL", { configurable: true, writable: true, value: (): void => undefined })
  HTMLAnchorElement.prototype.click = function click(this: HTMLAnchorElement): void {
    void this
  }
  return { blobs }
}

const textOfBlob = (blob: Blob): Promise<string> =>
  new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(reader.error)
    reader.readAsText(blob)
  })

const choose = (element: HTMLElement, value: string): void => {
  fireEvent.change(element, { target: { value } })
}

describe("the experiment timeline and the action director", () => {
  it("lays the scene's timed actions on one track for each kind", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)

    const timeline = screen.getByRole("group", { name: "实验时间轴" })
    const switchesTrack = within(timeline).getByRole("list", { name: "轨道：基站开关" })
    expect(switchesTrack.querySelectorAll("li")).toHaveLength(2)
    expect(textOf(switchesTrack)).toContain("20.0 s")
    expect(within(timeline).getByRole("list", { name: "轨道：移动" }).querySelectorAll("li")).toHaveLength(0)
    expect(within(timeline).queryByText(/rru-live-1/)).toBeNull()
  })

  it("schedules a station switch at a later moment, which the gateway takes as an edit at that moment", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    const user = userEvent.setup()

    choose(screen.getByRole("combobox", { name: "动作类型" }), "station_switch")
    choose(screen.getByRole("combobox", { name: "目标" }), "rru-3")
    const moment = screen.getByRole("spinbutton", { name: "动作时刻 (s)" })
    await user.clear(moment)
    await user.type(moment, "25")
    await user.keyboard("{Enter}")
    await user.click(screen.getByRole("checkbox", { name: "开启" }))
    await user.click(screen.getByRole("button", { name: "加入时间轴" }))

    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(1))
    expect(bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[0])).toMatchObject({
      edit_time_s: 25,
      delta_patch: [{ target_kind: "node", target_id: "rru-3", field: "enabled", op: "set", value: false }],
    })
    await waitFor(() => expect(screen.getByRole("list", { name: "轨道：基站开关" }).querySelectorAll("li")).toHaveLength(3))
  })

  it("schedules a move and a reading: they are written into the scene's script, and a session is opened on that scene", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    const user = userEvent.setup()

    choose(screen.getByRole("combobox", { name: "动作类型" }), "move")
    choose(screen.getByRole("combobox", { name: "目标" }), "dog-02")
    const moment = screen.getByRole("spinbutton", { name: "动作时刻 (s)" })
    await user.type(moment, "12")
    await user.keyboard("{Enter}")
    await user.click(screen.getByRole("button", { name: "加入时间轴" }))

    await waitFor(() => expect(sent(gateway, "POST", SESSIONS)).toHaveLength(2))
    const opened = bodyOf(sent(gateway, "POST", SESSIONS)[1])["bundle"] as { timeline_actions: Record<string, unknown>[] }
    expect(opened.timeline_actions.at(-1)).toMatchObject({ kind: "move", at_s: 12, target_id: "dog-02" })
    await waitFor(() => expect(sent(gateway, "GET", "/api/v1/twin/runs/run-scene-2/playback/meta")).toHaveLength(1))

    choose(screen.getByRole("combobox", { name: "动作类型" }), "sample")
    choose(screen.getByRole("combobox", { name: "目标" }), "dog-01")
    const later = screen.getByRole("spinbutton", { name: "动作时刻 (s)" })
    await user.clear(later)
    await user.type(later, "5")
    await user.keyboard("{Enter}")
    await user.click(screen.getByRole("button", { name: "加入时间轴" }))

    await waitFor(() => expect(sent(gateway, "POST", SESSIONS)).toHaveLength(3))
    const script = (bodyOf(sent(gateway, "POST", SESSIONS)[2])["bundle"] as { timeline_actions: Record<string, unknown>[] }).timeline_actions
    expect(script.map((action) => action["kind"])).toEqual(["station_switch", "station_switch", "move", "sample"])
    await waitFor(() => expect(screen.getByRole("list", { name: "轨道：采样" }).querySelectorAll("li")).toHaveLength(1))
  })
})

describe("scheduling strategies and which stations to leave on", () => {
  it("enables PRB scheduling on the stations, switches the scheduler, compares the runs and adopts one", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    const user = userEvent.setup()

    // The scene's stations are not scheduled in resource blocks yet, so no scheduler can be chosen.
    expect(isDisabled(screen.getByRole("radio", { name: /比例公平 PF/ }))).toBe(true)
    await user.click(screen.getByRole("button", { name: "在基站上启用 PRB 调度" }))

    await waitFor(() => expect(sent(gateway, "POST", SESSIONS)).toHaveLength(2))
    const opened = bodyOf(sent(gateway, "POST", SESSIONS)[1])["bundle"] as {
      scenario: { node_profiles: Record<string, { interfaces: { protocol_stack: { type: string } }[] }> }
    }
    // The two stations a person may change are given the scheduler on profiles of their own; the site's keeps its stack.
    expect(opened.scenario.node_profiles["branch#rru-5"]?.interfaces[0]?.protocol_stack.type).toBe("mac.prb_ofdma.v1")
    expect(opened.scenario.node_profiles["branch#rru-3"]?.interfaces[0]?.protocol_stack.type).toBe("mac.prb_ofdma.v1")
    expect(opened.scenario.node_profiles["branch"]?.interfaces[0]?.protocol_stack.type).toBe("mac.tdma.v1")

    await waitFor(() => expect(isDisabled(screen.getByRole("radio", { name: /等权轮询 RR/ }))).toBe(false))
    await user.click(screen.getByRole("radio", { name: /等权轮询 RR/ }))

    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(1))
    const patches = bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[0])["delta_patch"] as Record<string, unknown>[]
    expect(patches).toHaveLength(2)
    for (const patch of patches) {
      expect(patch).toMatchObject({ target_kind: "radio_interface", field: "prb_scheduler", op: "set", value: "rr" })
      expect(String(patch["target_id"])).toMatch(/\/(rf0)$/)
    }
    // The exact run of the new strategy is compared with the one before it as soon as it is shown.
    await waitFor(() => expect(sent(gateway, "POST", "/api/v1/twin/compare").length).toBeGreaterThanOrEqual(2))
    const comparisons = sent(gateway, "POST", "/api/v1/twin/compare").map((request) => bodyOf(request)["run_ids"])
    expect(comparisons.at(-1)).toEqual([EDIT_RUN_ID, "run-scene-2"])
    // One row for each of the two runs compared, under the row of column names.
    const table = await waitFor(() => screen.getByRole("table", { name: "运行对比" }), { timeout: LOOKUP_MS })
    expect(within(table).getAllByRole("row")).toHaveLength(3)

    await user.click(within(table).getByRole("button", { name: "采纳为当前配置 run-scene-2" }))
    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(2))
    const adopted = bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[1])["delta_patch"] as Record<string, unknown>[]
    expect(adopted[0]).toMatchObject({ field: "prb_scheduler", value: "pf" })
  })

  it("recommends which stations to leave on without ever offering the site's own, and applies a combination", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(screen.getByRole("button", { name: "推荐基站组合" }))

    await waitFor(() => expect(sent(gateway, "POST", "/api/v1/twin/recommend-stations")).toHaveLength(1))
    expect(bodyOf(sent(gateway, "POST", "/api/v1/twin/recommend-stations")[0])).toMatchObject({
      session_id: SESSION_ID,
      candidate_station_ids: [OTHER_STATION, VIRTUAL_STATION],
    })
    const table = await waitFor(() => screen.getByRole("table", { name: "基站组合推荐" }), { timeout: LOOKUP_MS })
    expect(within(table).getAllByRole("row")).toHaveLength(4)
    expect(textOf(table)).toContain("估算")

    await user.click(within(table).getByRole("button", { name: "应用组合 1" }))

    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("recompute"))).toHaveLength(1))
    expect(bodyOf(sent(gateway, "POST", sessionRoute("recompute"))[0])["delta_patch"]).toEqual([
      { target_kind: "node", target_id: VIRTUAL_STATION, field: "enabled", op: "set", value: false },
    ])
  })
})

describe("the scene library, the files and the runs", () => {
  it("saves the scene as it stands to the library, under the fingerprint the gateway gives it", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    const user = userEvent.setup()
    await user.click(switchOf("rru-5"))
    await waitFor(() => screen.getByText("精确结果已替换估算"), { timeout: LOOKUP_MS })

    await user.type(screen.getByRole("textbox", { name: "场景名称" }), "巡检：关闭分支 5")
    await user.click(screen.getByRole("button", { name: "保存到场景库" }))

    await waitFor(() => expect(sent(gateway, "POST", "/api/v1/twin/scenes")).toHaveLength(1))
    const saved = bodyOf(sent(gateway, "POST", "/api/v1/twin/scenes")[0])["bundle"] as { name: string; timeline_actions: { action_id: string }[] }
    expect(saved.name).toBe("巡检：关闭分支 5")
    expect(saved.timeline_actions.map((action) => action.action_id).some((id) => /^edit-\d+-rru-5$/.test(id))).toBe(true)
    expect(await waitFor(() => screen.getByText("9".repeat(64)), { timeout: LOOKUP_MS })).not.toBeNull()
  })

  it("exports the scene and its venue as one file, and the script as CSV a spreadsheet cannot run", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    const downloads = catchDownloads()
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(screen.getByRole("button", { name: "导出场景 JSON" }))
    await user.click(screen.getByRole("button", { name: "导出时间轴 CSV" }))
    await waitFor(() => expect(downloads.blobs).toHaveLength(2))

    const scene = readScene(await textOfBlob(downloads.blobs[0] as Blob))
    expect(scene.ok).toBe(true)
    const csv = await textOfBlob(downloads.blobs[1] as Blob)
    expect(csv.split("\n")[0]).toBe("action_id,kind,at_s,target_id")
    expect(csv).toContain("off-1,station_switch,20,rru-5")
  })

  it("opens a scene brought in as a file, and refuses one that is not a scene document", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)

    const imported = workbenchBundleFixture({ bundle_id: "brought-in", name: "带来的一条路线" })
    // A file is handed to the chooser's input directly: a person can choose any file, whatever the chooser offers.
    fireEvent.change(screen.getByLabelText("导入场景文件"), { target: { files: [new File([JSON.stringify(exportDocument(null, imported))], "scene.json")] } })
    await waitFor(() => expect(sent(gateway, "POST", SESSIONS)).toHaveLength(2))
    expect(bodyOf(sent(gateway, "POST", SESSIONS)[1])["bundle"]).toMatchObject({ bundle_id: "brought-in" })

    fireEvent.change(screen.getByLabelText("导入场景文件"), { target: { files: [new File(["<script>alert(1)</script>"], "scene.json")] } })
    const refusal = await waitFor(() => screen.getByRole("alert"), { timeout: LOOKUP_MS })
    expect(textOf(refusal)).toContain("不是 JSON")
    expect(sent(gateway, "POST", SESSIONS)).toHaveLength(2)
  })

  it("uploads an appearance model as its bytes, and refuses another kind of file before any request leaves", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)

    fireEvent.change(screen.getByLabelText("上传外观模型"), { target: { files: [new File([new Uint8Array([103, 108, 84, 70])], "hall.obj")] } })
    expect(textOf(await waitFor(() => screen.getByRole("alert"), { timeout: LOOKUP_MS }))).toContain("glTF")
    expect(gateway.requests.filter((request) => request.path.includes("/gltf"))).toHaveLength(0)

    fireEvent.change(screen.getByLabelText("上传外观模型"), { target: { files: [new File([new Uint8Array([103, 108, 84, 70])], "hall.glb")] } })
    await waitFor(() => expect(gateway.requests.filter((request) => request.path.includes("/gltf"))).toHaveLength(1))
    const upload = gateway.requests.find((request) => request.path.includes("/gltf")) as FakeRequest
    expect(upload.path).toBe("/api/v1/twin/venues/lab-studio/gltf?filename=hall.glb")
    expect(upload.body).toBeInstanceOf(Uint8Array)
    expect(textOf(screen.getByRole("status", { name: "外观模型" }))).toContain("a".repeat(16))
  })

  it("lists the runs of the user, newest first, with the workbench's own marked", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)

    const table = await waitFor(() => screen.getByRole("table", { name: "运行记录" }), { timeout: LOOKUP_MS })
    const rows = within(table).getAllByRole("row")
    expect(rows).toHaveLength(3)
    expect(textOf(rows[1] as HTMLElement)).toContain(BASE_RUN_ID)
    expect(textOf(rows[1] as HTMLElement)).toContain("本次工作台")
  })
})

describe("words and refusals", () => {
  it("names each thing as the chosen vocabulary does, and never calls a terminal a user", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)

    choose(screen.getByRole("combobox", { name: "术语显示风格" }), "lab-workbench")
    await waitFor(() => expect(textOf(screen.getByRole("heading", { level: 2, name: "机器狗" }))).toBe("机器狗"))
    expect(screen.getByRole("heading", { level: 2, name: "发射分支开关" })).not.toBeNull()
    expect(document.body.textContent).not.toContain("用户")
    expect(document.body.textContent).not.toMatch(/\bUsers?\b/)
  })

  it("keeps the scene as it was when the engine cannot run, and says so", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway, { refused: { 1: { status: 503, code: "ENGINE_UNAVAILABLE" } } })
    await openWorkbench(gateway)

    fireEvent.click(switchOf("rru-5"))

    const notice = await waitFor(() => screen.getByRole("alert"), { timeout: LOOKUP_MS })
    expect(textOf(notice)).toContain("引擎当前不可用")
    await waitFor(() => expect(checked(switchOf("rru-5"))).toBe(true))
    expect(screen.queryByText(/估算中/)).toBeNull()
  })

  it("says when an exact recomputation ends without a run, and shows the engine's numbers until it is asked again", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway, { recompute: { 1: { status: "failed", run_id: null, error_message: "the engine stopped" } } })
    await openWorkbench(gateway)

    fireEvent.click(switchOf("rru-5"))

    await waitFor(() => expect(textOf(screen.getByRole("status", { name: "改动状态" }))).toContain("精确重算失败"))
    // Nothing of the failed edit is passed off as the engine's result, and nothing reads as a number that is not one.
    const cards = textOf(screen.getByRole("region", { name: "关键指标" }))
    expect(cards).not.toMatch(/NaN|Infinity/)
    expect(cards).toContain("-82.0 dBm")
    // The station is still switched in the scene the page holds: the gateway took the edit, and only its run failed.
    expect(checked(switchOf("rru-5"))).toBe(false)
    expect(isDisabled(screen.getByRole("button", { name: "立即应用并重算" }))).toBe(false)
  })

  it("writes no remark of its own on the page and loads nothing from another site", async () => {
    const gateway = new FakeGateway()
    serveWorkbench(gateway)
    await openWorkbench(gateway)
    expect(document.body.textContent).not.toContain("//")
    const addresses = Array.from(document.querySelectorAll("[src], [href]")).flatMap((element) => [
      element.getAttribute("src") ?? "",
      element.getAttribute("href") ?? "",
    ])
    expect(addresses.filter((address) => /^https?:\/\//.test(address))).toEqual([])
  })
})
