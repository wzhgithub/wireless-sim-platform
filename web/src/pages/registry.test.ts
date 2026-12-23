import { describe, expect, it } from "vitest"
import { CONSOLE_HOME_PATH, CONSOLE_PAGES } from "./registry"

describe("the console's page registry", () => {
  it("lists every page of the console with its route, in the order the navigation shows them", () => {
    expect(CONSOLE_PAGES.map((page) => page.path)).toEqual([
      "/scenarios",
      "/experiments",
      "/experiments/:experimentId",
      "/jobs",
      "/jobs/:jobId",
      "/runs/:runId",
      "/measured-data",
      "/host",
      "/audit",
      "/users",
      "/access-tokens",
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
    ])
  })

  it("keeps the administrator's pages apart", () => {
    const adminOnly = CONSOLE_PAGES.filter((page) => page.adminOnly).map((page) => page.title)
    expect(adminOnly).toEqual(["审计记录", "用户"])
    const open = CONSOLE_PAGES.filter((page) => !page.adminOnly).map((page) => page.title)
    expect(open).toEqual([
      "场景",
      "试验",
      "试验详情",
      "作业",
      "作业详情",
      "运行详情",
      "实测数据",
      "计算主机",
      "访问令牌",
    ])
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
    ])
    const reachedByLink = CONSOLE_PAGES.filter((page) => !page.inNavigation).map((page) => page.path)
    expect(reachedByLink).toEqual([
      "/experiments/:experimentId",
      "/jobs/:jobId",
      "/runs/:runId",
    ])
    // Every detail page is marked by its address: a route with a parameter in it.
    for (const page of CONSOLE_PAGES) {
      expect(page.inNavigation).toBe(!page.path.includes(":"))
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
  })
})
