import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { MemoryRouter } from "react-router-dom"
import { FakeGateway, fakeAdmin, fakeUser } from "./testing/fakeGateway"
import { SessionProvider } from "./session/SessionContext"
import { ConsoleRoutes } from "./App"

function renderConsole(gateway: FakeGateway, initialPath: string): void {
  render(
    <MemoryRouter initialEntries={[initialPath]}>
      <SessionProvider fetch={gateway.fetch}>
        <ConsoleRoutes />
      </SessionProvider>
    </MemoryRouter>,
  )
}

describe("the console's routes", () => {
  it("opens on the Twin Workspace after signing in", async () => {
    renderConsole(new FakeGateway(fakeUser()), "/")
    // The first page is the Digital Twin's workspace (ADR-0014): the scene fills the window, and the
    // bar above it names the place.
    expect(await screen.findByRole("heading", { name: "数字孪生工作区" })).toBeDefined()
    expect(screen.getByRole("complementary", { name: "数字孪生工作区面板" })).toBeDefined()
    expect(screen.getByRole("combobox", { name: "场所" })).toBeDefined()
  })

  it("an unknown address says so and offers the way back", async () => {
    const user = userEvent.setup()
    renderConsole(new FakeGateway(fakeUser()), "/no-such-page")

    expect(await screen.findByText("页面不存在")).toBeDefined()
    expect(screen.getByText("您打开的地址在控制台中不存在。")).toBeDefined()
    // The way back: through the navigation, or straight home.
    expect(screen.getByRole("link", { name: "返回首页" })).toBeDefined()
    expect(screen.getByRole("navigation", { name: "控制台页面" })).toBeDefined()

    await user.click(screen.getByRole("link", { name: "返回首页" }))
    await waitFor(() => expect(screen.getByRole("heading", { name: "数字孪生工作区" })).toBeDefined())
    expect(screen.queryByText("页面不存在")).toBeNull()
  })

  it("an ordinary user who opens an administrator's page sees a plain notice instead of its content", async () => {
    renderConsole(new FakeGateway(fakeUser()), "/users")

    expect(await screen.findByText("此页面只有管理员可以打开。")).toBeDefined()
    expect(screen.queryByText("此页面尚未实现。")).toBeNull()
  })

  it("an administrator opens the administrator's pages", async () => {
    const user = userEvent.setup()
    renderConsole(new FakeGateway(fakeAdmin()), "/users")
    // The 用户 page is real now: its create form opens an account.
    expect(await screen.findByRole("heading", { name: "用户" })).toBeDefined()
    expect(screen.getByRole("button", { name: "创建用户" })).toBeDefined()

    await user.click(screen.getByRole("link", { name: "审计记录" }))
    await waitFor(() => expect(screen.getByRole("heading", { name: "审计记录" })).toBeDefined())
  })

  it("a visitor nobody can name sees the sign-in form on any address", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.currentUser = null
    renderConsole(gateway, "/jobs")

    expect(await screen.findByRole("heading", { name: "登录" })).toBeDefined()
    expect(screen.queryByRole("navigation")).toBeNull()
  })
})
