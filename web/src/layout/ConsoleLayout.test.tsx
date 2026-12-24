import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import type { ReactElement } from "react"
import { FakeGateway, fakeAdmin, fakeUser } from "../testing/fakeGateway"
import { CONSOLE_PAGES } from "../pages/registry"
import { SignInPage } from "../pages/SignInPage"
import { SessionProvider, useGatewayClient } from "../session/SessionContext"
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
          </Route>
        </Routes>
      </SessionProvider>
    </MemoryRouter>,
  )
}

const EVERY_PAGE = ["场景", "试验", "作业", "实测数据", "计算主机", "审计记录", "用户"]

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
