import { configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter } from "react-router-dom"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { SessionProvider } from "../../session/SessionContext"
import { FakeGateway } from "../../testing/fakeGateway"
import type { FakeRequest } from "../../testing/fakeGateway"
import { motionPreferred } from "../../twin/playback/playbackFixtures"
import { letRejectionsSurface, serveWorkbenchGateway, watchUnhandledRejections } from "../../twin/workbench/workbenchStandIn"
import type { StandInOptions, WorkbenchStandIn } from "../../twin/workbench/workbenchStandIn"
import {
  BASE_RUN_ID,
  DOG,
  EDIT_RUN_ID,
  JAMMER_ID,
  JAMMER_NODE,
  OTHER_STATION,
  SECOND_RUN_ID,
  SESSION_ID,
  VIRTUAL_STATION,
  brokenGlbFixture,
  minimalGlbFixture,
  withoutKeys,
  workbenchBundleFixture,
  workbenchVenueFixture,
} from "../../twin/workbench/workbenchFixtures"
import { labFieldRefsFixture, walkRoutesFixture } from "../../twin/workbench/workbenchFixtures"
import { readSceneBundleFile as readScene, sceneExportDocument as exportDocument } from "../../twin/workbench/workbenchApi"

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

/** Whether a box is ticked, a control is disabled, and what an element says: this console's tests use no matcher library. */
const checked = (element: HTMLElement): boolean => (element as HTMLInputElement).checked
const isDisabled = (element: HTMLElement): boolean => (element as HTMLButtonElement).disabled
const textOf = (element: HTMLElement): string => element.textContent ?? ""

const sent = (network: Network, method: string, path: string): FakeRequest[] =>
  requestsOf(network).filter((request) => request.method === method && request.path === path)

const bodyOf = (request: FakeRequest | undefined): Record<string, unknown> =>
  typeof request?.body === "object" && request.body !== null ? (request.body as Record<string, unknown>) : {}

/** Serves the workbench from a stand-in gateway that keeps the gateway's state and holds the page to its rules. */
function serveWorkbench(options: StandInOptions = {}): WorkbenchStandIn {
  return serveWorkbenchGateway(options)
}

/** Either network a test runs the page against. */
type Network = WorkbenchStandIn | FakeGateway

const requestsOf = (network: Network): FakeRequest[] => ("gateway" in network ? network.gateway : network).requests

/** A page of the panel docked at the right of the workspace. */
type Tab = "概览" | "基站" | "终端" | "实验" | "数据"

/** Opens a page of the dock; the pages are tabs, and what is not the page chosen is hidden. */
function openTab(tab: Tab): void {
  fireEvent.click(screen.getByRole("tab", { name: new RegExp(`^${tab}`) }))
}

/** Opens a drawer over the scene from the way to it the dock offers. */
function openDrawer(name: string): void {
  fireEvent.click(screen.getByRole("button", { name }))
}

async function openWorkbench(network: Network, path = "/twin/workbench", page: { readonly pollMs?: number; readonly tab?: Tab } = {}): Promise<void> {
  const fetchImpl = "gateway" in network ? network.fetch : network.fetch
  vi.stubGlobal("fetch", fetchImpl)
  render(
    <MemoryRouter initialEntries={[path]}>
      <SessionProvider fetch={fetchImpl}>
        <TwinWorkbenchPage pollMs={page.pollMs} />
      </SessionProvider>
    </MemoryRouter>,
  )
  // The scene is open once its first exact run is being read.
  await waitFor(() => expect(sent(network, "GET", `/api/v1/twin/runs/${BASE_RUN_ID}/playback/meta`)).toHaveLength(1), {
    timeout: 15000,
  })
  // The workbench is one screen: what its long page held is in the pages of the dock and in the
  // drawers over the scene. Most of what a change is made with is on the stations' page.
  openTab(page.tab ?? "基站")
}

const switches = (): HTMLUListElement => screen.getByRole("list", { name: "基站开关" }) as HTMLUListElement

const switchOf = (nodeId: string): HTMLElement => within(switches()).getByRole("checkbox", { name: `开关 ${nodeId}` })

beforeEach(() => {
  // A playback plays by itself once its run is there, unless the person asks the browser for
  // less motion. These cases are about what a person does with a playback standing still, and
  // play it by hand, so the simulated browser is told that the person asks for less motion.
  motionPreferred(true)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe("opening the workbench", () => {
  it("opens the first scene of the library in a session and computes it exactly", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "概览" })
    expect(screen.getByRole("heading", { level: 1, name: "数字孪生工作区" })).not.toBeNull()
    expect(within(screen.getByRole("combobox", { name: "场景" })).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "实验室：工作台",
    ])
    const [opened] = sent(gateway, "POST", SESSIONS)
    expect(bodyOf(opened)).toMatchObject({ engine_backend: "python_ref", window_ms: 100, bundle: { bundle_id: "lab-workbench" } })
    expect(sent(gateway, "POST", sessionRoute("run"))).toHaveLength(1)
    expect(sent(gateway, "GET", "/api/v1/jobs/job-sess-1-run")).toHaveLength(1)
    // The plan draws the venue's bodies and the run's cast.
    const plan = screen.getByRole("application", { name: "场所平面图" })
    expect(plan.querySelector('[data-obstacle-id="partition"]')).not.toBeNull()
    expect(plan.querySelector('[data-node-id="rru-live-1"]')).not.toBeNull()
    expect(screen.queryByText(/估算中/)).toBeNull()
  })

  it("opens the place with the scene that names its newest version, not the one a store seeded before kept under the earlier name", async () => {
    // A store seeded before the laboratory's walks were marked keeps the scene lab-studio-patrol,
    // which names version 1.0.0, beside the scene this build ships, which names 1.1.0; the gateway
    // lists them by id, the kept one first.
    const kept = workbenchBundleFixture({ bundle_id: "lab-studio-patrol", venue: { venue_id: "lab-studio", version: "1.0.0", sha256: "f".repeat(64) } })
    const newest = workbenchBundleFixture({ bundle_id: "lab-studio-patrol-marked-walks", venue: { venue_id: "lab-studio", version: "1.1.0", sha256: "f".repeat(64) } })
    const earlierVenue = workbenchVenueFixture({ version: "1.0.0", precomputed_fields: labFieldRefsFixture().map((field) => (field.kind === "measured_walk" ? { ...field, method: "" } : field)) })
    const newestVenue = workbenchVenueFixture({ version: "1.1.0", precomputed_fields: labFieldRefsFixture(), routes: [...workbenchVenueFixture().routes, ...walkRoutesFixture()] })
    const gateway = serveWorkbench({ bundle: kept, venue: earlierVenue, otherScenes: [newest], otherVenues: [newestVenue] })

    await openWorkbench(gateway, "/twin/workbench?venue=lab-studio", { tab: "概览" })

    // The session is opened on the scene that names the newest version, and the place is read at that version.
    expect(bodyOf(sent(gateway, "POST", SESSIONS)[0])).toMatchObject({ bundle: { bundle_id: "lab-studio-patrol-marked-walks", venue: { version: "1.1.0" } } })
    expect(sent(gateway, "GET", "/api/v1/twin/venues/lab-studio/versions/1.1.0").length).toBeGreaterThan(0)
    expect(sent(gateway, "GET", "/api/v1/twin/venues/lab-studio/versions/1.0.0")).toHaveLength(0)
    // The picker tells two scenes of one name apart by the version of the place each names.
    const options = within(screen.getByRole("combobox", { name: "场景" })).getAllByRole("option").map((option) => option.textContent)
    expect(options).toEqual(["实验室：工作台（场所版本 1.0.0）", "实验室：工作台（场所版本 1.1.0）"])

    // The Calibration of the field is asked of the newest version's walks, which are marked as made by a program.
    openTab("数据")
    await waitFor(() => expect(sent(gateway, "POST", "/api/v1/twin/coverage/calibration").length).toBeGreaterThan(0))
    expect(bodyOf(sent(gateway, "POST", "/api/v1/twin/coverage/calibration").at(-1))).toMatchObject({ venue_version: "1.1.0" })
    expect(textOf(await screen.findByRole("status", { name: "校准依据" }))).toContain("合成参考数据")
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
    const gateway = serveWorkbench({ venueStatus: 404 })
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
    const gateway = serveWorkbench({ firstRun: { status: 503, body: { error_code: "ENGINE_UNAVAILABLE", message: "no engine", details: {} } } })
    vi.stubGlobal("fetch", gateway.fetch)
    render(
      <MemoryRouter initialEntries={["/twin/workbench"]}>
        <SessionProvider fetch={gateway.fetch}>
          <TwinWorkbenchPage />
        </SessionProvider>
      </MemoryRouter>,
    )
    expect(textOf(await waitFor(() => screen.getByRole("alert"), { timeout: LOOKUP_MS }))).toContain("引擎当前不可用")
    expect(screen.getByRole("heading", { level: 1, name: "数字孪生工作区" })).not.toBeNull()
    openTab("基站")
    expect(isDisabled(switchOf("rru-5"))).toBe(true)
  })
})

