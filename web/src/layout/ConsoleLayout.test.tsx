import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import type { ReactElement } from "react"
import { FakeGateway, fakeAdmin, fakeUser } from "../testing/fakeGateway"
import { CONSOLE_PAGES } from "../pages/registry"
import { SignInPage } from "../pages/SignInPage"
import { SessionProvider, useGatewayClient } from "../session/SessionContext"
import { useTerminology } from "../twin/terminology/TerminologyProvider"
import { ConsoleLayout } from "./ConsoleLayout"

/** A page inside the layout that sends one request of its own through the client. */
function ClientProbe(): ReactElement {
  const client = useGatewayClient()
  return (
    <button
      type="button"
      onClick={() => {
        client.whoAmI().catch(() => undefined)
      }}
    >
      call-who-am-i
    </button>
  )
}

/** A page inside the layout that names a terminal in the words of the vocabulary in use. */
function TerminologyProbe(): ReactElement {
  const { t } = useTerminology()
  return <output aria-label="a terminal, as the page labels it">{t("Terminal Node")}</output>
}

function renderLayout(gateway: FakeGateway, initialPath: string): void {
  render(
    <MemoryRouter initialEntries={[initialPath]}>
      <SessionProvider fetch={gateway.fetch}>
        <Routes>
          <Route path="/login" element={<SignInPage />} />
          <Route element={<ConsoleLayout />}>
            {CONSOLE_PAGES.map((page) => (
              <Route key={page.path} path={page.path} element={page.element} />
            ))}
            <Route path="/probe" element={<ClientProbe />} />
            <Route path="/terminology-probe" element={<TerminologyProbe />} />
          </Route>
        </Routes>
      </SessionProvider>
    </MemoryRouter>,
  )
}

const EVERY_PAGE = ["数字孪生工作区", "星座视图", "场景", "试验", "作业", "实测数据", "计算主机", "访问令牌", "审计记录", "用户"]

/** The bar above the page, by the name it gives itself; it holds the way to the page, or a page's own lines. */
function theBar(): HTMLElement {
  const bar = document.querySelector<HTMLElement>("header.console-topbar")
  if (bar === null) {
    throw new Error("the bar above the page is not there")
  }
  return bar
}

/** The bar above the page: the one that holds the way to the page. */
function topBar(): HTMLElement {
  const bar = screen.getByRole("navigation", { name: "所在位置" }).closest("header")
  if (bar === null) {
    throw new Error("the way to the page is not held in a bar")
  }
  return bar
}

/** What the side panel lists: each group's name and the pages under it, in order. */
function groupsOf(navigation: HTMLElement): { readonly label: string | null; readonly links: readonly (string | null)[] }[] {
  return Array.from(navigation.querySelectorAll(":scope > div")).map((group) => ({
    label: group.querySelector("p")?.textContent ?? null,
    links: Array.from(group.querySelectorAll("a")).map((link) => link.textContent),
  }))
}

/**
 * The rules the console's stylesheet keeps for paper: its `@media print` block. The test runner
 * hands a stylesheet to a test as an empty module, so its text is read from its file.
 */
async function printRules(): Promise<string> {
  const specifier = ["node", "fs"].join(":")
  const fs = (await import(specifier)) as { readFileSync(path: string, encoding: string): string }
  const stylesheet = fs.readFileSync("src/index.css", "utf8")
  const start = stylesheet.indexOf("@media print {")
  expect(start).toBeGreaterThanOrEqual(0)
  let depth = 0
  for (let at = start; at < stylesheet.length; at += 1) {
    if (stylesheet[at] === "{") {
      depth += 1
    } else if (stylesheet[at] === "}") {
      depth -= 1
      if (depth === 0) {
        return stylesheet.slice(start, at + 1)
      }
    }
  }
  throw new Error("the print block of the console's stylesheet is not closed")
}

