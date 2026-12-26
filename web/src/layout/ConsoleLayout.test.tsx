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

/** The Digital Twin's overview and its pages, in the order the side panel lists them. */
const TWIN_PAGES = ["数字孪生", "孪生工作台", "运行回放", "高速异构仿真", "算法引擎对比", "作业链路编排", "运行数据中心", "实时数据接入", "演示实验库"]

const EVERY_PAGE = ["场景", "试验", "作业", "实测数据", "计算主机", "审计记录", "用户", ...TWIN_PAGES]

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

    for (const title of ["场景", "试验", "作业", "实测数据", "计算主机"]) {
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
  it("lists the twin and its pages in a group of their own, after the workspace and the platform", async () => {
    renderLayout(new FakeGateway(fakeUser()), "/jobs")
    const navigation = await screen.findByRole("navigation", { name: "控制台页面" })

    expect(groupsOf(navigation)).toEqual([
      { label: "工作区", links: ["场景", "试验", "作业"] },
      { label: "平台", links: ["实测数据", "计算主机", "访问令牌"] },
      { label: "数字孪生", links: TWIN_PAGES },
    ])
  })

  it("lists the administrator's group after it", async () => {
    renderLayout(new FakeGateway(fakeAdmin()), "/jobs")
    const navigation = await screen.findByRole("navigation", { name: "控制台页面" })

    for (const title of EVERY_PAGE) {
      expect(navigation.textContent).toContain(title)
    }
    const groups = groupsOf(navigation)
    expect(groups[groups.length - 1]).toEqual({ label: "管理", links: ["用户", "审计记录"] })
  })

  it("leads each entry of the group to the route the registry mounts its page at", async () => {
    renderLayout(new FakeGateway(fakeUser()), "/jobs")
    const navigation = await screen.findByRole("navigation", { name: "控制台页面" })

    const twin = CONSOLE_PAGES.filter((page) => page.path.startsWith("/twin"))
    expect(twin.length).toBe(TWIN_PAGES.length)
    for (const page of twin) {
      const link = navigation.querySelector(`a[href="${page.path}"]`)
      expect(link?.textContent).toBe(page.title)
    }
  })

  it("marks the twin page the user is on, and the twin itself as the way there", async () => {
    renderLayout(new FakeGateway(fakeUser()), "/twin/pipeline")
    const page = await screen.findByRole("link", { name: "作业链路编排" })
    expect(page.getAttribute("aria-current")).toBe("page")
    // The twin's overview is where the way leads through; it is not the page on screen.
    expect(screen.getByRole("link", { name: "数字孪生" }).getAttribute("aria-current")).toBe("true")
    expect(screen.getByRole("link", { name: "孪生工作台" }).getAttribute("aria-current")).toBeNull()
  })

  it.each([
    ["/twin", ["数字孪生"]],
    ["/twin/workbench", ["数字孪生", "孪生工作台"]],
    ["/twin/playback", ["数字孪生", "运行回放"]],
    ["/twin/high-speed", ["数字孪生", "高速异构仿真"]],
    ["/twin/demos", ["数字孪生", "演示实验库"]],
  ] as const)("the way to %s reads %j", async (path, names) => {
    renderLayout(new FakeGateway(fakeUser()), path)
    const way = await screen.findByRole("navigation", { name: "所在位置" })

    expect(Array.from(way.children).map((step) => step.lastElementChild?.textContent)).toEqual(names)
  })

  it("gives a twin page the whole width of the window, and a management page a readable measure", async () => {
    renderLayout(new FakeGateway(fakeUser()), "/jobs")
    await screen.findByRole("navigation", { name: "控制台页面" })
    const area = screen.getByRole("main").className

    // A management page is as wide as a table and two short blocks beside each other read well — a
    // measure wider than a column of text, and no wider; a twin page inside the same area, and the
    // scenario editor with its canvas, are as wide as the window.
    expect(area).toContain("max-w-[1600px]")
    for (const root of [".twin-page", ".subpage", ".scenario-editor"]) {
      expect(area).toContain(`has-[${root}]:max-w-none`)
    }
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

    // The console opens on the platform's own words.
    expect(choice.value).toBe("canonical")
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

  it("is one choice with the one a twin page offers", async () => {
    const user = userEvent.setup()
    renderLayout(new FakeGateway(fakeUser()), "/twin")
    await screen.findByRole("navigation", { name: "所在位置" })
    const bar = topBar()
    const inBar = within(bar).getByLabelText("术语显示风格") as HTMLSelectElement
    const onPage = screen
      .getAllByLabelText("术语显示风格")
      .filter((field) => !bar.contains(field)) as HTMLSelectElement[]
    expect(onPage.length).toBe(1)

    await user.selectOptions(onPage[0]!, "lab-workbench")
    expect(inBar.value).toBe("lab-workbench")

    await user.selectOptions(inBar, "canonical")
    expect(onPage[0]!.value).toBe("canonical")
  })
})