describe("a change made to the scene", () => {
  it("switches a station at once: the estimate is shown while the engine recomputes, and is replaced by the exact run", async () => {
    // The engine is held until the estimate has been read, so that the test does not race its exact result.
    let released = false
    const gateway = serveWorkbench({ hold: () => released })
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
    // No confirmation stands between the change and the request: nothing is asked of the person.
    expect(screen.queryByRole("alertdialog")).toBeNull()

    // The estimate is on screen, and says of itself that it is one.
    await waitFor(() => expect(screen.getAllByText(/估算中/).length).toBeGreaterThan(0))
    // The estimate the cards hold is the first edit's own: the gateway answers it alike with the edit and to the estimate's request.
    expect(textOf(screen.getByRole("region", { name: "关键指标" }))).toContain("-61.0 dBm")

    released = true
    await waitFor(() => screen.getByText("精确结果已替换估算"), { timeout: LOOKUP_MS })
    expect(screen.queryByText(/估算中/)).toBeNull()
    expect(sent(gateway, "GET", `/api/v1/twin/runs/${EDIT_RUN_ID}/playback/meta`)).toHaveLength(1)
    expect(textOf(screen.getByRole("region", { name: "关键指标" }))).toContain("-82.0 dBm")
  })

  it("ignores what the gateway answers of an edit that a later one has superseded", async () => {
    const gateway = serveWorkbench({ supersedeFirst: true })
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
    const gateway = serveWorkbench()
    await openWorkbench(gateway)
    expect(checked(switchOf("rru-live-1"))).toBe(true)
    expect(isDisabled(switchOf("rru-live-1"))).toBe(true)
    expect(within(switches()).getByText("现场锁定 · 只读")).not.toBeNull()
    expect(sent(gateway, "POST", sessionRoute("estimate"))).toHaveLength(0)
  })

  it("takes an edit back when the gateway refuses it, and says why the Live Site is protected", async () => {
    const gateway = serveWorkbench({ refused: { 1: { status: 403, code: "SITE_BOUNDARY_LOCKED" } } })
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
    const gateway = serveWorkbench()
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
    const gateway = serveWorkbench()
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
    const gateway = serveWorkbench()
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
    const gateway = serveWorkbench()
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(screen.getByRole("button", { name: "恢复现场" }))

    expect(await waitFor(() => screen.getByText("现场与出厂状态一致"), { timeout: LOOKUP_MS })).not.toBeNull()
    expect(sent(gateway, "POST", sessionRoute("restore-site"))).toHaveLength(1)
  })

  it("computes the scene exactly from the beginning when asked", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(screen.getByRole("button", { name: "立即应用并重算" }))

    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("run"))).toHaveLength(2))
    await waitFor(() => expect(sent(gateway, "GET", "/api/v1/twin/runs/run-scene-2/playback/meta")).toHaveLength(1))
  })
})

describe("a station's parameters and an experiment's", () => {
  it("changes a station's transmitting power as the field is left, with no dialog to confirm", async () => {
    const gateway = serveWorkbench()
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
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "实验" })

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
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "实验" })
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
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "实验" })
    const row = within(bodies()).getByText("现场隔断").closest("li") as HTMLElement
    expect(within(row).getByText("现场锁定 · 只读")).not.toBeNull()
    expect(within(row).queryByRole("button", { name: /删除遮挡物/ })).toBeNull()
    expect(within(row).queryByRole("radio", { name: /选择遮挡物/ })).toBeNull()
  })

  it("appends a corner to a route where the plan is clicked, opens the loop and sets its speed", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "实验" })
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
    const gateway = serveWorkbench()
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
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "终端" })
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

    // The jammer emits only from 15 s, and the playhead stands at 0 s: the gateway refuses a live edit that switches it
    // outside its window, so the action is written into the scene's script and a session is opened on that scene.
    await user.click(screen.getByRole("button", { name: "邻区干扰" }))
    await waitFor(() => expect(sent(gateway, "POST", SESSIONS)).toHaveLength(2))
    const script = (bodyOf(sent(gateway, "POST", SESSIONS)[1])["bundle"] as { timeline_actions: Record<string, unknown>[] }).timeline_actions
    expect(script.at(-1)).toMatchObject({ kind: "interference", at_s: 0, target_id: JAMMER_NODE, params: { jammer_id: JAMMER_ID, on: true } })
    expect(sent(gateway, "POST", sessionRoute("recompute")).map((request) => request.status)).toEqual([202, 202])
    await waitFor(() => expect(screen.getByRole("list", { name: "轨道：干扰" }).querySelectorAll("li")).toHaveLength(1))
  })
})