describe("the console's layout", () => {
  it("names every page an ordinary user may open, itself, and the way out", async () => {
    renderLayout(new FakeGateway(fakeUser()), "/jobs")
    const navigation = await screen.findByRole("navigation", { name: "控制台页面" })

    for (const title of ["数字孪生工作区", "星座视图", "场景", "试验", "作业", "实测数据", "计算主机", "访问令牌"]) {
      expect(new Map(
        Array.from(navigation.querySelectorAll("a")).map((link) => [link.textContent, link]),
      ).get(title)).toBeDefined()
    }
    // The administrator's pages stay out of an ordinary user's navigation.
    expect(navigation.textContent).not.toContain("审计记录")
    expect(navigation.textContent).not.toContain("用户")
    expect(screen.getByText("researcher")).toBeDefined()
    expect(screen.getByRole("button", { name: "退出登录" })).toBeDefined()
  })

  it("offers the administrator's pages to an administrator", async () => {
    renderLayout(new FakeGateway(fakeAdmin()), "/jobs")
    const navigation = await screen.findByRole("navigation", { name: "控制台页面" })

    for (const title of EVERY_PAGE) {
      expect(navigation.textContent).toContain(title)
    }
  })

  it("marks the page the user is on", async () => {
    renderLayout(new FakeGateway(fakeUser()), "/jobs")
    const link = await screen.findByRole("link", { name: "作业" })
    expect(link.getAttribute("aria-current")).toBe("page")
    const other = screen.getByRole("link", { name: "场景" })
    expect(other.getAttribute("aria-current")).toBeNull()
  })

  it("signing out ends the session and returns to the sign-in form", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    renderLayout(gateway, "/jobs")
    await screen.findByRole("navigation", { name: "控制台页面" })

    await user.click(screen.getByRole("button", { name: "退出登录" }))

    await waitFor(() => expect(screen.getByRole("heading", { name: "登录" })).toBeDefined())
    const signOut = gateway.requests.find((request) => request.path === "/api/v1/auth/sign-out")
    expect(signOut?.method).toBe("POST")
    expect(signOut?.headers["X-CSRF-Token"]).toBeTruthy()
  })

  it("while the console is still finding out who is signed in, it says so", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.latencyMs = 200
    renderLayout(gateway, "/jobs")
    expect(screen.getByText("正在连接网关…")).toBeDefined()

    await screen.findByRole("navigation", { name: "控制台页面" })
    expect(screen.queryByText("正在连接网关…")).toBeNull()
  })

  it("when the gateway cannot be reached, it says so and offers to try again, and retry recovers", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    gateway.goDown()
    renderLayout(gateway, "/jobs")

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toBe("无法连接网关，请检查网络后重试。")
    expect(screen.queryByRole("navigation")).toBeNull()

    gateway.down = false
    await user.click(screen.getByRole("button", { name: "重试" }))

    await waitFor(() => expect(screen.getByRole("navigation", { name: "控制台页面" })).toBeDefined())
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("shows the unreachable notice instead of stale content when the gateway drops mid-session", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    renderLayout(gateway, "/probe")
    await screen.findByRole("navigation", { name: "控制台页面" })

    // A page's own request meets the dead network.
    gateway.goDown()
    await user.click(screen.getByRole("button", { name: "call-who-am-i" }))

    await waitFor(() => expect(screen.getByRole("alert")).toBeDefined())
    expect(screen.getByRole("alert").textContent).toBe("无法连接网关，请检查网络后重试。")

    // Trying again with the gateway back brings the console back.
    gateway.down = false
    await user.click(screen.getByRole("button", { name: "重试" }))
    await waitFor(() => expect(screen.getByRole("navigation", { name: "控制台页面" })).toBeDefined())
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("a visitor nobody can name goes to the sign-in form", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.currentUser = null
    renderLayout(gateway, "/jobs")

    await waitFor(() => expect(screen.getByRole("heading", { name: "登录" })).toBeDefined())
    expect(screen.queryByRole("navigation")).toBeNull()
  })

  it("the side panel has one button for a wide window and one for a narrow one, and each says only its own state", async () => {
    const user = userEvent.setup()
    renderLayout(new FakeGateway(fakeUser()), "/jobs")
    const fold = await screen.findByRole("button", { name: "收起导航" })
    const draw = screen.getByRole("button", { name: "展开导航" })
    expect(fold.getAttribute("aria-expanded")).toBe("true")
    expect(draw.getAttribute("aria-expanded")).toBe("false")

    await user.click(fold)

    // Folding for the wide window leaves the narrow window's state as it was.
    expect(fold.getAttribute("aria-expanded")).toBe("false")
    expect(fold.getAttribute("aria-label")).toBe("展开导航")
    expect(draw.getAttribute("aria-expanded")).toBe("false")

    await user.click(draw)

    expect(draw.getAttribute("aria-expanded")).toBe("true")
    expect(fold.getAttribute("aria-expanded")).toBe("false")
  })
})

