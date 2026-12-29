import { configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter } from "react-router-dom"
import { afterEach, describe, expect, it, vi } from "vitest"
import { SessionProvider } from "../../session/SessionContext"
import { FakeGateway } from "../../testing/fakeGateway"
import { DIGESTS, engineBackendsFixture, venueFixture } from "../../twin/api/twinFixtures"
import type { EngineBackendListResponseJson, TwinVenueListResponseJson, VenueKind } from "../../twin/api/types"
import { labFieldRefsFixture, parkLikeBundleFixture, workbenchBundleFixture, workbenchVenueFixture } from "../../twin/workbench/workbenchFixtures"
import {
  TWIN_ALGORITHMS_PATH,
  TWIN_DATACENTER_PATH,
  TWIN_HIGH_SPEED_PATH,
  TWIN_OVERVIEW_PATH,
  TWIN_PIPELINE_PATH,
  TWIN_PLAYBACK_PATH,
  TWIN_REALTIME_PATH,
  TWIN_WORKBENCH_PATH,
} from "../../twin/architecture/twinRoutes"
import { SHIPPED_VENUE_IDS, SHIPPED_VENUES } from "../../twin/architecture/shippedVenues"
import { TwinOverviewPage } from "./TwinOverviewPage"

// The opening view draws a scene, a monitor and five more pages of its dock, and other files test
// beside this one on a shared machine: each lookup and each test has longer than it usually has.
configure({ asyncUtilTimeout: 8000 })
vi.setConfig({ testTimeout: 30000 })

/** The words the design forbids on a page that says every part of the twin is delivered. */
const PLACEHOLDER_WORDS = ["计划中", "即将推出", "不适用", "尚未实现", "待实现", "planned", "coming soon", "not applicable"]

function renderOverview(gateway: FakeGateway, path = TWIN_OVERVIEW_PATH): void {
  render(
    <MemoryRouter initialEntries={[path]}>
      <SessionProvider fetch={gateway.fetch}>
        <TwinOverviewPage />
      </SessionProvider>
    </MemoryRouter>,
  )
}

/** What the gateway stores for each place the platform ships. */
const storedShippedVenues: TwinVenueListResponseJson = {
  venues: SHIPPED_VENUES.map((venue) => ({
    venue_id: venue.venueId,
    version: "1.0.0",
    name: venue.name,
    kind: venue.kind,
    sha256: "d".repeat(64),
    owner_user_id: null,
    created_at: "2026-12-25T08:00:00Z",
  })),
}

function serveEnginesAndVenues(gateway: FakeGateway, answers: { engines?: EngineBackendListResponseJson; venues?: TwinVenueListResponseJson } = {}): void {
  gateway.answer("GET", "/api/v1/twin/engines", () => ({ status: 200, body: answers.engines ?? engineBackendsFixture() }))
  gateway.answer("GET", "/api/v1/twin/venues", () => ({ status: 200, body: answers.venues ?? storedShippedVenues }))
}

/** The places as the gateway keeps them: each one's document at version 1.0.0, and one scene made in it. */
function servePlaces(gateway: FakeGateway, places: readonly { readonly venueId: string; readonly name: string; readonly kind: VenueKind; readonly sceneName: string }[]): void {
  for (const place of places) {
    const sceneId = `${place.venueId}-scene`
    gateway.answer("GET", `/api/v1/twin/venues/${place.venueId}/versions/1.0.0`, () => ({
      status: 200,
      body: { venue: venueFixture({ venue_id: place.venueId, name: place.name, kind: place.kind }), sha256: "e".repeat(64), owner_user_id: null, created_at: "2026-12-25T08:00:00Z" },
    }))
    gateway.answer("GET", `/api/v1/twin/scenes/${sceneId}`, () => ({
      status: 200,
      body: {
        bundle: workbenchBundleFixture({ bundle_id: sceneId, name: place.sceneName, venue: { venue_id: place.venueId, version: "1.0.0", sha256: DIGESTS.buildPlan } }),
        sha256: "f".repeat(64),
        owner_user_id: null,
        created_at: "2026-12-25T08:00:00Z",
      },
    }))
  }
  // The listing is asked for one place at a time; the stand-in matches a route without its query, so one answer serves them all.
  gateway.answer("GET", "/api/v1/twin/scenes", (request) => {
    const place = places.find((candidate) => candidate.venueId === new URL(request.path, "https://console.local").searchParams.get("venue_id"))
    return {
      status: 200,
      body: {
        bundles:
          place === undefined
            ? []
            : [{ bundle_id: `${place.venueId}-scene`, name: place.sceneName, venue_id: place.venueId, venue_version: "1.0.0", sha256: "f".repeat(64), owner_user_id: null, created_at: "2026-12-25T08:00:00Z" }],
      },
    }
  })
}

