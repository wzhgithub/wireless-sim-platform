import { describe, expect, it } from "vitest"
import { TwinWorkspace } from "../twin/workspace/TwinWorkspace"
import { TWIN_DEMOS_PATH, WORKSPACE_PART_PATH } from "../twin/workspace/workspaceRoutes"
import type { WorkspacePart } from "../twin/workspace/workspaceRoutes"
import { CONSTELLATION_VIEW_PATH } from "../twin/constellation/ConstellationPage"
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

/** The Digital Twin's workspace: its opening view, and the addresses of the pages it gathered. */
const TWIN_PAGES: Readonly<Record<string, string>> = {
  [WORKSPACE_PART_PATH.overview]: "数字孪生工作区",
  [WORKSPACE_PART_PATH.workbench]: "孪生工作台",
  [WORKSPACE_PART_PATH.playback]: "运行回放",
  [WORKSPACE_PART_PATH["high-speed"]]: "高速异构仿真",
  [WORKSPACE_PART_PATH.algorithms]: "算法引擎对比",
  [WORKSPACE_PART_PATH.pipeline]: "作业链路编排",
  [WORKSPACE_PART_PATH.datacenter]: "运行数据中心",
  [WORKSPACE_PART_PATH.realtime]: "实时数据接入",
  [TWIN_DEMOS_PATH]: "演示实验库",
}

/** The addresses of the pages the workspace gathered: reached by a link or a bookmark, never from the navigation. */
const GATHERED_TWIN_PATHS: readonly string[] = Object.keys(TWIN_PAGES).slice(1)

const pagesAt = (paths: readonly string[]): readonly string[] =>
  CONSOLE_PAGES.filter((page) => paths.includes(page.path)).map((page) => page.path)

describe("the console's page registry", () => {
  it("lists every page of the console with its route, in the order the navigation shows them", () => {
    expect(CONSOLE_PAGES.map((page) => page.path)).toEqual([
      WORKSPACE_PART_PATH.overview,
      ...ORDINARY_PAGES.slice(0, 8),
      "/audit",
      "/users",
      ...ORDINARY_PAGES.slice(8),
      ...GATHERED_TWIN_PATHS,
      CONSTELLATION_VIEW_PATH,
    ])
    expect(CONSOLE_PAGES.map((page) => page.title)).toEqual([
      "数字孪生工作区",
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
      "孪生工作台",
      "运行回放",
      "高速异构仿真",
      "算法引擎对比",
      "作业链路编排",
      "运行数据中心",
      "实时数据接入",
      "演示实验库",
      "星座视图",
    ])
  })

  it("keeps the administrator's pages apart", () => {
    const adminOnly = CONSOLE_PAGES.filter((page) => page.adminOnly).map((page) => page.title)
    expect(adminOnly).toEqual(["审计记录", "用户"])
    const open = CONSOLE_PAGES.filter((page) => !page.adminOnly).map((page) => page.path)
    expect(open).toEqual([WORKSPACE_PART_PATH.overview, ...ORDINARY_PAGES, ...GATHERED_TWIN_PATHS, CONSTELLATION_VIEW_PATH])
  })

  it("shows in the navigation the pages a user goes to, and not the page of one record", () => {
    // A detail page is reached by following a link to that record; a navigation entry
    // for it would have no record to show, and it made the navigation bar overflow.
    const inNavigation = CONSOLE_PAGES.filter((page) => page.inNavigation).map((page) => page.title)
    expect(inNavigation).toEqual(["数字孪生工作区", "场景", "试验", "作业", "实测数据", "计算主机", "审计记录", "用户", "访问令牌"])
    // The twin's gathered addresses are reached the same way: by the links that were written to them.
    const reachedByLink = CONSOLE_PAGES.filter((page) => !page.inNavigation).map((page) => page.path)
    expect(reachedByLink).toEqual(["/experiments/:experimentId", "/jobs/:jobId", "/runs/:runId", ...GATHERED_TWIN_PATHS, CONSTELLATION_VIEW_PATH])
    // Every detail page is marked by its address: a route with a parameter in it.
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

  it("opens the console on the Twin Workspace", () => {
    expect(CONSOLE_HOME_PATH).toBe(CONSOLE_PAGES[0]?.path)
    expect(CONSOLE_HOME_PATH).toBe(WORKSPACE_PART_PATH.overview)
  })
})

describe("the Digital Twin in the console's page registry", () => {
  it("mounts an address for every part of the workspace, and for the library of its demonstrations", () => {
    // A twin page leads to the others by the paths of `workspaceRoutes`; a route the registry
    // spells another way is a link that ends on the page that says the address is unknown.
    const parts: readonly WorkspacePart[] = ["overview", "workbench", "playback", "high-speed", "algorithms", "pipeline", "datacenter", "realtime"]
    for (const part of parts) {
      expect(CONSOLE_PAGES.filter((page) => page.path === WORKSPACE_PART_PATH[part]).length).toBe(1)
    }
    expect(pagesAt(Object.keys(TWIN_PAGES)).length).toBe(9)
  })

  it("opens every twin address to an ordinary user, and lists the workspace alone in the navigation", () => {
    const twin = CONSOLE_PAGES.filter((page) => page.path.startsWith("/twin"))
    expect(twin.length).toBe(9)
    for (const page of twin) {
      expect(page.adminOnly).toBe(false)
    }
    // The nine pages are gathered into one workspace: the navigation has one way into it, and the
    // other addresses open the part each page held.
    expect(twin.filter((page) => page.inNavigation).map((page) => page.path)).toEqual([WORKSPACE_PART_PATH.overview])
  })

  it("opens the workspace at every twin address, on the part the address names", () => {
    for (const [path] of Object.entries(TWIN_PAGES)) {
      const page = CONSOLE_PAGES.find((candidate) => candidate.path === path)
      expect(page?.element.type, path).toBe(TwinWorkspace)
    }
  })

  it("names the workspace and each gathered page as the bar above the page reads it", () => {
    const titled = new Map(CONSOLE_PAGES.map((page) => [page.path, page.title]))
    for (const [path, title] of Object.entries(TWIN_PAGES)) {
      expect(titled.get(path)).toBe(title)
    }
  })
})
