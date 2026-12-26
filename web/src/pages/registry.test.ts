import { describe, expect, it } from "vitest"
import { CONSTELLATION_VIEW_PATH, ConstellationPage } from "../twin/constellation/ConstellationPage"
import {
  TWIN_ALGORITHMS_PATH,
  TWIN_DATACENTER_PATH,
  TWIN_HIGH_SPEED_PATH,
  TWIN_OVERVIEW_PATH,
  TWIN_PIPELINE_PATH,
  TWIN_PLAYBACK_PATH,
  TWIN_REALTIME_PATH,
  TWIN_WORKBENCH_PATH,
} from "../twin/architecture/twinRoutes"
import { HighSpeedHeteroPage } from "./twin/HighSpeedHeteroPage"
import { TwinOverviewPage } from "./twin/TwinOverviewPage"
import { TwinPlaybackPage } from "./twin/TwinPlaybackPage"
import {
  TwinAlgorithmsPage,
  TwinDataCenterPage,
  TwinDemosPage,
  TwinPipelinePage,
  TwinRealtimePage,
} from "./twin/TwinSubpages"
import { TwinWorkbenchPage } from "./twin/TwinWorkbenchPage"
import { CONSOLE_HOME_PATH, CONSOLE_PAGES } from "./registry"

const ORDINARY_PAGES = [
  "/scenarios",
  "/experiments",
  "/experiments/:experimentId",
  "/jobs",
  "/jobs/:jobId",
  "/runs/:runId",
  "/measured-data",
  "/host",
  "/access-tokens",
]

/** The Digital Twin's pages, at their routes and with the names the navigation gives them. */
const TWIN_PAGES: Readonly<Record<string, string>> = {
  [TWIN_OVERVIEW_PATH]: "数字孪生",
  [TWIN_WORKBENCH_PATH]: "孪生工作台",
  [TWIN_PLAYBACK_PATH]: "运行回放",
  [TWIN_HIGH_SPEED_PATH]: "高速异构仿真",
  [TWIN_ALGORITHMS_PATH]: "算法引擎对比",
  [TWIN_PIPELINE_PATH]: "作业链路编排",
  [TWIN_DATACENTER_PATH]: "运行数据中心",
  [TWIN_REALTIME_PATH]: "实时数据接入",
  "/twin/demos": "演示实验库",
}

/** The pages of the console that no section of the navigation lists, in the order the registry
 * holds them: the page of one record, reached by following a link to it, and the Constellation
 * View, kept out of the navigation until the lines are merged. */
const OUTSIDE_THE_NAVIGATION = [
  "/experiments/:experimentId",
  "/jobs/:jobId",
  "/runs/:runId",
  CONSTELLATION_VIEW_PATH,
]

const pagesAt = (paths: readonly string[]): readonly string[] =>
  CONSOLE_PAGES.filter((page) => paths.includes(page.path)).map((page) => page.path)

describe("the console's page registry", () => {
  it("lists every page of the console with its route, in the order the navigation shows them", () => {
    expect(CONSOLE_PAGES.map((page) => page.path)).toEqual([
      ...ORDINARY_PAGES.slice(0, 8),
      "/audit",
      "/users",
      ...ORDINARY_PAGES.slice(8),
      ...Object.keys(TWIN_PAGES),
      CONSTELLATION_VIEW_PATH,
    ])
    expect(CONSOLE_PAGES.map((page) => page.title)).toEqual([
      "场景",
      "试验",
      "试验详情",
      "作业",
      "作业详情",
      "运行详情",
      "实测数据",
      "计算主机",
      "审计记录",
      "用户",
      "访问令牌",
      ...Object.values(TWIN_PAGES),
      "星座视图",
    ])
  })

  it("keeps the administrator's pages apart", () => {
    const adminOnly = CONSOLE_PAGES.filter((page) => page.adminOnly).map((page) => page.title)
    expect(adminOnly).toEqual(["审计记录", "用户"])
    const open = CONSOLE_PAGES.filter((page) => !page.adminOnly).map((page) => page.path)
    expect(open).toEqual([...ORDINARY_PAGES, ...Object.keys(TWIN_PAGES), CONSTELLATION_VIEW_PATH])
  })

  it("shows in the navigation the pages a user goes to, and not the page of one record", () => {
    // A detail page is reached by following a link to that record; a navigation entry
    // for it would have no record to show, and it made the navigation bar overflow.
    const inNavigation = CONSOLE_PAGES.filter((page) => page.inNavigation).map((page) => page.title)
    expect(inNavigation).toEqual([
      "场景",
      "试验",
      "作业",
      "实测数据",
      "计算主机",
      "审计记录",
      "用户",
      "访问令牌",
      ...Object.values(TWIN_PAGES),
    ])
    const reachedByLink = CONSOLE_PAGES.filter((page) => !page.inNavigation).map((page) => page.path)
    expect(reachedByLink).toEqual(OUTSIDE_THE_NAVIGATION)
    // Every detail page is marked by its address: a route with a parameter in it is reached by a
    // link, and never listed in the navigation.
    for (const page of CONSOLE_PAGES) {
      if (page.path.includes(":")) {
        expect(page.inNavigation).toBe(false)
      }
    }
  })

  it("uses route paths the console may serve", () => {
    const paths = CONSOLE_PAGES.map((page) => page.path)
    for (const path of paths) {
      expect(path.startsWith("/")).toBe(true)
      expect(path.startsWith("/api")).toBe(false)
    }
    expect(new Set(paths).size).toBe(paths.length)
  })

  it("gives every page something to render", () => {
    for (const page of CONSOLE_PAGES) {
      expect(page.element).toBeDefined()
    }
  })

  it("opens the console on its first page", () => {
    expect(CONSOLE_HOME_PATH).toBe(CONSOLE_PAGES[0]?.path)
    expect(CONSOLE_HOME_PATH).toBe("/scenarios")
  })
})