describe("the coverage of the place", () => {
  /** Every coverage field asked for: the route carries its query in the path, so the match is by the path alone. */
  const coverageAsks = (gateway: Network): FakeRequest[] =>
    requestsOf(gateway).filter((request) => request.method === "POST" && request.path.split("?")[0] === "/api/v1/twin/coverage")
  const plan = (): HTMLElement => screen.getByRole("application", { name: "场所平面图" })

  it("draws the coverage field over the plan, with its legend and who traced it", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "数据" })

    await waitFor(() => expect(coverageAsks(gateway).length).toBeGreaterThan(0))
    expect(coverageAsks(gateway)[0]?.path).toBe("/api/v1/twin/coverage?session_id=sess-1")
    expect(bodyOf(coverageAsks(gateway)[0])).toMatchObject({
      venue_id: "lab-studio",
      grid: { bounds_m: [0, 40, 0, 24], height_m: 1.5 },
    })
    expect(plan().querySelectorAll('[data-layer="coverage"] rect')).toHaveLength(41 * 25)
    expect(screen.getByRole("group", { name: "RSRP 色标（dBm）" })).not.toBeNull()
    // The source badge says who computed the field, in the words of the gateway's answer (the method list names it too).
    expect(screen.getAllByText("内置射线投射器").length).toBeGreaterThan(1)
  })

  it("asks for a field without naming a tracer until a person chooses one, so that the host's own default applies", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "数据" })
    await waitFor(() => expect(coverageAsks(gateway).length).toBeGreaterThan(0))

    // The gateway traces a grid that names no tracer with the best one the host has; the console
    // names none until a person chooses, so Sionna RT is used wherever it is installed.
    const first = bodyOf(coverageAsks(gateway)[0])
    expect(first["grid"]).not.toHaveProperty("method")
    const picker = screen.getByRole("combobox", { name: "射线追踪方法" })
    expect((picker as HTMLSelectElement).value).toBe("")

    // A field asked of Sionna RT on a host without it is answered by the built-in caster; the
    // field itself says which of the two made it, and the console says both.
    fireEvent.change(picker, { target: { value: "sionna_rt" } })
    await waitFor(() => expect(coverageAsks(gateway).length).toBeGreaterThan(1))
    expect((bodyOf(coverageAsks(gateway).at(-1))["grid"] as Record<string, unknown>)["method"]).toBe("sionna_rt")

    fireEvent.change(picker, { target: { value: "" } })
    await waitFor(() => expect(coverageAsks(gateway).length).toBeGreaterThan(2))
    expect(bodyOf(coverageAsks(gateway).at(-1))["grid"]).not.toHaveProperty("method")
  })

  it("lays the coverage field over the scene as well, with its legend and who traced it, and lets its layer be hidden there", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "数据" })
    await waitFor(() => expect(plan().querySelectorAll('[data-layer="coverage"] rect')).toHaveLength(41 * 25))

    // Where a browser cannot draw the scene, the viewport lays the plan in its place with the field
    // over it: what the scene would lay over its ground, in the colours the plan gives each point.
    fireEvent.click(screen.getByRole("button", { name: "三维场景" }))
    const view = screen.getByRole("region", { name: "三维场景视图" })
    await waitFor(() => expect(view.querySelectorAll("[data-coverage-cell]")).toHaveLength(41 * 25))
    // The legend stands with the numbers in the dock, where it covers nothing of the scene.
    const legend = within(screen.getByRole("complementary", { name: /面板$/ })).getByLabelText("覆盖场图例")
    expect(within(legend).getByRole("group", { name: "RSRP 色标（dBm）" })).toBeDefined()
    // It names who computed the field in the same words as the plan's panels.
    expect(textOf(legend)).toContain("来源：内置射线投射器 · 估算")

    // The layer is offered in the scene as on the plan, and hiding it takes the field from the scene.
    const layers = screen.getByRole("group", { name: "图层" })
    expect(checked(within(layers).getByRole("checkbox", { name: "覆盖场" }))).toBe(true)
    fireEvent.click(within(layers).getByRole("checkbox", { name: "覆盖场" }))
    await waitFor(() => expect(view.querySelectorAll("[data-coverage-cell]")).toHaveLength(0))
    expect(screen.queryByLabelText("覆盖场图例")).toBeNull()
  })

  it("stills the dots on the access lines while the playback is paused, and runs them once it plays", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway)
    const dots = (): number => plan().querySelectorAll("[data-traffic-dot]").length
    await waitFor(() => expect(plan().querySelectorAll("[data-access-line]").length).toBeGreaterThan(0))
    // The run is opened paused at its first window, which says the terminals carried traffic.
    expect(screen.getByRole("button", { name: "播放" })).toBeDefined()
    await waitFor(() => expect(plan().querySelector('[data-access-line][stroke-opacity="0.55"]')).not.toBeNull())
    expect(dots()).toBe(0)

    fireEvent.click(screen.getByRole("button", { name: "播放" }))
    expect(screen.getByRole("button", { name: "暂停" })).toBeDefined()
    await waitFor(() => expect(dots()).toBeGreaterThan(0))

    fireEvent.click(screen.getByRole("button", { name: "暂停" }))
    await waitFor(() => expect(dots()).toBe(0))
  })

  it("keeps a field as the baseline and draws how the next one differs from it", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "数据" })
    const user = userEvent.setup()
    await waitFor(() => expect(coverageAsks(gateway)).toHaveLength(1))

    // The field is on the page, with the word of who computed it, before it is kept as the one to compare with.
    await waitFor(() => expect(screen.getAllByText("内置射线投射器").length).toBeGreaterThan(0))
    await user.click(screen.getByRole("button", { name: "设为对照" }))
    expect(textOf(screen.getByRole("status", { name: "对照场" }))).toContain("coverage-1")

    // Computed again as the scene stands, the gateway answers the same field — it keeps one id for one
    // field — and a field is not compared with itself: no difference is asked of the gateway.
    await user.click(screen.getByRole("button", { name: "重算射线" }))
    await waitFor(() => expect(coverageAsks(gateway)).toHaveLength(2))
    await waitFor(() => expect(isDisabled(screen.getByRole("button", { name: "重算射线" }))).toBe(false))
    expect(sent(gateway, "POST", "/api/v1/twin/coverage/delta")).toHaveLength(0)
    expect(textOf(screen.getByRole("status", { name: "对照场" }))).toContain("等待下一个覆盖场以比较")

    // A field computed at another height is another field, and its difference from the baseline is asked.
    fireEvent.change(screen.getByRole("combobox", { name: "测量高度" }), { target: { value: "0.5" } })
    await waitFor(() => expect(coverageAsks(gateway)).toHaveLength(3))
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

  it("says who computed the field as the gateway's answer says it: Sionna RT where it traced it", async () => {
    const gateway = serveWorkbench({ sionnaInstalled: true })
    await openWorkbench(gateway, "/twin/workbench", { tab: "数据" })
    await waitFor(() => expect(coverageAsks(gateway)).toHaveLength(1))

    fireEvent.change(screen.getByRole("combobox", { name: "射线追踪方法" }), { target: { value: "sionna_rt" } })

    await waitFor(() => expect(coverageAsks(gateway)).toHaveLength(2))
    expect((bodyOf(coverageAsks(gateway)[1])["grid"] as Record<string, unknown>)["method"]).toBe("sionna_rt")
    // The answer says Sionna RT traced it, and the panel and the legend say the same.
    const legend = within(screen.getByRole("complementary", { name: /面板$/ })).getByText("来源：Sionna RT · 估算", { exact: false })
    expect(legend).toBeDefined()
    expect(screen.queryByRole("status", { name: "覆盖场的计算者" })).toBeNull()
  })

  it("says when the host fell back: a field asked of Sionna RT where it is not installed is said to be the built-in caster's", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "数据" })
    await waitFor(() => expect(coverageAsks(gateway)).toHaveLength(1))

    fireEvent.change(screen.getByRole("combobox", { name: "射线追踪方法" }), { target: { value: "sionna_rt" } })

    // The gateway's answer names the caster as `source` and Sionna RT as the grid's method: the
    // console reads both and says that the one was asked and the other traced.
    await waitFor(() => expect(screen.getByRole("status", { name: "覆盖场的计算者" })).toBeDefined())
    expect(textOf(screen.getByRole("status", { name: "覆盖场的计算者" }))).toBe("请求由 Sionna RT 计算，这台主机上没有它，由内置射线投射器计算。")
    expect(
      within(screen.getByRole("complementary", { name: /面板$/ })).getByText("来源：内置射线投射器 · 估算 · 请求由 Sionna RT 计算，这台主机上没有它，由内置射线投射器计算。", {
        exact: false,
      }),
    ).toBeDefined()
  })

  /** The way to the Calibration in the dock's page of the data. */
  const CALIBRATION = "/api/v1/twin/coverage/calibration"
  const CALIBRATION_SWITCH = "校准：按场所随附的步行校准覆盖场"
  const calibrations = (gateway: Network): FakeRequest[] => sent(gateway, "POST", CALIBRATION)
  const calibratedAsks = (gateway: Network): FakeRequest[] => coverageAsks(gateway).filter((request) => request.path.includes("calibrated=true"))
  /** The Calibration's errors are on show: its Hold-out Error beside the error before the calibration. */
  const calibrationErrorsAreShown = (): void => {
    const errors = screen.getByLabelText("校准误差")
    expect(textOf(errors)).toContain("留出误差")
    expect(textOf(errors)).toContain("平均绝对 3.4 dB")
    expect(textOf(errors)).toContain("校准前的误差")
    expect(textOf(errors)).toContain("平均绝对 7.8 dB")
  }

  it("reads the Calibration of the field from the gateway, and shows its error on the held-out readings beside the error before the calibration", async () => {
    const gateway = serveWorkbench({ labFields: true })
    await openWorkbench(gateway, "/twin/workbench", { tab: "数据" })

    // The Calibration is of the field as computed, against every walk the venue ships, and is asked of the gateway once the field is in.
    await waitFor(() => expect(calibrations(gateway)).toHaveLength(1))
    expect(bodyOf(calibrations(gateway)[0])).toEqual({ venue_id: "lab-studio", venue_version: "1.0.0", field_id: "coverage-1" })
    const errors = await screen.findByLabelText("校准误差")
    expect(textOf(errors)).toContain("留出误差")
    expect(textOf(errors)).toContain("平均绝对 3.4 dB")
    expect(textOf(errors)).toContain("36 个读数")
    expect(textOf(errors)).toContain("留出最后一次步行")
    // The error before any calibration stands beside it, on the same held-out readings.
    expect(textOf(errors)).toContain("校准前的误差")
    expect(textOf(errors)).toContain("平均绝对 7.8 dB")
    // The laboratory's walks were made by a program: the answer says so, and so does the page.
    const basis = screen.getByRole("status", { name: "校准依据" })
    expect(textOf(basis)).toContain("合成参考数据（未接入实测）")
    expect(textOf(basis)).toContain("3 次步行")
  })

  it("turns the calibration on and off: the field is then asked for calibrated, and the legend says the field is the calibrated one", async () => {
    const gateway = serveWorkbench({ labFields: true })
    await openWorkbench(gateway, "/twin/workbench", { tab: "数据" })
    const user = userEvent.setup()
    await waitFor(() => expect(calibrations(gateway)).toHaveLength(1))
    await waitFor(() => expect(screen.getAllByText("内置射线投射器").length).toBeGreaterThan(0))

    // The drawer of the data origin says of the field shown how far it may be trusted: of the field
    // as computed, that the model's numbers were not calibrated against any measurement.
    openDrawer("数据来源")
    const fieldOrigin = (): string => textOf(screen.getByRole("region", { name: "覆盖场的来源" }))
    expect(fieldOrigin()).toContain("未经实测校准")

    // The switch reaches the request: the same field is asked for with its Calibration applied.
    await user.click(screen.getByRole("checkbox", { name: CALIBRATION_SWITCH }))
    await waitFor(() => expect(calibratedAsks(gateway).length).toBeGreaterThan(0))
    expect(calibratedAsks(gateway).at(-1)?.path).toBe("/api/v1/twin/coverage?session_id=sess-1&calibrated=true")
    expect(bodyOf(calibratedAsks(gateway).at(-1))).toMatchObject({ venue_id: "lab-studio", grid: { bounds_m: [0, 40, 0, 24], height_m: 1.5 } })
    const origin = within(screen.getByRole("complementary", { name: /面板$/ })).getByText("来源：校准场 · 估算 · 由内置射线投射器计算，按场所随附的步行校准。", {
      exact: false,
    })
    expect(textOf(origin)).toContain("内置射线投射器")
    expect(screen.getAllByText("混合校准（HYBRID_CALIBRATED）").length).toBeGreaterThan(0)
    // The field shown is now the calibrated one, and the drawer says so of it: it no longer calls it
    // uncalibrated, and — the laboratory's walks being synthetic reference data — it does not call
    // it calibrated against a measurement either, but names what the Calibration was made against.
    await waitFor(() => expect(fieldOrigin()).toContain("校准场"))
    expect(fieldOrigin()).not.toContain("未经实测校准")
    expect(fieldOrigin()).not.toContain("已用实测数据校准")
    expect(fieldOrigin()).toContain("合成参考数据（未接入实测）")

    // Switched off, the field is asked for as computed again, and the legend names the tracer.
    await user.click(screen.getByRole("checkbox", { name: CALIBRATION_SWITCH }))
    await waitFor(() => expect(coverageAsks(gateway).at(-1)?.path ?? "").not.toContain("calibrated"))
    await waitFor(() => expect(within(screen.getByRole("complementary", { name: /面板$/ })).getByText("来源：内置射线投射器 · 估算", { exact: false })).toBeDefined())
    // And the drawer's sentence is the uncalibrated field's again.
    await waitFor(() => expect(fieldOrigin()).toContain("未经实测校准"))
  })

  it("says of a field calibrated against recorded walks that a measurement calibrated it", async () => {
    // The walks the Calibration was fitted on were recorded by a campaign: a walk's `method` is empty, and the answer says its readings are recorded.
    const gateway = serveWorkbench({ labFields: true, recordedWalks: true })
    await openWorkbench(gateway, "/twin/workbench", { tab: "数据" })
    const user = userEvent.setup()
    await waitFor(() => expect(calibrations(gateway)).toHaveLength(1))

    openDrawer("数据来源")
    await user.click(screen.getByRole("checkbox", { name: CALIBRATION_SWITCH }))
    const fieldOrigin = (): string => textOf(screen.getByRole("region", { name: "覆盖场的来源" }))
    await waitFor(() => expect(fieldOrigin()).toContain("实测步行"))
    expect(fieldOrigin()).toContain("模型已用实测数据校准")
    expect(fieldOrigin()).not.toContain("未经实测校准")
    expect(fieldOrigin()).not.toContain("合成参考数据")
  })

  it("keeps the Calibration of a field the gateway answers again: after a retrace and after each turn of the switch, its Hold-out Error stays on show and the switch stays enabled", async () => {
    const gateway = serveWorkbench({ labFields: true })
    await openWorkbench(gateway, "/twin/workbench", { tab: "数据" })
    const user = userEvent.setup()
    const switchControl = (): HTMLElement => screen.getByRole("checkbox", { name: CALIBRATION_SWITCH })
    await waitFor(() => expect(calibrations(gateway)).toHaveLength(1))
    calibrationErrorsAreShown()

    // The gateway keeps one id for one field: computed again as the scene stands, the field is the
    // same field, and the Calibration read of it is still the Calibration of the field shown.
    await user.click(screen.getByRole("button", { name: "重算射线" }))
    await waitFor(() => expect(coverageAsks(gateway).length).toBeGreaterThan(1))
    await waitFor(() => expect(isDisabled(screen.getByRole("button", { name: "重算射线" }))).toBe(false))
    calibrationErrorsAreShown()
    expect(isDisabled(switchControl())).toBe(false)
    expect(calibrations(gateway)).toHaveLength(1)

    // On: the field is asked for calibrated, and the Calibration of the field as computed stays.
    await user.click(switchControl())
    await waitFor(() => expect(calibratedAsks(gateway).length).toBeGreaterThan(0))
    await waitFor(() => expect(checked(switchControl())).toBe(true))
    calibrationErrorsAreShown()
    expect(isDisabled(switchControl())).toBe(false)

    // Off: the field is asked for as computed again, and the switch can be turned again.
    await user.click(switchControl())
    await waitFor(() => expect(coverageAsks(gateway).at(-1)?.path ?? "").not.toContain("calibrated"))
    await waitFor(() => expect(checked(switchControl())).toBe(false))
    calibrationErrorsAreShown()
    expect(isDisabled(switchControl())).toBe(false)

    // And on once more, since nothing of the Calibration was lost on the way.
    await user.click(switchControl())
    await waitFor(() => expect(checked(switchControl())).toBe(true))
    await waitFor(() => expect(calibratedAsks(gateway).length).toBeGreaterThan(1))
    calibrationErrorsAreShown()
  })

  it("reads the Calibration again when the gateway refused it, as the field is computed again", async () => {
    const gateway = serveWorkbench({ labFields: true })
    await openWorkbench(gateway, "/twin/workbench", { tab: "数据" })
    gateway.refuse({ method: "POST", path: CALIBRATION }, { status: 503, code: "SERVICE_UNAVAILABLE" })
    const user = userEvent.setup()

    // The first reading is refused, and the page says so; no Calibration is held of the field.
    await waitFor(() => expect(textOf(screen.getByRole("region", { name: "校准" }))).toContain("稍后"))
    expect(calibrations(gateway)).toHaveLength(1)

    // Computed again as the scene stands, the field is the same field; a Calibration of it that was
    // not read is read now, and the gateway's refusal is said again.
    await user.click(screen.getByRole("button", { name: "重算射线" }))
    await waitFor(() => expect(calibrations(gateway)).toHaveLength(2))
    await waitFor(() => expect(isDisabled(screen.getByRole("button", { name: "重算射线" }))).toBe(false))
    expect(textOf(screen.getByRole("region", { name: "校准" }))).toContain("稍后")
    expect(screen.queryByLabelText("校准误差")).toBeNull()
    expect(isDisabled(screen.getByRole("checkbox", { name: CALIBRATION_SWITCH }))).toBe(true)

    // Forgiven, the next retrace reads it, and the Hold-out Error is on show.
    gateway.forgive()
    await user.click(screen.getByRole("button", { name: "重算射线" }))
    await waitFor(() => expect(calibrations(gateway)).toHaveLength(3))
    calibrationErrorsAreShown()
    expect(isDisabled(screen.getByRole("checkbox", { name: CALIBRATION_SWITCH }))).toBe(false)
  })

  it("says a place with no measurement is not calibrated, and offers no calibration to switch on", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "数据" })

    const word = await screen.findByRole("status", { name: "校准" })
    expect(textOf(word)).toBe("未校准：这个场所没有实测数据。")
    expect(isDisabled(screen.getByRole("checkbox", { name: CALIBRATION_SWITCH }))).toBe(true)
    expect(calibrations(gateway)).toHaveLength(1)
  })

  it("fits each of the laboratory's three walks when the calibration is switched on, and shows each fit's hold-out error beside the error before it", async () => {
    const gateway = serveWorkbench({ labFields: true })
    await openWorkbench(gateway, "/twin/workbench", { tab: "数据" })
    const user = userEvent.setup()
    await waitFor(() => expect(calibrations(gateway)).toHaveLength(1))

    await user.click(screen.getByRole("checkbox", { name: CALIBRATION_SWITCH }))

    await waitFor(() => expect(sent(gateway, "POST", "/api/v1/twin/coverage/bias-regression")).toHaveLength(3))
    const fits = sent(gateway, "POST", "/api/v1/twin/coverage/bias-regression").map((request) => bodyOf(request))
    expect(fits.map((fit) => fit["asset_id"])).toEqual(["walk-test-1", "walk-test-2", "walk-test-3"])
    expect(fits[0]).toMatchObject({ venue_id: "lab-studio", field_id: "coverage-1", asset_version: "1.0.0" })
    const table = screen.getByRole("table", { name: "步行对照" })
    expect(within(table).getAllByRole("row")).toHaveLength(4)
    // Each walk's Hold-out Error stands beside the error before any calibration.
    await waitFor(() => {
      for (const word of ["1.02", "-3.2", "1.1", "1.6", "3.4", "7.8"]) {
        expect(textOf(table)).toContain(word)
      }
    })
    // A walk made by a program is marked so, wherever it is named.
    expect(within(table).getAllByText("合成参考数据")).toHaveLength(3)
    expect(screen.getAllByText("合成参考数据（未接入实测）").length).toBeGreaterThan(0)
  })

  it("reads the walks against one of the laboratory's precomputed ray fields when one is chosen", async () => {
    const gateway = serveWorkbench({ labFields: true })
    await openWorkbench(gateway, "/twin/workbench", { tab: "数据" })
    await waitFor(() => expect(coverageAsks(gateway)).toHaveLength(1))

    const picker = screen.getByRole("combobox", { name: "预计算射线场" })
    expect(within(picker).getAllByRole("option").map((option) => option.getAttribute("value"))).toContain("rt-live-2g4")
    fireEvent.change(picker, { target: { value: "rt-live-2g4" } })
    fireEvent.click(screen.getByRole("checkbox", { name: CALIBRATION_SWITCH }))

    await waitFor(() => expect(sent(gateway, "POST", "/api/v1/twin/coverage/bias-regression")).toHaveLength(3))
    const fields = sent(gateway, "POST", "/api/v1/twin/coverage/bias-regression").map((request) => bodyOf(request)["field_id"])
    expect(fields).toEqual(["rt-live-2g4", "rt-live-2g4", "rt-live-2g4"])
  })

  it("draws each walk's route against the model field, and the line fitted to what was measured", async () => {
    const gateway = serveWorkbench({ labFields: true })
    await openWorkbench(gateway, "/twin/workbench", { tab: "数据" })
    const user = userEvent.setup()
    await waitFor(() => expect(coverageAsks(gateway)).toHaveLength(1))
    await user.click(screen.getByRole("checkbox", { name: CALIBRATION_SWITCH }))
    await waitFor(() => expect(sent(gateway, "POST", "/api/v1/twin/coverage/bias-regression")).toHaveLength(3))

    await user.click(screen.getByRole("button", { name: "步行对照 walk-test-2" }))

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
    const gateway = serveWorkbench()
    await openWorkbench(gateway)

    const timeline = screen.getByRole("group", { name: "实验时间轴" })
    const switchesTrack = within(timeline).getByRole("list", { name: "轨道：基站开关" })
    expect(switchesTrack.querySelectorAll("li")).toHaveLength(2)
    expect(textOf(switchesTrack)).toContain("20.0 s")
    expect(within(timeline).getByRole("list", { name: "轨道：移动" }).querySelectorAll("li")).toHaveLength(0)
    expect(within(timeline).queryByText(/rru-live-1/)).toBeNull()
  })

  it("schedules a station switch at a later moment, which the gateway takes as an edit at that moment", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "实验" })
    openDrawer("动作导演")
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
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "实验" })
    openDrawer("动作导演")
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
    const gateway = serveWorkbench()
    await openWorkbench(gateway)
    openDrawer("调度策略与运行对比")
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

    // The rebuilt scene was opened in a session of its own: the edit goes to that session, numbered from one there.
    await waitFor(() => expect(recomputeAsks(gateway).map((request) => request.path)).toEqual([`${SESSIONS}/sess-2/recompute`]))
    const patches = bodyOf(recomputeAsks(gateway)[0])["delta_patch"] as Record<string, unknown>[]
    expect(patches).toHaveLength(2)
    for (const patch of patches) {
      expect(patch).toMatchObject({ target_kind: "radio_interface", field: "prb_scheduler", op: "set", value: "rr" })
      expect(String(patch["target_id"])).toMatch(/\/(rf0)$/)
    }
    // The exact run of the new strategy is compared with the one before it as soon as it is shown.
    await waitFor(() => expect(sent(gateway, "POST", "/api/v1/twin/compare").length).toBeGreaterThanOrEqual(2))
    const comparisons = sent(gateway, "POST", "/api/v1/twin/compare").map((request) => bodyOf(request)["run_ids"])
    expect(comparisons.at(-1)).toEqual(["run-sess-2-edit-1", "run-scene-2"])
    // One row for each of the two runs compared, under the row of column names.
    const table = await waitFor(() => screen.getByRole("table", { name: "运行对比" }), { timeout: LOOKUP_MS })
    expect(within(table).getAllByRole("row")).toHaveLength(3)

    await user.click(within(table).getByRole("button", { name: "采纳为当前配置 run-scene-2" }))
    await waitFor(() => expect(recomputeAsks(gateway)).toHaveLength(2))
    expect(bodyOf(recomputeAsks(gateway)[1])["edit_seq"]).toBe(2)
    const adopted = bodyOf(recomputeAsks(gateway)[1])["delta_patch"] as Record<string, unknown>[]
    expect(adopted[0]).toMatchObject({ field: "prb_scheduler", value: "pf" })
  })

  it("recommends which stations to leave on without ever offering the site's own, and applies a combination", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway)
    openDrawer("基站组合推荐")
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
    const gateway = serveWorkbench()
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
    const gateway = serveWorkbench()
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
    const gateway = serveWorkbench()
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
    const gateway = serveWorkbench()
    await openWorkbench(gateway)

    fireEvent.change(screen.getByLabelText("上传外观模型"), { target: { files: [new File([new Uint8Array([103, 108, 84, 70])], "hall.obj")] } })
    expect(textOf(await waitFor(() => screen.getByRole("alert"), { timeout: LOOKUP_MS }))).toContain("glTF")
    expect(requestsOf(gateway).filter((request) => request.path.includes("/gltf"))).toHaveLength(0)

    // A container whose lengths do not add up is refused by the gateway, and the page says so.
    fireEvent.change(screen.getByLabelText("上传外观模型"), { target: { files: [new File([brokenGlbFixture("length")], "hall.glb")] } })
    await waitFor(() => expect(requestsOf(gateway).filter((request) => request.path.includes("/gltf")).map((request) => request.status)).toEqual([400]))
    expect(screen.getAllByRole("alert").map(textOf).join(" ")).toContain("没有上传")

    fireEvent.change(screen.getByLabelText("上传外观模型"), { target: { files: [new File([minimalGlbFixture()], "hall.glb")] } })
    await waitFor(() => expect(requestsOf(gateway).filter((request) => request.path.includes("/gltf")).map((request) => request.status)).toEqual([400, 201]))
    const upload = requestsOf(gateway).filter((request) => request.path.includes("/gltf"))[1] as FakeRequest
    expect(upload.path).toBe("/api/v1/twin/venues/lab-studio/gltf?filename=hall.glb")
    expect(upload.body).toBeInstanceOf(Uint8Array)
    await waitFor(() => expect(textOf(screen.getByRole("status", { name: "外观模型" }))).toContain("已存储"))
  })

  it("lists the runs of the user, newest first, with the workbench's own marked", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway)

    // The listing holds the runs the gateway has made: so far the one this workbench opened the scene with.
    const table = await waitFor(() => screen.getByRole("table", { name: "运行记录" }), { timeout: LOOKUP_MS })
    const rows = within(table).getAllByRole("row")
    expect(rows).toHaveLength(2)
    expect(textOf(rows[1] as HTMLElement)).toContain(BASE_RUN_ID)
    expect(textOf(rows[1] as HTMLElement)).toContain("本次工作台")
  })
})