describe("the Digital Twin in the console's layout", () => {
  it("lists the twin workspace alone in a group of the simulation, before the platform", async () => {
    renderLayout(new FakeGateway(fakeUser()), "/jobs")
    const navigation = await screen.findByRole("navigation", { name: "控制台页面" })

    expect(groupsOf(navigation)).toEqual([
      { label: "仿真", links: ["数字孪生工作区", "星座视图"] },
      { label: "平台", links: ["场景", "试验", "作业", "实测数据", "计算主机", "访问令牌"] },
    ])
  })

  it("lists the administrator's pages in the group of the platform", async () => {
    renderLayout(new FakeGateway(fakeAdmin()), "/jobs")
    const navigation = await screen.findByRole("navigation", { name: "控制台页面" })

    for (const title of EVERY_PAGE) {
      expect(navigation.textContent).toContain(title)
    }
    const groups = groupsOf(navigation)
    expect(groups[groups.length - 1]).toEqual({ label: "平台", links: ["场景", "试验", "作业", "实测数据", "计算主机", "访问令牌", "用户", "审计记录"] })
  })

  it("leads the one entry of the twin to the workspace, and offers no way to the addresses it gathered", async () => {
    renderLayout(new FakeGateway(fakeUser()), "/jobs")
    const navigation = await screen.findByRole("navigation", { name: "控制台页面" })

    // The nine pages are gathered into the workspace: the navigation no longer lists them.
    const twin = CONSOLE_PAGES.filter((page) => page.path.startsWith("/twin"))
    expect(twin.length).toBe(9)
    expect(twin.filter((page) => page.inNavigation).map((page) => page.path)).toEqual(["/twin"])
    const link = navigation.querySelector('a[href="/twin"]')
    expect(link?.textContent).toBe("数字孪生工作区")
    for (const title of ["孪生工作台", "运行回放", "高速异构仿真", "算法引擎对比", "作业链路编排", "运行数据中心", "实时数据接入", "演示实验库"]) {
      expect(navigation.textContent).not.toContain(title)
    }
  })

  it("marks the way to the twin as the way there when a gathered address is open, and the workspace itself when it is", async () => {
    renderLayout(new FakeGateway(fakeUser()), "/twin/pipeline")
    const way = await screen.findByRole("link", { name: "数字孪生工作区" })
    expect(way.getAttribute("aria-current")).toBe("true")
  })

  it.each([
    ["/twin", []],
    ["/twin/workbench", ["孪生工作台"]],
    // A playback address that names no run opens the opening view, which says how to name one.
    ["/twin/playback", []],
    ["/twin/high-speed", ["高速异构仿真"]],
    ["/twin/demos", ["演示实验库"]],
  ] as const)("the bar above %s names the workspace, and the part of it that is open", async (path, parts) => {
    renderLayout(new FakeGateway(fakeUser()), path)
    // The workspace takes the place of the way to the page in the bar: its own name, and the part open.
    const heading = await screen.findByRole("heading", { level: 1, name: "数字孪生工作区" }, { timeout: 8000 })
    expect(theBar().contains(heading)).toBe(true)
    expect(screen.queryByRole("navigation", { name: "所在位置" })).toBeNull()
    expect(Array.from(theBar().querySelectorAll("[data-console-part]")).map((part) => part.textContent)).toEqual(parts.map((part) => `›${part}`))
  })

  it("gives a twin page the whole width of the window, and a management page a readable measure", async () => {
    renderLayout(new FakeGateway(fakeUser()), "/jobs")
    await screen.findByRole("navigation", { name: "控制台页面" })
    const area = screen.getByRole("main").className

    // A management page is as wide as a table and two short blocks beside each other read well — a
    // measure wider than a column of text, and no wider; a twin page inside the same area, and the
    // scenario editor with its canvas, are as wide as the window.
    expect(area).toContain("max-w-[1600px]")
    for (const root of [".twin-workspace", ".scenario-editor"]) {
      expect(area).toContain(`has-[${root}]:max-w-none`)
    }
  })

  it("the shell's root gives the workspace the window's height and hides what goes past it from 760 pixels up, and below that lets the document scroll", async () => {
    renderLayout(new FakeGateway(fakeUser()), "/twin")
    await screen.findByRole("heading", { level: 1, name: "数字孪生工作区" }, { timeout: 8000 })
    // The shell's root: the one box that holds the side panel and the page.
    const root = screen.getByRole("complementary", { name: "控制台" }).parentElement
    if (root === null) {
      throw new Error("the shell has no root around its panel and its page")
    }
    expect(root.contains(screen.getByRole("main"))).toBe(true)
    const classes = Array.from(root.classList)

    // On a wide window the workspace is one screen the height of the window, and nothing of it
    // scrolls but its own parts. Under 760 pixels the scene stands above and the panels below, and
    // the stack is taller than the window: the document must scroll it, so the two rules that
    // would hold the root to the window and clip the rest hold from 760 pixels up alone. The test
    // runner lays nothing out, so the names of the root's rules are what it can prove.
    for (const rule of ["h-svh", "overflow-hidden"]) {
      expect(classes).toContain(`min-[760px]:has-[.twin-workspace]:${rule}`)
      expect(classes).not.toContain(`has-[.twin-workspace]:${rule}`)
    }
    expect(classes).not.toContain("overflow-hidden")
    expect(classes).toContain("min-h-svh")
  })

  it("on paper, the shell leaves out its panel and its bar and gives the page the whole sheet", async () => {
    renderLayout(new FakeGateway(fakeUser()), "/jobs")
    await screen.findByRole("navigation", { name: "控制台页面" })
    const printed = await printRules()

    // Each part of the shell that is not the page is named, and the print rules name it too.
    for (const part of [screen.getByRole("complementary", { name: "控制台" }), topBar()]) {
      const names = Array.from(part.classList).filter((name) => name.startsWith("console-"))
      expect(names.length).toBeGreaterThan(0)
      for (const name of names) {
        expect(printed).toContain(`.${name}`)
      }
    }
    expect(screen.getByRole("main").classList.contains("console-main")).toBe(true)
    expect(printed).toMatch(/\.console-main\s*\{[^}]*max-width:\s*none/)
  })
})

