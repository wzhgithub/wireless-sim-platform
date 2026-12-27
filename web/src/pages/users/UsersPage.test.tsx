import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import type { ReactElement } from "react"
import type { SignedInUser } from "../../api/gatewayClient"
import { FakeGateway, fakeAdmin, fakeUser } from "../../testing/fakeGateway"
import { FakeIdentityGateway } from "../../testing/fakeIdentityGateway"
import type { FakeTokenRecord } from "../../testing/fakeIdentityGateway"
import { stylesheetRule } from "../../testing/stylesheet"
import { SessionProvider } from "../../session/SessionContext"
import { ConsoleLayout } from "../../layout/ConsoleLayout"
import { SignInPage } from "../SignInPage"
import { UsersPage } from "./UsersPage"

const ADMIN = fakeAdmin()
const RESEARCHER = fakeUser()
const IDLE = fakeUser({ user_id: "usr-idle", username: "idle", is_active: false })

/** A token of the researcher's, so a test can watch a reset or a deactivation revoke it. */
const RESEARCHER_TOKEN: FakeTokenRecord = {
  token_id: "tok-1",
  user_id: RESEARCHER.user_id,
  name: "命令行",
  created_at: "2026-12-20T08:00:00Z",
  last_used_at: null,
  revoked_at: null,
}

function identityWith(users = [ADMIN, RESEARCHER, IDLE], tokens: FakeTokenRecord[] = []): {
  gateway: FakeGateway
  identity: FakeIdentityGateway
} {
  const gateway = new FakeGateway(ADMIN)
  const identity = new FakeIdentityGateway(gateway, { users, tokens })
  return { gateway, identity }
}

function renderUsers(identity: FakeIdentityGateway, element: ReactElement = <UsersPage />): void {
  render(
    <MemoryRouter initialEntries={["/users"]}>
      <SessionProvider fetch={identity.fetch}>
        <Routes>
          <Route path="/login" element={<SignInPage />} />
          <Route element={<ConsoleLayout />}>
            <Route path="/users" element={element} />
          </Route>
        </Routes>
      </SessionProvider>
    </MemoryRouter>,
  )
}

/** The table row of one user, without the panel rows an open action may add. */
function rowOf(username: string): HTMLTableRowElement {
  const row = Array.from(document.querySelectorAll("tbody tr")).find(
    (candidate) =>
      !(candidate as HTMLTableRowElement).classList.contains("user-panel-row") &&
      (candidate as HTMLTableRowElement).cells[0]?.textContent === username,
  )
  if (row === undefined) {
    throw new Error(`no row for ${username}`)
  }
  return row as HTMLTableRowElement
}

/** The panel of the action the tester just opened, if one is open. */
function openPanel(): Element {
  const panel = document.querySelector(".user-panel")
  if (panel === null) {
    throw new Error("no panel is open")
  }
  return panel
}