describe("words and refusals", () => {
  it("names each thing as the chosen vocabulary does, and never calls a terminal a user", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway)

    choose(screen.getByRole("combobox", { name: "术语显示风格" }), "lab-workbench")
    expect(screen.getByRole("heading", { level: 2, name: "发射分支开关" })).not.toBeNull()
    openTab("终端")
    await waitFor(() => expect(textOf(screen.getByRole("heading", { level: 2, name: "机器狗" }))).toBe("机器狗"))
    expect(document.body.textContent).not.toContain("用户")
    expect(document.body.textContent).not.toMatch(/\bUsers?\b/)
  })

  it("keeps the scene as it was when the engine cannot run, and says so", async () => {
    const gateway = serveWorkbench({ refused: { 1: { status: 503, code: "ENGINE_UNAVAILABLE" } } })
    await openWorkbench(gateway)

    fireEvent.click(switchOf("rru-5"))

    const notice = await waitFor(() => screen.getByRole("alert"), { timeout: LOOKUP_MS })
    expect(textOf(notice)).toContain("引擎当前不可用")
    await waitFor(() => expect(checked(switchOf("rru-5"))).toBe(true))
    expect(screen.queryByText(/估算中/)).toBeNull()
  })

  it("says when an exact recomputation ends without a run, and shows the engine's numbers until it is asked again", async () => {
    const gateway = serveWorkbench({ recompute: { 1: { status: "failed", run_id: null, error_message: "the engine stopped" } } })
    await openWorkbench(gateway)

    fireEvent.click(switchOf("rru-5"))

    await waitFor(() => expect(textOf(screen.getByRole("status", { name: "改动状态" }))).toContain("精确重算失败"))
    // Nothing of the failed edit is passed off as the engine's result, and nothing reads as a number that is not one.
    // What the status says of the numbers agrees with what their badge says: they are the engine's, not an estimate.
    expect(document.body.textContent).not.toContain("当前为估算")
    const cards = textOf(screen.getByRole("region", { name: "关键指标" }))
    expect(cards).not.toMatch(/NaN|Infinity/)
    expect(cards).toContain("-82.0 dBm")
    // The station is still switched in the scene the page holds: the gateway took the edit, and only its run failed.
    expect(checked(switchOf("rru-5"))).toBe(false)
    expect(isDisabled(screen.getByRole("button", { name: "立即应用并重算" }))).toBe(false)
  })

  it("writes no remark of its own on the page and loads nothing from another site", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway)
    expect(document.body.textContent).not.toContain("//")
    const addresses = Array.from(document.querySelectorAll("[src], [href]")).flatMap((element) => [
      element.getAttribute("src") ?? "",
      element.getAttribute("href") ?? "",
    ])
    expect(addresses.filter((address) => /^https?:\/\//.test(address))).toEqual([])
  })
})

