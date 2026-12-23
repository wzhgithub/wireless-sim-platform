import { describe, expect, it } from "vitest"
import { CONSOLE_HOME_PATH, CONSOLE_PAGES } from "./registry"

describe("the console's page registry", () => {
  it("lists every page of the console with its route, in the order the navigation shows them", () => {
    expect(CONSOLE_PAGES.map((page) => page.path)).toEqual([
      "/scenarios",
      "/experiments",
      "/jobs",
      "/measured-data",
      "/host",
      "/audit",
      "/users",
    ])
    expect(CONSOLE_PAGES.map((page) => page.title)).toEqual([
      "场景",
      "试验",
      "作业",
      "实测数据",
      "计算主机",
      "审计记录",
      "用户",
    ])
  })

  it("keeps the administrator's pages apart", () => {
    const adminOnly = CONSOLE_PAGES.filter((page) => page.adminOnly).map((page) => page.title)
    expect(adminOnly).toEqual(["审计记录", "用户"])
    const open = CONSOLE_PAGES.filter((page) => !page.adminOnly).map((page) => page.title)
    expect(open).toEqual(["场景", "试验", "作业", "实测数据", "计算主机"])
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