describe("the vocabulary in the bar above the page", () => {
  it("offers the vocabulary there, and a page labels things with the same choice", async () => {
    const user = userEvent.setup()
    renderLayout(new FakeGateway(fakeUser()), "/terminology-probe")
    await screen.findByRole("navigation", { name: "所在位置" })
    const bar = topBar()
    const choice = within(bar).getByLabelText("术语显示风格") as HTMLSelectElement
    const labelled = (): string | null => screen.getByLabelText("a terminal, as the page labels it").textContent

    // The console opens on plain Chinese: a terminal is a 终端 (the record's Q12).
    expect(choice.value).toBe("plain-chinese")
    expect(labelled()).toBe("终端")

    // The platform's own words are kept as the other choice, for whoever reads the console beside the glossary.
    await user.selectOptions(choice, "canonical")
    expect(labelled()).toBe("Terminal Node (终端节点)")

    await user.selectOptions(choice, "high-speed-hetero")
    expect(labelled()).toBe("异构终端")

    // Under no vocabulary is a terminal called a user: the word is kept for the person signed in.
    for (const option of Array.from(choice.options)) {
      await user.selectOptions(choice, option.value)
      expect(labelled()).not.toContain("用户")
      expect(labelled()).not.toMatch(/\buser\b/i)
    }
  })

  it("is offered once on the twin workspace: the bar's, and no other on the page", async () => {
    renderLayout(new FakeGateway(fakeUser()), "/twin")
    await screen.findByRole("heading", { level: 1, name: "数字孪生工作区" })
    const bar = theBar()
    expect(within(bar).getByLabelText("术语显示风格")).toBeDefined()

    // The workspace offers no choice of its own beside the bar's: the choice stands once.
    expect(screen.getAllByLabelText("术语显示风格").filter((field) => !bar.contains(field))).toEqual([])
  })
})