/** Every edit the page sent, to whichever session: the gateway gives each session an id of its own. */
const recomputeAsks = (network: Network): FakeRequest[] =>
  requestsOf(network).filter((request) => request.method === "POST" && /\/api\/v1\/twin\/sessions\/[^/]+\/recompute$/.test(request.path))
const seqsOf = (network: Network): number[] => recomputeAsks(network).map((request) => Number(bodyOf(request)["edit_seq"]))
const statusAsks = (network: Network, seq: number): FakeRequest[] =>
  requestsOf(network).filter((request) => request.method === "GET" && request.path.endsWith(`/recompute/${seq}`))
const noticesOf = (word: string): number => screen.queryAllByText(word).length
const statusText = (): string => textOf(screen.getByRole("status", { name: "改动状态" }))
const kpiText = (): string => textOf(screen.getByRole("region", { name: "关键指标" }))
const REPLACED = "精确结果已替换估算"

/** Hands the file chooser's input a file, as a person choosing any file would. */
const uploadFile = (label: string, file: File): void => {
  fireEvent.change(screen.getByLabelText(label), { target: { files: [file] } })
}

describe("the numbers of a session's edits", () => {
  it("goes on counting the edits of a session after its scene is computed again from the beginning", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(switchOf("rru-5"))
    await waitFor(() => expect(seqsOf(gateway)).toEqual([1]))
    await waitFor(() => expect(noticesOf(REPLACED)).toBe(1))

    await user.click(screen.getByRole("button", { name: "立即应用并重算" }))
    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("run"))).toHaveLength(2))
    await waitFor(() => expect(sent(gateway, "GET", "/api/v1/twin/runs/run-scene-2/playback/meta")).toHaveLength(1))

    await user.click(switchOf("rru-5"))

    // The session is the same one, so the next edit is the second: the gateway refuses an edit numbered with one it took.
    await waitFor(() => expect(seqsOf(gateway)).toEqual([1, 2]))
    expect(recomputeAsks(gateway).map((request) => request.status)).toEqual([202, 202])
    await waitFor(() => expect(noticesOf(REPLACED)).toBe(2))
    expect(sent(gateway, "GET", "/api/v1/twin/runs/run-edit-2/playback/meta")).toHaveLength(1)
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("counts the next edit from where the session stands once it is read again, after another client took edits", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway)
    const user = userEvent.setup()

    // Another client took six edits of this session while the page was open; the page still counts from one.
    gateway.takeEdit(SESSION_ID, 6)
    await user.click(switchOf("rru-5"))
    await waitFor(() => expect(recomputeAsks(gateway).map((request) => request.status)).toEqual([422]))
    await waitFor(() => expect(textOf(screen.getByRole("alert"))).toContain("取代"))
    await waitFor(() => expect(checked(switchOf("rru-5"))).toBe(true))

    // The page read the session again: the next edit is counted after the six the session took.
    await user.click(switchOf("rru-5"))
    await waitFor(() => expect(seqsOf(gateway)).toEqual([1, 7]))
    await waitFor(() => expect(noticesOf(REPLACED)).toBe(1))
  })

  it("keeps recomputing the edit before a later one the gateway refuses, and shows the refused one its refusal", async () => {
    let released = false
    const gateway = serveWorkbench({ hold: () => released, refused: { 2: { status: 503, code: "ENGINE_UNAVAILABLE" } } })
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(switchOf("rru-5"))
    await waitFor(() => expect(seqsOf(gateway)).toEqual([1]))
    await waitFor(() => expect(screen.getAllByText(/估算中/).length).toBeGreaterThan(0))

    // The gateway checks the second edit before it touches the first: refused, it leaves the first running.
    await user.click(switchOf("rru-3"))
    await waitFor(() => expect(seqsOf(gateway)).toEqual([1, 2]))
    await waitFor(() => expect(textOf(screen.getByRole("alert"))).toContain("引擎当前不可用"))
    await waitFor(() => expect(checked(switchOf("rru-3"))).toBe(true))
    await waitFor(() => expect(checked(switchOf("rru-5"))).toBe(false))
    const pollsSoFar = statusAsks(gateway, 1).length
    expect(statusText()).toMatch(/估算/)

    released = true

    await waitFor(() => expect(noticesOf(REPLACED)).toBe(1))
    expect(statusAsks(gateway, 1).length).toBeGreaterThan(pollsSoFar)
    expect(sent(gateway, "GET", `/api/v1/twin/runs/${EDIT_RUN_ID}/playback/meta`)).toHaveLength(1)
    expect(statusText()).not.toMatch(/估算/)
  })

  it("ignores a late estimate and a late exact result of an edit that a later one has superseded", async () => {
    const gateway = serveWorkbench()
    // The first edit's estimate and the first reading of its job are held back until the second edit has had its result.
    const releaseEstimate = gateway.defer({ method: "POST", path: sessionRoute("estimate"), times: 1 })
    const releaseStatus = gateway.defer({ method: "GET", path: `${sessionRoute("recompute")}/1`, times: 1 })
    await openWorkbench(gateway)
    const user = userEvent.setup()

    await user.click(switchOf("rru-5"))
    await waitFor(() => expect(sent(gateway, "POST", sessionRoute("estimate"))).toHaveLength(1))
    await waitFor(() => expect(statusAsks(gateway, 1)).toHaveLength(1))
    await user.click(switchOf("rru-3"))
    await waitFor(() => expect(noticesOf(REPLACED)).toBe(1))
    await waitFor(() => expect(sent(gateway, "GET", `/api/v1/twin/runs/${SECOND_RUN_ID}/playback/meta`)).toHaveLength(1))

    // The first edit's answers arrive now: an estimate that reads -61.0 dBm, and a job that ended in its own run.
    releaseEstimate()
    releaseStatus()
    await letRejectionsSurface()
    await new Promise<void>((resolve) => {
      setTimeout(resolve, 80)
    })

    expect(sent(gateway, "GET", `/api/v1/twin/runs/${EDIT_RUN_ID}/playback/meta`)).toHaveLength(0)
    expect(noticesOf(REPLACED)).toBe(1)
    expect(screen.queryByText(/估算中/)).toBeNull()
    expect(kpiText()).toContain("-82.0 dBm")
    expect(kpiText()).not.toContain("-61.0")
  })
})