describe("the users page", () => {
  it("lists every account with its role, its state and its creation time", async () => {
    renderUsers(identityWith().identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())
    await waitFor(() => expect(rowOf("idle").cells[2]?.textContent).toBe("停用"))

    expect(rowOf("admin").cells[1]?.textContent).toBe("是")
    expect(rowOf("admin").cells[2]?.textContent).toBe("启用")
    expect(rowOf("researcher").cells[1]?.textContent).toBe("否")
    expect(rowOf("researcher").cells[2]?.textContent).toBe("启用")
    expect(rowOf("researcher").cells[3]?.textContent).not.toBe("")
  })

  it("sets the form's main action at its foot, on the right", async () => {
    renderUsers(identityWith().identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())

    const submit = screen.getByRole("button", { name: "创建用户" })
    expect(submit.parentElement?.className.split(" ")).toEqual(expect.arrayContaining(["justify-end"]))
  })

  it("lets a row's actions fold onto a second line where the row has no room for them on one, so none is pushed out of view", async () => {
    renderUsers(identityWith().identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())

    // The four quiet actions sit in one row of their cell, and that row folds when the cell is
    // narrower than they are together — on a window of 720px it kept them on one line, and the
    // table grew wider than its panel with the last of them out of view.
    const cell = rowOf("admin").cells[4]!
    expect(cell.className.split(" ")).toContain("user-actions")
    const rule = await stylesheetRule("src/pages/users/users.css", ".user-actions")
    expect(rule).toMatch(/flex-wrap:\s*wrap/)
    expect(rule).not.toMatch(/nowrap/)
    // The three short columns beside the name are only as wide as the value they hold, and below a
    // wide window a creation time breaks after its date: together they leave the actions most of
    // the room a row has.
    for (const label of ["管理员", "状态", "创建时间"]) {
      expect(screen.getByRole("columnheader", { name: label }).className.split(" "), label).toContain("w-px")
    }
    expect(await stylesheetRule("src/pages/users/users.css", ".user-created", "(max-width: 47.99rem)")).toMatch(/white-space:\s*normal/)
  })

  it("creates a user and shows them in the table", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    renderUsers(identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())

    await user.type(screen.getByLabelText("用户名"), "newcomer")
    await user.type(screen.getByLabelText("口令"), "password-123")
    await user.type(screen.getByLabelText("确认口令"), "password-123")
    await user.click(screen.getByRole("button", { name: "创建用户" }))

    expect(await screen.findByText("已创建用户 newcomer。")).toBeDefined()
    await waitFor(() => expect(rowOf("newcomer")).toBeDefined())
    const sent = identity.requests.find((request) => request.method === "POST" && request.path === "/api/v1/users")
    expect(sent?.body).toEqual({ username: "newcomer", password: "password-123", is_admin: false })
  })

  it("creates an administrator when the form says so", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    renderUsers(identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())

    await user.type(screen.getByLabelText("用户名"), "boss")
    await user.type(screen.getByLabelText("口令"), "password-123")
    await user.type(screen.getByLabelText("确认口令"), "password-123")
    await user.click(screen.getByLabelText("设为管理员"))
    await user.click(screen.getByRole("button", { name: "创建用户" }))

    await waitFor(() => expect(rowOf("boss").cells[1]?.textContent).toBe("是"))
    const sent = identity.requests.find((request) => request.method === "POST" && request.path === "/api/v1/users")
    expect(sent?.body).toEqual({ username: "boss", password: "password-123", is_admin: true })
  })

  it("refuses a mismatched or a short password before it asks the gateway", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    renderUsers(identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())

    await user.type(screen.getByLabelText("用户名"), "someone")
    await user.type(screen.getByLabelText("口令"), "password-123")
    await user.type(screen.getByLabelText("确认口令"), "different-pass")
    await user.click(screen.getByRole("button", { name: "创建用户" }))

    expect(await screen.findByText("两次输入的口令不一致。")).toBeDefined()

    await user.clear(screen.getByLabelText("口令"))
    await user.type(screen.getByLabelText("口令"), "short")
    await user.clear(screen.getByLabelText("确认口令"))
    await user.type(screen.getByLabelText("确认口令"), "short")
    await user.click(screen.getByRole("button", { name: "创建用户" }))

    expect(await screen.findByText("口令至少需要 8 个字符。")).toBeDefined()
    expect(identity.requests.some((request) => request.method === "POST" && request.path === "/api/v1/users")).toBe(
      false,
    )
  })

  it("shows the gateway's refusal for a name that already exists", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    renderUsers(identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())

    await user.type(screen.getByLabelText("用户名"), "researcher")
    await user.type(screen.getByLabelText("口令"), "password-123")
    await user.type(screen.getByLabelText("确认口令"), "password-123")
    await user.click(screen.getByRole("button", { name: "创建用户" }))

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("该用户名已存在。")
    expect(rowOf("researcher").cells[0]?.textContent).toBe("researcher")
  })

  it("shows the gateway's refusal for a password it deems too short", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    identity.answer("POST", "/api/v1/users", () => ({
      status: 400,
      body: {
        error_code: "SCHEMA_VALIDATION_ERROR",
        message: "a password must be at least 8 characters long",
        details: { reason: "password_too_short", minimum: 8 },
      },
    }))
    renderUsers(identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())

    await user.type(screen.getByLabelText("用户名"), "someone")
    await user.type(screen.getByLabelText("口令"), "password-123")
    await user.type(screen.getByLabelText("确认口令"), "password-123")
    await user.click(screen.getByRole("button", { name: "创建用户" }))

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("口令至少需要 8 个字符。")
    expect(alert.textContent).toContain("at least 8 characters long")
  })

  it("resets a password after a confirmation that says what else happens, and revokes the tokens", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith([ADMIN, RESEARCHER, IDLE], [RESEARCHER_TOKEN])
    renderUsers(identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())

    const buttonsOf = (): HTMLButtonElement[] =>
      Array.from(rowOf("researcher").querySelectorAll("button")) as HTMLButtonElement[]
    await user.click(buttonsOf().find((button) => button.textContent === "重置口令")!)

    const panel = openPanel()
    expect(panel.textContent).toContain("重置口令会结束该用户的所有会话，并撤销其所有访问令牌。")

    await user.type(screen.getByLabelText("新口令"), "password-123")
    await user.click(screen.getByRole("button", { name: "确认重置" }))

    expect(await screen.findByText("已重置 researcher 的口令。")).toBeDefined()
    const sent = identity.requests.find(
      (request) => request.method === "PATCH" && request.path === `/api/v1/users/${RESEARCHER.user_id}`,
    )
    expect(sent?.body).toEqual({ password: "password-123" })

    // The side effect is real: the user's token no longer works.
    await user.click(buttonsOf().find((button) => button.textContent === "访问令牌")!)
    await waitFor(() => expect(screen.getByText("命令行")).toBeDefined())
    await waitFor(() => expect(screen.getByText("已撤销")).toBeDefined())
  })

  it("deactivates a user after a confirmation that says what else happens, and reactivates them", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith([ADMIN, RESEARCHER, IDLE], [RESEARCHER_TOKEN])
    renderUsers(identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())

    const buttonsOf = (): HTMLButtonElement[] =>
      Array.from(rowOf("researcher").querySelectorAll("button")) as HTMLButtonElement[]
    const deactivate = buttonsOf().find((button) => button.textContent === "停用")!
    await user.click(deactivate)

    expect(openPanel().textContent).toContain("停用后该用户将无法登录，其所有会话将被结束、访问令牌将被撤销。")
    await user.click(screen.getByRole("button", { name: "确认停用" }))

    await waitFor(() => expect(rowOf("researcher").cells[2]?.textContent).toBe("停用"))
    const sent = identity.requests.find(
      (request) => request.method === "PATCH" && request.path === `/api/v1/users/${RESEARCHER.user_id}`,
    )
    expect(sent?.body).toEqual({ is_active: false })

    await user.click(buttonsOf().find((button) => button.textContent === "启用")!)
    await user.click(screen.getByRole("button", { name: "确认启用" }))

    await waitFor(() => expect(rowOf("researcher").cells[2]?.textContent).toBe("启用"))
  })

  it("shows the gateway's refusal when an administrator tries to deactivate their own account", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    renderUsers(identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())

    const buttons = Array.from(rowOf("admin").querySelectorAll("button")) as HTMLButtonElement[]
    await user.click(buttons.find((button) => button.textContent === "停用")!)
    await user.click(screen.getByRole("button", { name: "确认停用" }))

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("无法停用自己的账号")
    expect(rowOf("admin").cells[2]?.textContent).toBe("启用")
    // The gateway was asked once and refused; the page did not try again.
    const sent = identity.requests.filter(
      (request) => request.method === "PATCH" && request.path === `/api/v1/users/${ADMIN.user_id}`,
    )
    expect(sent).toHaveLength(1)
  })

  it("deactivates another administrator after a confirmation", async () => {
    const user = userEvent.setup()
    const other: SignedInUser = { ...RESEARCHER, user_id: "usr-second-admin", username: "second-admin", is_admin: true }
    const { identity } = identityWith([ADMIN, other, RESEARCHER])
    renderUsers(identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())

    const buttons = Array.from(rowOf("second-admin").querySelectorAll("button")) as HTMLButtonElement[]
    await user.click(buttons.find((button) => button.textContent === "停用")!)
    await user.click(screen.getByRole("button", { name: "确认停用" }))

    await waitFor(() => expect(rowOf("second-admin").cells[2]?.textContent).toBe("停用"))
    expect(rowOf("admin").cells[2]?.textContent).toBe("启用") // the administrator who did it
  })

  it("grants and revokes the administrator role after a confirmation", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    renderUsers(identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())

    const buttonsOf = (): HTMLButtonElement[] =>
      Array.from(rowOf("researcher").querySelectorAll("button")) as HTMLButtonElement[]
    await user.click(buttonsOf().find((button) => button.textContent === "设为管理员")!)

    expect(openPanel().textContent).toContain("将授予该用户管理员权限，其将可以管理用户并查看审计记录。")
    await user.click(screen.getByRole("button", { name: "确认授予" }))

    await waitFor(() => expect(rowOf("researcher").cells[1]?.textContent).toBe("是"))
    const granted = identity.requests.find(
      (request) => request.method === "PATCH" && request.path === `/api/v1/users/${RESEARCHER.user_id}`,
    )
    expect(granted?.body).toEqual({ is_admin: true })

    await user.click(buttonsOf().find((button) => button.textContent === "撤销管理员")!)
    expect(openPanel().textContent).toContain("撤销后该用户将不再是管理员，无法再打开管理员页面。")
    await user.click(screen.getByRole("button", { name: "确认撤销" }))

    await waitFor(() => expect(rowOf("researcher").cells[1]?.textContent).toBe("否"))
  })

  it("shows the gateway's refusal when an administrator tries to revoke their own role", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    renderUsers(identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())

    const buttons = Array.from(rowOf("admin").querySelectorAll("button")) as HTMLButtonElement[]
    await user.click(buttons.find((button) => button.textContent === "撤销管理员")!)
    await user.click(screen.getByRole("button", { name: "确认撤销" }))

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("无法撤销自己的管理员权限")
    expect(rowOf("admin").cells[1]?.textContent).toBe("是")
    const sent = identity.requests.filter(
      (request) => request.method === "PATCH" && request.path === `/api/v1/users/${ADMIN.user_id}`,
    )
    expect(sent).toHaveLength(1)
  })

  it("asks for a new password of eight characters or more before it resets", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    renderUsers(identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())

    await user.click(rowOf("researcher").querySelector("button")! as HTMLButtonElement)
    await user.type(screen.getByLabelText("新口令"), "short")
    await user.click(screen.getByRole("button", { name: "确认重置" }))

    expect(await screen.findByText("口令至少需要 8 个字符。")).toBeDefined()
    expect(identity.requests.some((request) => request.method === "PATCH")).toBe(false)
  })

  it("reports a refused listing and recovers through 重试", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    identity.answer("GET", "/api/v1/users", () => ({
      status: 500,
      body: { error_code: "INTERNAL", message: "the store is locked", details: {} },
    }))
    renderUsers(identity)

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("用户名单加载失败。")
    expect(alert.textContent).toContain("the store is locked")

    identity.answer("GET", "/api/v1/users", () => ({
      status: 200,
      body: [ADMIN, RESEARCHER, IDLE],
    }))
    await user.click(screen.getByRole("button", { name: "重试" }))

    await waitFor(() => expect(rowOf("researcher")).toBeDefined())
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("when the gateway cannot be reached, the console says so and offers to try again", async () => {
    const user = userEvent.setup()
    const { gateway, identity } = identityWith()
    renderUsers(identity)
    await waitFor(() => expect(rowOf("admin")).toBeDefined())

    gateway.goDown()
    await user.type(screen.getByLabelText("用户名"), "newcomer")
    await user.type(screen.getByLabelText("口令"), "password-123")
    await user.type(screen.getByLabelText("确认口令"), "password-123")
    await user.click(screen.getByRole("button", { name: "创建用户" }))

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toBe("无法连接网关，请检查网络后重试。")
    expect(screen.queryByRole("navigation")).toBeNull()
  })
})
