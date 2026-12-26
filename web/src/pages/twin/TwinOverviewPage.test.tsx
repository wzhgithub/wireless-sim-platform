import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { MemoryRouter } from "react-router-dom"
import { afterEach, describe, expect, it } from "vitest"
import { SessionProvider } from "../../session/SessionContext"
import { FakeGateway } from "../../testing/fakeGateway"
import { engineBackendsFixture, venueFixture } from "../../twin/api/twinFixtures"
import type { EngineBackendListResponseJson, TwinVenueListResponseJson } from "../../twin/api/types"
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
import { HIGH_SPEED_PRESET_ID, SHIPPED_VENUE_IDS, SHIPPED_VENUES } from "../../twin/architecture/shippedVenues"
import { TwinOverviewPage } from "./TwinOverviewPage"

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

afterEach(() => {
  window.localStorage.clear()
})

describe("the Digital Twin overview", () => {
  it("leads with the five parts of the Digital Twin architecture, each explained and nowhere marked as still to come", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    renderOverview(gateway)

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

describe("the places a person can open from the overview", () => {
  it("lists the four built-in venues and the high-speed heterogeneous preset, the park first and the laboratory second", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    renderOverview(gateway)

    const venues = await screen.findByRole("region", { name: /孪生场所/ })
    const options = within(venues).getAllByRole("option").map((option) => option.getAttribute("value"))
    expect(options).toEqual([...SHIPPED_VENUE_IDS])
    // The order is the owner's (the record's Q25): the park the workspace opens on, then the laboratory.
    expect(within(venues).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "滨江科创园",
      "实验室",
      "小园区",
      "厂房",
      "高速异构走廊",
    ])
  })

  it("shows what the selected place holds and the way into it", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    renderOverview(gateway)

    await screen.findByRole("region", { name: /孪生场所/ })
    await userEvent.selectOptions(screen.getByRole("combobox", { name: /孪生场所/ }), HIGH_SPEED_PRESET_ID)

    const chosen = screen.getByRole("region", { name: "所选场所" })
    expect(chosen.textContent).toContain("20 座基站")
    expect(within(chosen).getByRole("link", { name: /高速异构/ }).getAttribute("href")).toContain(TWIN_HIGH_SPEED_PATH)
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

    const venues = await screen.findByRole("region", { name: /孪生场所/ })
    expect(within(venues).getByRole("option", { name: "我的楼顶" })).toBeDefined()
  })

  it.each([
    ["refuses", 403],
    ["knows nothing of the route", 404],
  ])("keeps the platform's own places when the gateway %s", async (_what, status) => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    gateway.answer("GET", "/api/v1/twin/venues", () => ({ status, body: { error_code: "X", message: "no venues", details: {} } }))
    renderOverview(gateway)

    const venues = await screen.findByRole("region", { name: /孪生场所/ })
    expect(within(venues).getAllByRole("option").map((option) => option.getAttribute("value"))).toEqual([...SHIPPED_VENUE_IDS])
    expect(within(venues).getByRole("status")).toBeDefined()
  })
})

describe("the engine backends on this host", () => {
  it("says of each engine whether this host can run it, and why it cannot when it cannot", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    renderOverview(gateway)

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

    const backends = await screen.findByRole("region", { name: "引擎后端" })
    expect(within(backends).getAllByRole("article")).toHaveLength(2)
    expect(within(backends).getAllByText("状态未知")).toHaveLength(2)
  })
})

describe("the words the overview uses", () => {
  it("follow the vocabulary a person chooses", async () => {
    const gateway = new FakeGateway()
    serveEnginesAndVenues(gateway)
    renderOverview(gateway)
    await screen.findByRole("region", { name: /孪生场所/ })

    await userEvent.selectOptions(screen.getByRole("combobox", { name: "术语显示风格" }), "lab-workbench")

    // The laboratory's researchers call a Twin Venue an 实验场景; the panel takes their word.
    expect(screen.queryByRole("region", { name: /孪生场所/ })).toBeNull()
    expect(screen.getByRole("region", { name: /实验场景/ })).toBeDefined()
  })
})