/** A place whose scene is shaped like the park's, served as the gateway would. */
function serveParkLikePlace(gateway: FakeGateway): void {
  const venueId = "campus-binjiang"
  gateway.answer("GET", `/api/v1/twin/venues/${venueId}/versions/1.0.0`, () => ({
    status: 200,
    body: { venue: workbenchVenueFixture({ venue_id: venueId, name: "滨江科创园", kind: "campus_3d" }), sha256: "e".repeat(64), owner_user_id: null, created_at: "2026-12-25T08:00:00Z" },
  }))
  gateway.answer("GET", "/api/v1/twin/scenes/park-like", () => ({
    status: 200,
    body: { bundle: parkLikeBundleFixture({ venue: { venue_id: venueId, version: "1.0.0", sha256: DIGESTS.buildPlan } }), sha256: "f".repeat(64), owner_user_id: null, created_at: "2026-12-25T08:00:00Z" },
  }))
  gateway.answer("GET", "/api/v1/twin/scenes", () => ({
    status: 200,
    body: { bundles: [{ bundle_id: "park-like", name: "园区：三座基站与核心网关", venue_id: venueId, venue_version: "1.0.0", sha256: "f".repeat(64), owner_user_id: null, created_at: "2026-12-25T08:00:00Z" }] },
  }))
}

/** Opens the dock's page of the place itself, where its architecture, its scenes, its engines and its runs are; the dock opens on the monitor of the scene. */
function openOverviewPage(): void {
  fireEvent.click(screen.getByRole("tab", { name: /^概览/ }))
}

/** The line under the bar that says what the scene on screen simplifies. */
const simplificationLine = (): string => document.querySelector(".twin-workspace-simplification")?.textContent ?? ""

afterEach(() => {
  window.localStorage.clear()
})

describe("the Digital Twin overview", () => {
  it("leads with the five parts of the Digital Twin architecture, each explained and nowhere marked as still to come", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    renderOverview(gateway)
    openOverviewPage()

    const architecture = await screen.findByRole("region", { name: "数字孪生五部分架构" })
    for (const part of ["物理实体", "虚拟实体", "孪生数据", "孪生服务", "双向连接"]) {
      expect(within(architecture).getByRole("heading", { name: new RegExp(part) })).toBeDefined()
    }
    // Every card says what it holds in the platform: none is a name alone.
    const cards = within(architecture).getAllByRole("article")
    expect(cards).toHaveLength(5)
    for (const card of cards) {
      expect(within(card).getAllByRole("listitem").length).toBeGreaterThan(0)
      expect(within(card).getAllByRole("link").length).toBeGreaterThan(0)
    }
    for (const word of PLACEHOLDER_WORDS) {
      expect(document.body.textContent?.toLowerCase()).not.toContain(word.toLowerCase())
    }
  })

  it("leads from each part to the pages that carry it in the console", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    renderOverview(gateway)
    openOverviewPage()

    const architecture = await screen.findByRole("region", { name: "数字孪生五部分架构" })
    const linked = within(architecture)
      .getAllByRole("link")
      .map((link) => link.getAttribute("href"))
    for (const path of [
      TWIN_PLAYBACK_PATH,
      TWIN_WORKBENCH_PATH,
      TWIN_HIGH_SPEED_PATH,
      TWIN_ALGORITHMS_PATH,
      TWIN_PIPELINE_PATH,
      TWIN_DATACENTER_PATH,
      TWIN_REALTIME_PATH,
    ]) {
      expect(linked).toContain(path)
    }
  })

  it("maps the five parts onto the eleven layers a person perceives, leaving no layer unclaimed", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    renderOverview(gateway)
    openOverviewPage()

    const layers = within(await screen.findByRole("region", { name: "十一个感知层次" })).getAllByRole("listitem")
    expect(layers).toHaveLength(11)
    expect(layers.map((layer) => layer.textContent?.match(/层次 (\d+)/)?.[1])).toEqual(
      Array.from({ length: 11 }, (_, index) => String(index + 1)),
    )
    for (const layer of layers) {
      // Each layer names the part, or parts, of the twin that hold it.
      expect(layer.textContent).toMatch(/物理实体|虚拟实体|孪生数据|孪生服务|双向连接/)
    }
  })

  it("changes to the five-layer platform view and back, with the two threads that run through every layer", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    renderOverview(gateway)
    openOverviewPage()
    await screen.findByRole("region", { name: "数字孪生五部分架构" })

    await userEvent.click(screen.getByRole("radio", { name: /平台五层实现/ }))

    const implementation = screen.getByRole("region", { name: "平台五层实现" })
    for (const layer of ["L5 交互应用层", "L4 孪生服务层", "L3 模型与仿真层", "L2 数据层", "L1 现场接入层"]) {
      const heading = within(implementation).getByRole("heading", { name: new RegExp(layer) })
      const card = heading.closest("article")
      expect(card).not.toBeNull()
      expect(within(card as HTMLElement).getAllByRole("listitem").length).toBeGreaterThan(0)
    }
    expect(within(implementation).getByText("贯穿一：可信度与来源")).toBeDefined()
    expect(within(implementation).getByText("贯穿二：现场与边界")).toBeDefined()
    // The change is clean: one view is on the page at a time.
    expect(screen.queryByRole("region", { name: "数字孪生五部分架构" })).toBeNull()

    await userEvent.click(screen.getByRole("radio", { name: /数字孪生五部分架构/ }))
    expect(screen.getByRole("region", { name: "数字孪生五部分架构" })).toBeDefined()
    expect(screen.queryByRole("region", { name: "平台五层实现" })).toBeNull()
  })
})

