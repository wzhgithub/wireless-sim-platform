import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import { FakeGateway, fakeUser } from "../testing/fakeGateway"
import { CONSOLE_HOME_PATH, CONSOLE_PAGES } from "./registry"
import { SessionProvider } from "../session/SessionContext"
import { SignInPage } from "./SignInPage"

function renderSignIn(gateway: FakeGateway): void {
  render(
    <MemoryRouter initialEntries={["/login"]}>
      <SessionProvider fetch={gateway.fetch}>
        <Routes>
          <Route path="/login" element={<SignInPage />} />
          {/* Where a signed-in user goes: the console's real first page. */}
          <Route path={CONSOLE_HOME_PATH} element={CONSOLE_PAGES[0]!.element} />
        </Routes>
      </SessionProvider>
    </MemoryRouter>,
  )
}

async function submitForm(user: ReturnType<typeof userEvent.setup>): Promise<void> {
  await user.type(screen.getByLabelText("用户名"), "researcher")
  await user.type(screen.getByLabelText("口令"), "password-123")
  await user.click(screen.getByRole("button", { name: "登录" }))
}

describe("the sign-in page", () => {
  it("labels the username and the password fields", () => {
    renderSignIn(new FakeGateway(fakeUser()))
    expect(screen.getByLabelText("用户名")).toBeDefined()
    const password = screen.getByLabelText("口令")
    expect((password as HTMLInputElement).type).toBe("password")
    expect(screen.getByRole("button", { name: "登录" })).toBeDefined()
  })

  it("offers its one action at the height of every other button of the console", () => {
    renderSignIn(new FakeGateway(fakeUser()))
    // A simulated browser lays nothing out, so the class is what is read: the button's own size,
    // and not a larger one that only this page asks for.
    const classes = screen.getByRole("button", { name: "登录" }).className.split(" ")
    expect(classes).toContain("h-[38px]")
  })

  it("signs in and lands on the console's first page", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    gateway.currentUser = null
    renderSignIn(gateway)

    await submitForm(user)

    // The console's first page is the Twin Workspace (ADR-0014): its one heading of the first level names it.
    await waitFor(() => expect(screen.getByRole("heading", { level: 1, name: "数字孪生工作区" })).toBeDefined())
    expect(screen.queryByLabelText("用户名")).toBeNull()
    expect(gateway.requests.some((request) => request.path === "/api/v1/auth/sign-in")).toBe(true)
  })

  it("reports a refused sign-in in one sentence that does not say which one was wrong", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    gateway.currentUser = null
    gateway.refuseSignIn()
    renderSignIn(gateway)

    await submitForm(user)

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toBe("用户名或口令不正确。")
    // The gateway's own refusal message never reaches the user.
    expect(document.body.textContent).not.toContain("sign-in failed")
    // The form is still there.
    expect(screen.getByLabelText("用户名")).toBeDefined()
  })

  it("reports a gateway that cannot be reached, distinct from a refusal", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    gateway.goDown()
    renderSignIn(gateway)

    await submitForm(user)

    expect((await screen.findByRole("alert")).textContent).toBe("无法连接网关，请检查网络后重试。")
    expect(screen.queryByText("用户名或口令不正确。")).toBeNull()
  })

  it("reports a gateway that answered but failed, distinct from a refusal", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    gateway.currentUser = null
    gateway.answer("POST", "/api/v1/auth/sign-in", () => ({
      status: 500,
      body: { error_code: "INTERNAL", message: "the gateway broke", details: {} },
    }))
    renderSignIn(gateway)

    await submitForm(user)

    expect((await screen.findByRole("alert")).textContent).toBe("登录失败，请稍后重试。")
    expect(screen.queryByText("用户名或口令不正确。")).toBeNull()
  })

  it("cannot be sent twice: the sign-in request goes out once", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    gateway.currentUser = null
    gateway.latencyMs = 500
    renderSignIn(gateway)

    await user.type(screen.getByLabelText("用户名"), "researcher")
    await user.type(screen.getByLabelText("口令"), "password-123")
    const submit = screen.getByRole("button", { name: "登录" })
    await user.click(submit)

    // While the request is away, the form shows it and cannot be sent again.
    const sending = screen.getByRole("button", { name: "正在登录…" })
    expect(sending.hasAttribute("disabled")).toBe(true)
    await user.click(sending)

    // The console's first page is the Twin Workspace (ADR-0014): its one heading of the first level names it.
    await waitFor(() => expect(screen.getByRole("heading", { level: 1, name: "数字孪生工作区" })).toBeDefined())
    const signIns = gateway.requests.filter((request) => request.path === "/api/v1/auth/sign-in")
    expect(signIns).toHaveLength(1)
  })

  it("does not ask a signed-in user to sign in again", async () => {
    const gateway = new FakeGateway(fakeUser())
    renderSignIn(gateway)
    // The console's first page is the Twin Workspace (ADR-0014): its one heading of the first level names it.
    await waitFor(() => expect(screen.getByRole("heading", { level: 1, name: "数字孪生工作区" })).toBeDefined())
  })
})