describe("asking the gateway how an edit's recomputation stands", () => {
  const refusals: readonly (readonly [number, string, string])[] = [
    [404, "RESOURCE_NOT_FOUND", "没有这条记录"],
    [403, "FORBIDDEN", "权限"],
    [422, "SEMANTIC_VALIDATION_ERROR", "拒绝"],
  ]

  it.each(refusals)("stops waiting when the gateway answers %s, and says so", async (status, code, word) => {
    const gateway = serveWorkbench()
    const rejections = watchUnhandledRejections()
    await openWorkbench(gateway, "/twin/workbench", { pollMs: 5 })
    const user = userEvent.setup()
    gateway.refuse({ method: "GET", path: `${sessionRoute("recompute")}/1` }, { status, code })

    await user.click(switchOf("rru-5"))

    // The page does not wait for ever for a recomputation it can no longer ask about.
    await waitFor(() => expect(document.body.textContent).toContain(word), { timeout: LOOKUP_MS })
    expect(screen.queryByText(/估算中/)).toBeNull()
    const polls = statusAsks(gateway, 1).length
    await new Promise<void>((resolve) => {
      setTimeout(resolve, 60)
    })
    expect(statusAsks(gateway, 1).length).toBe(polls)
    await letRejectionsSurface()
    expect(rejections.count()).toBe(0)
    rejections.stop()
    expect(screen.getByRole("heading", { level: 1, name: "数字孪生工作区" })).not.toBeNull()
  })

  it("stops asking after a bounded number of tries when the gateway cannot be reached", async () => {
    const gateway = serveWorkbench()
    const rejections = watchUnhandledRejections()
    await openWorkbench(gateway, "/twin/workbench", { pollMs: 5 })
    const user = userEvent.setup()
    // Only this one route dies: the rest of the gateway answers.
    gateway.cut({ method: "GET", path: `${sessionRoute("recompute")}/1` })

    await user.click(switchOf("rru-5"))

    await waitFor(() => expect(screen.queryByText(/估算中/)).toBeNull(), { timeout: LOOKUP_MS })
    const polls = statusAsks(gateway, 1).length
    expect(polls).toBeGreaterThanOrEqual(2)
    expect(polls).toBeLessThanOrEqual(8)
    await new Promise<void>((resolve) => {
      setTimeout(resolve, 60)
    })
    expect(statusAsks(gateway, 1).length).toBe(polls)
    // What is shown is said to have failed, with the way to compute the scene again.
    expect(screen.getAllByRole("alert").map(textOf).join(" ")).toMatch(/没有完成|无法|没有/)
    expect(isDisabled(screen.getByRole("button", { name: "立即应用并重算" }))).toBe(false)
    await letRejectionsSurface()
    expect(rejections.count()).toBe(0)
    rejections.stop()
  })
})

describe("a scene brought in as a file", () => {
  const library = (): HTMLSelectElement => screen.getByRole("combobox", { name: "场景" }) as HTMLSelectElement
  const venueWithoutBoundary = (): Record<string, unknown> => {
    return withoutKeys(workbenchVenueFixture(), "site_boundary")
  }

  it("is refused when its venue has no boundary, and the scene on the page stays as it was", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway)
    const rejections = watchUnhandledRejections()
    const hostile = {
      bundle: { ...workbenchBundleFixture(), bundle_id: "hostile", venue: { venue_id: "lab-studio", version: "0.0.9", sha256: "a".repeat(64) } },
      venue: { ...venueWithoutBoundary(), version: "0.0.9" },
    }

    uploadFile("导入场景文件", new File([JSON.stringify(hostile)], "scene.json"))

    await waitFor(() => expect(textOf(screen.getByRole("alert"))).toContain("场所文档"))
    expect(sent(gateway, "POST", SESSIONS)).toHaveLength(1)
    expect(sent(gateway, "POST", "/api/v1/twin/venues")).toHaveLength(0)
    openTab("概览")
    expect(library().value).toBe("lab-workbench")
    openTab("基站")
    expect(within(switches()).getByRole("checkbox", { name: "开关 rru-5" })).not.toBeNull()
    await letRejectionsSurface()
    expect(rejections.count()).toBe(0)
    rejections.stop()
  })

  it("is refused when it carries no script at all", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "概览" })
    const withoutScript = withoutKeys(workbenchBundleFixture(), "timeline_actions")

    uploadFile("导入场景文件", new File([JSON.stringify({ bundle: withoutScript })], "scene.json"))

    await waitFor(() => expect(textOf(screen.getByRole("alert"))).toContain("场景"))
    expect(sent(gateway, "POST", SESSIONS)).toHaveLength(1)
  })

  it("stores the sound venue it carries before a session is opened on it, when the gateway has no such venue", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "概览" })
    const venue = workbenchVenueFixture({ venue_id: "annex", version: "1.0.0", name: "附楼" })
    const brought = {
      bundle: { ...workbenchBundleFixture(), bundle_id: "annex-scene", name: "附楼的场景", venue: { venue_id: "annex", version: "1.0.0", sha256: "b".repeat(64) } },
      venue,
    }

    uploadFile("导入场景文件", new File([JSON.stringify(brought)], "scene.json"))

    await waitFor(() => expect(sent(gateway, "POST", "/api/v1/twin/venues")).toHaveLength(1))
    await waitFor(() => expect(sent(gateway, "POST", SESSIONS)).toHaveLength(2))
    expect(bodyOf(sent(gateway, "POST", SESSIONS)[1])["bundle"]).toMatchObject({ bundle_id: "annex-scene" })
    await waitFor(() => expect(sent(gateway, "GET", "/api/v1/twin/runs/run-scene-2/playback/meta")).toHaveLength(1))
    expect(screen.getByRole("heading", { level: 1, name: "数字孪生工作区" })).not.toBeNull()
  })

  it("keeps the scene on the page when the gateway refuses to store the venue it carries", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "概览" })
    // A version under the platform's own venue id is an Administrator's alone to add.
    const brought = {
      bundle: { ...workbenchBundleFixture(), bundle_id: "wont-store", venue: { venue_id: "lab-studio", version: "9.9.9", sha256: "b".repeat(64) } },
      venue: workbenchVenueFixture({ version: "9.9.9" }),
    }

    uploadFile("导入场景文件", new File([JSON.stringify(brought)], "scene.json"))

    await waitFor(() => expect(textOf(screen.getByRole("alert"))).toContain("权限"))
    expect(sent(gateway, "POST", SESSIONS)).toHaveLength(1)
    expect(library().value).toBe("lab-workbench")
  })

  it("keeps the scene on the page when the gateway refuses to open a session on it", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "概览" })
    // A script that switches the Live Site's own station: the gateway refuses the scene.
    const aimed = workbenchBundleFixture({
      bundle_id: "aimed-at-site",
      timeline_actions: [{ action_id: "a", kind: "station_switch", at_s: 5, target_id: "rru-live-1", params: { on: false } }],
    })

    uploadFile("导入场景文件", new File([JSON.stringify({ bundle: aimed })], "scene.json"))

    await waitFor(() => expect(textOf(screen.getByRole("alert"))).toContain("现场设备只读"))
    expect(sent(gateway, "POST", SESSIONS).map((request) => request.status)).toEqual([201, 403])
    expect(sent(gateway, "POST", "/api/v1/twin/sessions/sess-2/run")).toHaveLength(0)
    expect(sent(gateway, "POST", sessionRoute("run"))).toHaveLength(1)
    expect(library().value).toBe("lab-workbench")
    expect(statusText()).toContain("引擎")
  })
})

describe("refusals across the gateway's routes", () => {
  const refusals: readonly (readonly [number, string, string])[] = [
    [401, "UNAUTHENTICATED", "重新登录"],
    [403, "FORBIDDEN", "权限"],
    [404, "RESOURCE_NOT_FOUND", "没有这条记录"],
    [503, "SERVICE_UNAVAILABLE", "稍后"],
  ]
  const routes: readonly { readonly name: string; readonly path: string; readonly run: (user: ReturnType<typeof userEvent.setup>) => Promise<void> }[] = [
    { name: "a coverage field", path: "/api/v1/twin/coverage", run: async (user) => void (openTab("数据") ?? (await user.click(screen.getByRole("button", { name: "重算射线" })))) },
    {
      name: "a coverage delta",
      path: "/api/v1/twin/coverage/delta",
      run: async (user) => {
        openTab("数据")
        // The baseline can be set only once a field is there to keep: the page says so by enabling the way to it.
        await waitFor(() => expect(screen.getByRole("button", { name: "设为对照" }).hasAttribute("disabled")).toBe(false))
        await user.click(screen.getByRole("button", { name: "设为对照" }))
        // A field at another height is another field; computed again as the scene stands, it is the same one, and nothing is compared.
        fireEvent.change(screen.getByRole("combobox", { name: "测量高度" }), { target: { value: "0.5" } })
      },
    },
    {
      name: "a walk's fit",
      path: "/api/v1/twin/coverage/bias-regression",
      run: async (user) => {
        openTab("数据")
        // The calibration is switched on only once the gateway has said the venue is calibrated.
        const switchControl = screen.getByRole("checkbox", { name: "校准：按场所随附的步行校准覆盖场" })
        await waitFor(() => expect(switchControl.hasAttribute("disabled")).toBe(false))
        await user.click(switchControl)
      },
    },
    {
      // The Calibration is read of each field of which none is held: a field at another height is another field.
      name: "a calibration",
      path: "/api/v1/twin/coverage/calibration",
      run: async () => void (openTab("数据") ?? fireEvent.change(screen.getByRole("combobox", { name: "测量高度" }), { target: { value: "0.5" } })),
    },
    { name: "a comparison of runs", path: "/api/v1/twin/compare", run: async (user) => void (openDrawer("调度策略与运行对比") ?? (await user.click(screen.getByRole("button", { name: "对比运行" })))) },
    { name: "a station recommendation", path: "/api/v1/twin/recommend-stations", run: async (user) => void (openDrawer("基站组合推荐") ?? (await user.click(screen.getByRole("button", { name: "推荐基站组合" })))) },
    { name: "a restoration of the Live Site", path: sessionRoute("restore-site"), run: async (user) => void (await user.click(screen.getByRole("button", { name: "恢复现场" }))) },
  ]

  const cases = routes.flatMap((route) => refusals.map(([status, code, word]) => ({ route, status, code, word })))

  it.each(cases)("says so, and stays whole, when the gateway answers $status to $route.name", async ({ route, status, code, word }) => {
    const gateway = serveWorkbench({ labFields: true })
    const rejections = watchUnhandledRejections()
    await openWorkbench(gateway)
    const user = userEvent.setup()
    gateway.refuse({ method: "POST", path: route.path }, { status, code })

    await route.run(user)

    await waitFor(() => expect(document.body.textContent).toContain(word), { timeout: LOOKUP_MS })
    expect(screen.queryByRole("table", { name: "运行对比" })).toBeNull()
    await letRejectionsSurface()
    expect(rejections.count()).toBe(0)
    rejections.stop()
    expect(screen.getByRole("heading", { level: 1, name: "数字孪生工作区" })).not.toBeNull()
    // The stations' page is still there, and its switches still work.
    openTab("基站")
    expect(isDisabled(switchOf("rru-5"))).toBe(false)
  })

  it.each(refusals)("says so when the gateway answers %s to an appearance model", async (status, code, word) => {
    const gateway = serveWorkbench()
    const rejections = watchUnhandledRejections()
    await openWorkbench(gateway)
    gateway.refuse({ method: "POST", path: "/api/v1/twin/venues/lab-studio/gltf" }, { status, code })

    uploadFile("上传外观模型", new File([minimalGlbFixture()], "hall.glb"))

    await waitFor(() => expect(document.body.textContent).toContain(word), { timeout: LOOKUP_MS })
    await letRejectionsSurface()
    expect(rejections.count()).toBe(0)
    rejections.stop()
  })
})