describe("the places a person can open", () => {
  it("are offered in the bar above the scene — the walking campus and the Binjiang park, the campus first — and open on the walking campus", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    renderOverview(gateway)

    // One choice of place is on the screen: the bar's (the record's Q1). Of the platform's own places it
    // offers the two the owner kept, in the owner's order: the walking campus the workspace opens on
    // (the record's Q3), then the Binjiang park.
    const bar = await screen.findByRole("combobox", { name: "场所" })
    expect(within(bar).getAllByRole("option").map((option) => option.getAttribute("value"))).toEqual(["campus-walk", "campus-binjiang"])
    expect(within(bar).getAllByRole("option").map((option) => option.textContent)).toEqual(["步行园区", "滨江科创园"])
    expect((bar as HTMLSelectElement).value).toBe("campus-walk")
    expect(screen.queryAllByRole("combobox", { name: /场所/ })).toHaveLength(1)
    // The other places the platform ships are kept, each with its way into its workbench.
    expect(SHIPPED_VENUES.map((venue) => venue.venueId)).toEqual([...SHIPPED_VENUE_IDS])
    expect(SHIPPED_VENUES.map((venue) => venue.venueId)).toEqual(["campus-binjiang", "lab-studio", "campus-small", "campus-walk", "factory-demo", "high-speed-hetero"])
  })

  it("show, in the panel at the right, what the place the bar has chosen holds, and the way into it", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    renderOverview(gateway)

    openOverviewPage()
    // The workspace opens on the walking campus, and the panel says what that place holds.
    const chosen = await screen.findByRole("region", { name: "所选场所" })
    expect(chosen.textContent).toContain("步行园区")
    expect(chosen.textContent).toContain("三维园区")
    expect(chosen.textContent).toContain("1 条步行路线")
    expect(within(chosen).getByRole("link", { name: /步行园区工作台/ }).getAttribute("href")).toContain(TWIN_WORKBENCH_PATH)

    // The place is chosen in the bar, and the panel follows it: the whole card is drawn at the panel's width.
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "场所" }), "campus-binjiang")
    await waitFor(() => expect(screen.getByRole("region", { name: "所选场所" }).textContent).toContain("滨江科创园"))
    expect(screen.getByRole("region", { name: "所选场所" }).textContent).toContain("8 条路线")
    expect(screen.getByRole("region", { name: "所选场所" }).textContent).toContain("已存入平台 · 版本 1.0.0")
    expect(within(screen.getByRole("region", { name: "所选场所" })).getByRole("link", { name: /园区工作台/ }).getAttribute("href")).toContain("venue=campus-binjiang")
  })

  it("offers a venue of the signed-in user's own beside the platform's", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway, {
      venues: {
        venues: [
          ...storedShippedVenues.venues,
          {
            venue_id: venueFixture({ venue_id: "my-rooftop", name: "我的楼顶", kind: "factory" }).venue_id,
            version: "2.1.0",
            name: "我的楼顶",
            kind: "factory",
            sha256: "e".repeat(64),
            owner_user_id: "usr-researcher",
            created_at: "2026-12-25T09:00:00Z",
          },
        ],
      },
    })
    renderOverview(gateway)

    const bar = await screen.findByRole("combobox", { name: "场所" })
    expect(within(bar).getByRole("option", { name: "我的楼顶" })).toBeDefined()
  })

  it.each([
    ["refuses", 403],
    ["knows nothing of the route", 404],
  ])("keeps the platform's own places when the gateway %s, and says that it did not read the stored ones", async (_what, status) => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    gateway.answer("GET", "/api/v1/twin/venues", () => ({ status, body: { error_code: "X", message: "no venues", details: {} } }))
    renderOverview(gateway)

    const bar = await screen.findByRole("combobox", { name: "场所" })
    expect(within(bar).getAllByRole("option").map((option) => option.getAttribute("value"))).toEqual(["campus-walk", "campus-binjiang"])
    // The console opens on plain Chinese, so the panel of the place is named 场所 (the record's Q12).
    openOverviewPage()
    const places = screen.getByRole("region", { name: "场所" })
    expect(within(places).getByRole("status")).toBeDefined()
  })
})