describe("the Digital Twin in the console's page registry", () => {
  it("mounts a page at every route the twin's own pages link to, and at the route of its demonstrations", () => {
    // A twin page leads to the others by the constants of `twinRoutes`; a route the registry
    // spells another way is a link that ends on the page that says the address is unknown.
    const twinRoutes = [
      TWIN_OVERVIEW_PATH,
      TWIN_WORKBENCH_PATH,
      TWIN_PLAYBACK_PATH,
      TWIN_HIGH_SPEED_PATH,
      TWIN_ALGORITHMS_PATH,
      TWIN_PIPELINE_PATH,
      TWIN_DATACENTER_PATH,
      TWIN_REALTIME_PATH,
    ]
    for (const route of twinRoutes) {
      expect(CONSOLE_PAGES.filter((page) => page.path === route).length).toBe(1)
    }
    expect(pagesAt(Object.keys(TWIN_PAGES)).length).toBe(9)
  })

  it("opens every twin page to an ordinary user, from the navigation and by its address", () => {
    const twin = CONSOLE_PAGES.filter((page) => page.path.startsWith("/twin"))
    expect(twin.length).toBe(9)
    for (const page of twin) {
      expect(page.adminOnly).toBe(false)
      expect(page.inNavigation).toBe(true)
    }
  })

  it("mounts the page each twin route is the page of", () => {
    const mountedAt = new Map(CONSOLE_PAGES.map((page) => [page.path, page.element.type]))
    expect(mountedAt.get(TWIN_OVERVIEW_PATH)).toBe(TwinOverviewPage)
    expect(mountedAt.get(TWIN_WORKBENCH_PATH)).toBe(TwinWorkbenchPage)
    expect(mountedAt.get(TWIN_PLAYBACK_PATH)).toBe(TwinPlaybackPage)
    expect(mountedAt.get(TWIN_HIGH_SPEED_PATH)).toBe(HighSpeedHeteroPage)
    expect(mountedAt.get(TWIN_ALGORITHMS_PATH)).toBe(TwinAlgorithmsPage)
    expect(mountedAt.get(TWIN_PIPELINE_PATH)).toBe(TwinPipelinePage)
    expect(mountedAt.get(TWIN_DATACENTER_PATH)).toBe(TwinDataCenterPage)
    expect(mountedAt.get(TWIN_REALTIME_PATH)).toBe(TwinRealtimePage)
    expect(mountedAt.get("/twin/demos")).toBe(TwinDemosPage)
  })

  it("names the twin's overview and each of its pages as the navigation shows them", () => {
    const titled = new Map(CONSOLE_PAGES.map((page) => [page.path, page.title]))
    for (const [path, title] of Object.entries(TWIN_PAGES)) {
      expect(titled.get(path)).toBe(title)
    }
  })

  it("mounts the Constellation View at a route of its own, outside the twin's addresses and out of the navigation", () => {
    // The view is a component of its own until the lines are merged. It stands at a route no
    // section of the twin claims — the layout that lists the twin's pages is being rebuilt in
    // another line — and is listed in no navigation, since the Twin Workspace takes it in at the
    // merge. One page more than the record pages and the twin's; no entry more in the navigation.
    const mounted = CONSOLE_PAGES.filter((page) => page.path === CONSTELLATION_VIEW_PATH)
    expect(mounted).toHaveLength(1)
    expect(mounted[0]?.element.type).toBe(ConstellationPage)
    expect(mounted[0]?.title).toBe("星座视图")
    expect(mounted[0]?.inNavigation).toBe(false)
    expect(mounted[0]?.adminOnly).toBe(false)

    expect(CONSTELLATION_VIEW_PATH).toBe("/constellation-view")
    expect(CONSTELLATION_VIEW_PATH.startsWith("/twin")).toBe(false)
    expect(CONSOLE_PAGES).toHaveLength(ORDINARY_PAGES.length + 2 + Object.keys(TWIN_PAGES).length + 1)
    expect(CONSOLE_PAGES.filter((page) => page.inNavigation)).toHaveLength(8 + Object.keys(TWIN_PAGES).length)
  })
})