describe("a jammer that emits only inside a window", () => {
  const clockText = (): string => textOf(screen.getByRole("status", { name: "虚拟时钟" }))
  const broughtScript = (gateway: Network): { timeline_actions: Record<string, unknown>[]; scenario: { jammers: Record<string, { start_s: number; stop_s: number | null }> } } =>
    bodyOf(sent(gateway, "POST", SESSIONS).at(-1))["bundle"] as never

  it("is switched by a live edit while it emits, at the moment the playhead stands at", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "终端" })
    const user = userEvent.setup()

    fireEvent.change(screen.getByRole("slider", { name: "时间轴" }), { target: { value: "20" } })
    await waitFor(() => expect(clockText()).toContain("00:20.0"))
    await user.click(within(screen.getByRole("list", { name: "终端" })).getByRole("button", { name: `选择 ${DOG}` }))
    expect(textOf(screen.getByText(/邻区干扰会开启离监测对象最近的干扰机/))).toContain(`干扰机 ${JAMMER_ID}`)
    expect(textOf(screen.getByText(/邻区干扰会开启离监测对象最近的干扰机/))).toContain(`节点 ${JAMMER_NODE}`)

    await user.click(screen.getByRole("button", { name: "邻区干扰" }))

    await waitFor(() => expect(recomputeAsks(gateway)).toHaveLength(1))
    expect(recomputeAsks(gateway)[0]?.status).toBe(202)
    expect(bodyOf(recomputeAsks(gateway)[0])).toMatchObject({
      edit_seq: 1,
      edit_time_s: 20,
      delta_patch: [{ target_kind: "jammer", target_id: JAMMER_ID, field: "enabled", op: "set", value: true }],
    })
    expect(sent(gateway, "POST", SESSIONS)).toHaveLength(1)
  })

  it("has an action written into the scene's script when it is scheduled outside its window, and the window moves to that moment", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "实验" })
    openDrawer("动作导演")
    const user = userEvent.setup()

    choose(screen.getByRole("combobox", { name: "动作类型" }), "interference")
    choose(screen.getByRole("combobox", { name: "目标" }), JAMMER_ID)
    const moment = screen.getByRole("spinbutton", { name: "动作时刻 (s)" })
    await user.type(moment, "10")
    await user.keyboard("{Enter}")
    await user.click(screen.getByRole("button", { name: "加入时间轴" }))

    // The gateway would refuse a live edit at 10 s: the jammer emits only from 15 s. The action is a
    // timed action of the scene instead, which the gateway applies at any moment.
    await waitFor(() => expect(sent(gateway, "POST", SESSIONS)).toHaveLength(2))
    const rebuilt = broughtScript(gateway)
    expect(rebuilt.timeline_actions.at(-1)).toMatchObject({ kind: "interference", at_s: 10, target_id: JAMMER_NODE, params: { jammer_id: JAMMER_ID, on: true } })
    // The jammer is set to emit from the action's moment, for as long as it emitted before.
    expect(rebuilt.scenario.jammers[JAMMER_ID]).toMatchObject({ start_s: 10, stop_s: 25 })
    expect(recomputeAsks(gateway)).toHaveLength(0)
    await waitFor(() => expect(sent(gateway, "GET", "/api/v1/twin/runs/run-scene-2/playback/meta")).toHaveLength(1))
  })

  it("is set to emit from the playhead when a disturbance is let in before its window opens", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "终端" })
    const user = userEvent.setup()
    await user.click(within(screen.getByRole("list", { name: "终端" })).getByRole("button", { name: `选择 ${DOG}` }))

    await user.click(screen.getByRole("button", { name: "邻区干扰" }))

    await waitFor(() => expect(sent(gateway, "POST", SESSIONS)).toHaveLength(2))
    const rebuilt = broughtScript(gateway)
    expect(rebuilt.timeline_actions.at(-1)).toMatchObject({ kind: "interference", at_s: 0, target_id: JAMMER_NODE, params: { jammer_id: JAMMER_ID, on: true } })
    expect(rebuilt.scenario.jammers[JAMMER_ID]).toMatchObject({ start_s: 0, stop_s: 15 })
  })
})

describe("what carries over, and what is sent again", () => {
  const picker = (): HTMLSelectElement => screen.getByRole("combobox", { name: "场景" }) as HTMLSelectElement

  it("sends a field's value again when it is entered again after the gateway refused it the first time", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway)
    const user = userEvent.setup()
    // The first edit the gateway cannot take; the ones after it it can.
    gateway.refuse({ method: "POST", path: sessionRoute("recompute"), times: 1 }, { status: 503, code: "ENGINE_UNAVAILABLE" })
    await user.click(screen.getByRole("button", { name: "工参 rru-5" }))
    const power = () => screen.getByRole("spinbutton", { name: "发射功率 (dBm)" }) as HTMLInputElement
    await user.clear(power())
    await user.type(power(), "18")
    await user.keyboard("{Enter}")
    await waitFor(() => expect(recomputeAsks(gateway).map((request) => request.status)).toEqual([503]))
    await waitFor(() => expect(Number(power().value)).toBe(10))

    await user.clear(power())
    await user.type(power(), "18")
    await user.keyboard("{Enter}")

    await waitFor(() => expect(recomputeAsks(gateway).map((request) => request.status)).toEqual([503, 202]))
    await waitFor(() => expect(noticesOf(REPLACED)).toBe(1))
  })

  it("carries nothing of one scene over to the next, and opens the scene a link of the library names", async () => {
    const gateway = serveWorkbench({ otherScenes: [workbenchBundleFixture({ bundle_id: "other-scene", name: "另一个场景" })] })
    await openWorkbench(gateway)
    const user = userEvent.setup()

    // In the first scene: a run kept as the one to compare with, and a terminal locked as the monitored target.
    await user.click(switchOf("rru-5"))
    await waitFor(() => expect(noticesOf(REPLACED)).toBe(1))
    await user.click(screen.getByRole("button", { name: "锁定当前运行为对照" }))
    openTab("终端")
    await user.click(within(screen.getByRole("list", { name: "终端" })).getByRole("button", { name: `选择 ${DOG}` }))
    await user.click(screen.getByRole("checkbox", { name: "锁定监测对象" }))
    expect(screen.getAllByText("已锁定监测对象").length).toBeGreaterThan(0)
    expect(screen.getByRole("button", { name: "取消锁定对照" })).not.toBeNull()

    openTab("概览")
    await user.selectOptions(picker(), "other-scene")

    await waitFor(() => expect(sent(gateway, "POST", SESSIONS)).toHaveLength(2))
    expect(bodyOf(sent(gateway, "POST", SESSIONS)[1])["bundle"]).toMatchObject({ bundle_id: "other-scene" })
    await waitFor(() => expect(picker().value).toBe("other-scene"))
    // Nothing chosen or kept in the first scene is carried into the second.
    openTab("终端")
    await waitFor(() => expect(screen.queryByText("已锁定监测对象")).toBeNull())
    expect(checked(screen.getByRole("checkbox", { name: "锁定监测对象" }))).toBe(false)
    expect(screen.getByRole("button", { name: "锁定当前运行为对照" })).not.toBeNull()
    expect(textOf(screen.getByRole("status", { name: "改动状态" }))).toContain("引擎")

    // The library lists the first scene with a link to it, and the link opens it.
    const row = within(screen.getByRole("table", { name: "场景库" })).getByText("实验室：工作台").closest("tr") as HTMLElement
    openTab("概览")
    await user.click(within(row).getByRole("link", { name: "打开" }))

    await waitFor(() => expect(sent(gateway, "POST", SESSIONS)).toHaveLength(3))
    expect(bodyOf(sent(gateway, "POST", SESSIONS)[2])["bundle"]).toMatchObject({ bundle_id: "lab-workbench" })
    await waitFor(() => expect(picker().value).toBe("lab-workbench"))
  })
})