describe("the line that says what the scene on screen simplifies", () => {
  it("names the place and the scene that are drawn, and follows the place chosen in the bar", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    servePlaces(gateway, [
      { venueId: "campus-walk", name: "步行园区", kind: "campus_3d", sceneName: "步行园区：行人 A 从中心楼后走过" },
      { venueId: "campus-binjiang", name: "滨江科创园", kind: "campus_3d", sceneName: "滨河园区" },
    ])
    renderOverview(gateway)

    // The walking campus, drawn from its venue and the script of its scene; nothing has been computed.
    await waitFor(() => expect(simplificationLine()).toContain("步行园区"))
    await waitFor(() => expect(simplificationLine()).toContain("行人 A 从中心楼后走过"))
    expect(simplificationLine()).toContain("没有引擎计算的结果")

    // The place is chosen in the bar: the line names the other place and its own scene, and no longer the first.
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "场所" }), "campus-binjiang")
    await waitFor(() => expect(simplificationLine()).toContain("滨河园区"))
    expect(simplificationLine()).toContain("滨江科创园")
    expect(simplificationLine()).not.toContain("步行园区")
  })

  it("says so when the place could not be read, naming the place", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    renderOverview(gateway, `${TWIN_OVERVIEW_PATH}?venue=lab-studio`)

    await waitFor(() => expect(simplificationLine()).toContain("没有读到"))
    expect(simplificationLine()).toContain("实验室")
  })
})

describe("the engine backends on this host", () => {
  it("says of each engine whether this host can run it, and why it cannot when it cannot", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    renderOverview(gateway)
    openOverviewPage()

    const backends = await screen.findByRole("region", { name: "引擎后端" })
    const python = within(backends).getByRole("article", { name: /Python 引擎/ })
    const lena = within(backends).getByRole("article", { name: /ns-3 \+ 5G-LENA 引擎/ })
    expect(within(python).getByText("可用")).toBeDefined()
    expect(within(lena).getByText("不可用")).toBeDefined()
    expect(lena.textContent).toContain("docker_image_not_found")
    // The capability each engine publishes is named, so two runs can be told apart by it.
    expect(python.textContent).toContain("1.1.0")
  })

  it.each([
    ["answers 503", 503],
    ["cannot be reached", 0],
  ])("still names both engines when the gateway %s, and says that their state is not known", async (_what, status) => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    if (status === 0) {
      gateway.goDown()
    } else {
      gateway.answer("GET", "/api/v1/twin/engines", () => ({ status, body: { error_code: "ENGINE_UNAVAILABLE", message: "no probe", details: {} } }))
    }
    renderOverview(gateway)
    openOverviewPage()

    const backends = await screen.findByRole("region", { name: "引擎后端" })
    expect(within(backends).getAllByRole("article")).toHaveLength(2)
    expect(within(backends).getAllByText("状态未知")).toHaveLength(2)
  })
})