describe("a scene the gateway refused to open", () => {
  /** A scene file whose venue is a new version under the platform's own venue id: the gateway refuses to store it. */
  const refusedImport = (): void => {
    const brought = {
      bundle: { ...workbenchBundleFixture(), bundle_id: "wont-store", venue: { venue_id: "lab-studio", version: "9.9.9", sha256: "b".repeat(64) } },
      venue: workbenchVenueFixture({ version: "9.9.9" }),
    }
    uploadFile("导入场景文件", new File([JSON.stringify(brought)], "scene.json"))
  }

  it("leaves the counting of the session's edits where it stood", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway)
    const user = userEvent.setup()
    // Two edits of the first session, both taken and recomputed.
    await user.click(switchOf("rru-5"))
    await waitFor(() => expect(noticesOf(REPLACED)).toBe(1))
    await user.click(switchOf("rru-3"))
    await waitFor(() => expect(noticesOf(REPLACED)).toBe(2))
    expect(seqsOf(gateway)).toEqual([1, 2])

    // A scene brought in as a file, whose venue the gateway refuses to store.
    refusedImport()
    await waitFor(() => expect(textOf(screen.getByRole("alert"))).toContain("权限"))

    // A change made by opening the session anew on the rebuilt scene, which the gateway refuses.
    gateway.refuse({ method: "POST", path: SESSIONS, times: 1 }, { status: 403, code: "SITE_BOUNDARY_LOCKED" })
    // The A3 policy is joined from the page of the experiments; the switches are on that of the stations.
    openTab("实验")
    await user.click(screen.getByRole("button", { name: "为场景加入 A3 切换策略" }))
    openTab("基站")
    await waitFor(() => expect(sent(gateway, "POST", SESSIONS).map((request) => request.status)).toEqual([201, 403]))

    // The session on screen is still the first one, and its next edit is its third: nothing is numbered from the beginning again.
    await waitFor(() => expect(isDisabled(switchOf("rru-5"))).toBe(false))
    await user.click(switchOf("rru-5"))
    await waitFor(() => expect(seqsOf(gateway)).toEqual([1, 2, 3]))
    expect(recomputeAsks(gateway).map((request) => request.status)).toEqual([202, 202, 202])
    await waitFor(() => expect(noticesOf(REPLACED)).toBe(3))
  })

  it("leaves the counting alone when the session it opened could not compute its scene", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway)
    const user = userEvent.setup()
    await user.click(switchOf("rru-5"))
    await waitFor(() => expect(noticesOf(REPLACED)).toBe(1))
    await user.click(switchOf("rru-3"))
    await waitFor(() => expect(noticesOf(REPLACED)).toBe(2))

    // The gateway opens a session on the rebuilt scene, but cannot run it.
    gateway.refuse({ method: "POST", path: "/api/v1/twin/sessions/sess-2/run", times: 1 }, { status: 503, code: "ENGINE_UNAVAILABLE" })
    // The A3 policy is joined from the page of the experiments; the switches are on that of the stations.
    openTab("实验")
    await user.click(screen.getByRole("button", { name: "为场景加入 A3 切换策略" }))
    openTab("基站")
    await waitFor(() => expect(sent(gateway, "POST", SESSIONS)).toHaveLength(2))
    // The failure is told of on the page, and nothing else is: the session on screen is still the first one.
    await waitFor(() => expect(screen.getAllByRole("alert").map(textOf).join(" ")).toContain("引擎当前不可用"))
    expect(sent(gateway, "POST", "/api/v1/twin/sessions/sess-2/recompute")).toHaveLength(0)

    await waitFor(() => expect(isDisabled(switchOf("rru-5"))).toBe(false))
    await user.click(switchOf("rru-5"))
    await waitFor(() => expect(seqsOf(gateway)).toEqual([1, 2, 3]))
    expect(recomputeAsks(gateway).every((request) => request.path === sessionRoute("recompute") && request.status === 202)).toBe(true)
    await waitFor(() => expect(noticesOf(REPLACED)).toBe(3))
  })

  it("keeps following the recomputation of the session's edit through the refusals", async () => {
    let released = false
    const gateway = serveWorkbench({ hold: () => released })
    const rejections = watchUnhandledRejections()
    await openWorkbench(gateway, "/twin/workbench", { pollMs: 5 })
    const user = userEvent.setup()

    // The first edit's recomputation is still running.
    await user.click(switchOf("rru-5"))
    await waitFor(() => expect(statusAsks(gateway, 1).length).toBeGreaterThan(1))
    await waitFor(() => expect(screen.getAllByText(/估算中/).length).toBeGreaterThan(0))

    refusedImport()
    await waitFor(() => expect(textOf(screen.getByRole("alert"))).toContain("权限"))
    gateway.refuse({ method: "POST", path: SESSIONS, times: 1 }, { status: 403, code: "SITE_BOUNDARY_LOCKED" })
    // The A3 policy is joined from the page of the experiments; the switches are on that of the stations.
    openTab("实验")
    await user.click(screen.getByRole("button", { name: "为场景加入 A3 切换策略" }))
    openTab("基站")
    await waitFor(() => expect(sent(gateway, "POST", SESSIONS).map((request) => request.status)).toEqual([201, 403]))

    // The gateway went on being asked how the first edit stands, all through the two refusals.
    const pollsAtRefusal = statusAsks(gateway, 1).length
    await waitFor(() => expect(statusAsks(gateway, 1).length).toBeGreaterThan(pollsAtRefusal + 1), { timeout: LOOKUP_MS })
    await waitFor(() => expect(isDisabled(switchOf("rru-5"))).toBe(false))
    expect(screen.getAllByText(/估算中/).length).toBeGreaterThan(0)

    released = true

    await waitFor(() => expect(noticesOf(REPLACED)).toBe(1))
    expect(sent(gateway, "GET", `/api/v1/twin/runs/${EDIT_RUN_ID}/playback/meta`)).toHaveLength(1)
    expect(screen.queryByText(/估算中/)).toBeNull()
    await letRejectionsSurface()
    expect(rejections.count()).toBe(0)
    rejections.stop()
  })

  it("shows the estimate of a rebuilt scene at once, ahead of the estimate of the session's own edit", async () => {
    const gateway = serveWorkbench({ hold: () => false })
    await openWorkbench(gateway, "/twin/workbench", { pollMs: 5 })
    const user = userEvent.setup()
    await user.click(switchOf("rru-5"))
    await waitFor(() => expect(statusText()).toContain("关闭基站 rru-5"))
    // The session's own edit is still being recomputed (its reading is held), and the rebuilt scene's
    // exact run is held back too, so that the rebuilt scene's estimate is what is on screen meanwhile.
    const releaseRun = gateway.defer({ method: "GET", path: "/api/v1/jobs/job-sess-2-run", times: 1 })

    // The A3 policy is joined from the page of the experiments; the switches are on that of the stations.
    openTab("实验")
    await user.click(screen.getByRole("button", { name: "为场景加入 A3 切换策略" }))
    openTab("基站")

    await waitFor(() => expect(sent(gateway, "POST", "/api/v1/twin/sessions/sess-2/estimate")).toHaveLength(1))
    // The estimate on screen is the rebuilt scene's, not the session's own edit's.
    await waitFor(() => expect(statusText()).toContain("A3 切换策略参数"))
    expect(statusText()).not.toContain("关闭基站 rru-5")
    expect(statusText()).toContain("估算")
    expect(kpiText()).toContain("-61.0 dBm")

    releaseRun()

    await waitFor(() => expect(noticesOf(REPLACED)).toBe(1))
    expect(sent(gateway, "GET", "/api/v1/twin/runs/run-scene-2/playback/meta")).toHaveLength(1)
  })

  it("keeps the estimate of the session's own edit on screen when the gateway refuses the rebuilt scene", async () => {
    let released = false
    const gateway = serveWorkbench({ hold: () => released })
    await openWorkbench(gateway, "/twin/workbench", { pollMs: 5 })
    const user = userEvent.setup()
    await user.click(switchOf("rru-5"))
    await waitFor(() => expect(statusText()).toContain("关闭基站 rru-5"))
    await waitFor(() => expect(kpiText()).toContain("-61.0 dBm"))

    gateway.refuse({ method: "POST", path: SESSIONS, times: 1 }, { status: 403, code: "SITE_BOUNDARY_LOCKED" })
    // The A3 policy is joined from the page of the experiments; the switches are on that of the stations.
    openTab("实验")
    await user.click(screen.getByRole("button", { name: "为场景加入 A3 切换策略" }))
    openTab("基站")
    await waitFor(() => expect(sent(gateway, "POST", SESSIONS).map((request) => request.status)).toEqual([201, 403]))
    await waitFor(() => expect(isDisabled(switchOf("rru-5"))).toBe(false))

    // The cards still hold the estimate of the session's own edit, badged as one.
    expect(kpiText()).toContain("-61.0 dBm")
    expect(screen.getAllByText(/估算中/).length).toBeGreaterThan(0)

    released = true

    await waitFor(() => expect(noticesOf(REPLACED)).toBe(1))
    expect(sent(gateway, "GET", `/api/v1/twin/runs/${EDIT_RUN_ID}/playback/meta`)).toHaveLength(1)
  })
})

describe("an action of a scene's script that carries no parameters", () => {
  it("is refused when it is brought in as a file, and the scene on the page stays as it was", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "概览" })
    const rejections = watchUnhandledRejections()
    const bare = {
      ...workbenchBundleFixture(),
      bundle_id: "no-params",
      timeline_actions: [{ action_id: "act-np", kind: "station_switch", at_s: 1, target_id: "rru-5" }],
    }

    uploadFile("导入场景文件", new File([JSON.stringify({ bundle: bare })], "scene.json"))

    await waitFor(() => expect(screen.getAllByRole("alert").map(textOf).join(" ")).toContain("定时动作"))
    expect(sent(gateway, "POST", SESSIONS)).toHaveLength(1)
    expect(textOf(screen.getByRole("status", { name: "当前打开的场景" }))).toContain("lab-workbench")
    await letRejectionsSurface()
    expect(rejections.count()).toBe(0)
    rejections.stop()
    expect(screen.getByRole("heading", { level: 1, name: "数字孪生工作区" })).not.toBeNull()
  })
})

describe("the drawers of the laboratory's workflow", () => {
  it("name what they hold once: a panel a drawer holds draws no second heading of the drawer's own name", async () => {
    const gateway = serveWorkbench()
    await openWorkbench(gateway, "/twin/workbench", { tab: "实验" })

    // The scene library's drawer is open as the workbench's address opens it: its name stands once,
    // as the drawer's own heading of the second level, and the library's table follows it.
    const library = screen.getByRole("dialog", { name: "场景库" })
    expect(within(library).getAllByRole("heading", { name: "场景库" })).toHaveLength(1)
    expect(within(library).getAllByRole("heading", { level: 2 }).map(textOf)).toEqual(["场景库", "保存、导出与导入", "运行记录"])
    expect(within(library).getByRole("table", { name: "场景库" })).toBeDefined()

    openDrawer("动作导演")
    const director = screen.getByRole("dialog", { name: "动作导演" })
    expect(within(director).getAllByRole("heading", { name: "动作导演" })).toHaveLength(1)
    expect(within(director).getByRole("combobox", { name: "动作类型" })).toBeDefined()
  })
})