describe("a core gateway in the place", () => {
  it("is drawn and named apart from the stations: by the scenario's links, the station no terminal is linked to is the core", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    serveParkLikePlace(gateway)
    renderOverview(gateway, `${TWIN_OVERVIEW_PATH}?venue=campus-binjiang`)
    await screen.findByRole("heading", { level: 1, name: "数字孪生工作区" })

    // On the plan, the stations are named by their own names and the core as what it is.
    const plan = await screen.findByRole("application", { name: "场所平面图" })
    await waitFor(() => expect(plan.querySelector('[data-node-label="core"]')?.textContent).toBe("核心网关"))
    expect(plan.querySelector('[data-node-id="core"]')?.getAttribute("data-kind")).toBe("core")
    expect(plan.querySelector('[data-node-label="station-1"]')?.textContent).toBe("station-1")

    // The stations' page of the dock counts the three stations the terminals are linked to, and names the core apart from them.
    fireEvent.click(screen.getByRole("tab", { name: /^基站/ }))
    const stations = screen.getByRole("list", { name: "基站" })
    expect(stations.querySelectorAll("li")).toHaveLength(3)
    expect(within(stations).queryByText("core")).toBeNull()
    const core = screen.getByRole("list", { name: "核心网关" })
    expect(core.querySelectorAll("li")).toHaveLength(1)
    expect(core.textContent).toContain("core")
  })
})

describe("the data a place ships, in the opening view", () => {
  it("marks the walks a program made as synthetic reference data, and says the place has no measurement", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    const venueId = "lab-studio"
    // The laboratory's three walks, as its venue ships them since its walks were marked: `method` names what made them.
    const walks = labFieldRefsFixture().filter((field) => field.kind === "measured_walk")
    gateway.answer("GET", `/api/v1/twin/venues/${venueId}/versions/1.1.0`, () => ({
      status: 200,
      body: { venue: workbenchVenueFixture({ venue_id: venueId, version: "1.1.0", precomputed_fields: walks }), sha256: "e".repeat(64), owner_user_id: null, created_at: "2026-12-25T08:00:00Z" },
    }))
    gateway.answer("GET", "/api/v1/twin/scenes", () => ({ status: 200, body: { bundles: [] } }))
    gateway.answer("GET", "/api/v1/twin/venues", () => ({
      status: 200,
      body: { venues: [{ venue_id: venueId, version: "1.1.0", name: "实验室", kind: "indoor_lab", sha256: "d".repeat(64), owner_user_id: null, created_at: "2026-12-25T08:00:00Z" }] },
    }))
    renderOverview(gateway, `${TWIN_OVERVIEW_PATH}?venue=${venueId}`)
    await screen.findByRole("heading", { level: 1, name: "数字孪生工作区" })

    fireEvent.click(screen.getByRole("tab", { name: /^数据/ }))
    await waitFor(() => expect(document.body.textContent).toContain("0 次实测步行 · 3 次合成参考数据"))
    const table = screen.getByRole("table", { name: "场所随附的数据" })
    expect(within(table).getAllByText("合成参考数据")).toHaveLength(3)
    expect(within(table).queryByText("实测步行")).toBeNull()
  })

  it("calls what it reads of a terminal the engine's statistics of a window, and never a measurement", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    renderOverview(gateway, `${TWIN_OVERVIEW_PATH}?venue=lab-studio`)
    await screen.findByRole("heading", { level: 1, name: "数字孪生工作区" })

    // The engine computes what a terminal received and carried in a window; a measurement is what
    // a campaign or a Live Site makes, and the place's page does not call the engine's numbers one.
    fireEvent.click(screen.getByRole("tab", { name: /^终端/ }))
    const panel = screen.getByRole("region", { name: "终端" })
    expect(panel.textContent).toContain("引擎")
    expect(panel.textContent).toContain("统计")
    expect(panel.textContent).not.toContain("测量")
  })
})

describe("the words the overview uses", () => {
  it("follow the vocabulary a person chooses", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    renderOverview(gateway)
    openOverviewPage()
    await screen.findByRole("region", { name: "场所" })

    await userEvent.selectOptions(screen.getByRole("combobox", { name: "术语显示风格" }), "lab-workbench")

    // The laboratory's researchers call a Twin Venue an 实验场景; the panel takes their word.
    expect(screen.queryByRole("region", { name: "场所" })).toBeNull()
    expect(screen.getByRole("region", { name: "实验场景" })).toBeDefined()

    // The platform's own words are the other choice, for whoever reads the console beside the glossary.
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "术语显示风格" }), "canonical")
    expect(screen.getByRole("region", { name: "Twin Venue (孪生场所)" })).toBeDefined()
  })
})
