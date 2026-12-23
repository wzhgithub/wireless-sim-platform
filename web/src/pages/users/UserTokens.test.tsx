import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { FakeGateway, fakeAdmin, fakeUser } from "../../testing/fakeGateway"
import { FakeIdentityGateway } from "../../testing/fakeIdentityGateway"
import type { FakeTokenRecord } from "../../testing/fakeIdentityGateway"
import { SessionProvider } from "../../session/SessionContext"
import { UserTokens } from "./UserTokens"

/** The console's accounts: an administrator, and the researcher whose tokens these are. */
const ADMIN = fakeAdmin()
const RESEARCHER = fakeUser()

/** The researcher's tokens, oldest first: one revoked, one in force. */
const TOKENS: FakeTokenRecord[] = [
  {
    token_id: "tok-1",
    user_id: RESEARCHER.user_id,
    name: "旧的脚本",
    created_at: "2026-12-01T08:00:00Z",
    last_used_at: null,
    revoked_at: "2026-12-15T08:00:00Z",
  },
  {
    token_id: "tok-2",
    user_id: RESEARCHER.user_id,
    name: "命令行",
    created_at: "2026-12-20T08:00:00Z",
    last_used_at: "2026-12-22T08:00:00Z",
    revoked_at: null,
  },
]

function identityWith(tokens: FakeTokenRecord[] = TOKENS): { gateway: FakeGateway; identity: FakeIdentityGateway } {
  const gateway = new FakeGateway(ADMIN)
  const identity = new FakeIdentityGateway(gateway, { users: [ADMIN, RESEARCHER], tokens })
  return { gateway, identity }
}

function renderTokens(identity: FakeIdentityGateway, userId: string): void {
  render(
    <SessionProvider fetch={identity.fetch}>
      <UserTokens userId={userId} />
    </SessionProvider>,
  )
}

/** The panel's token rows, without the confirm rows a 撤销 may have opened. */
function tokenRows(): HTMLTableRowElement[] {
  return Array.from(document.querySelectorAll("tbody tr")).filter(
    (row) => !row.classList.contains("token-confirm-row"),
  ) as HTMLTableRowElement[]
}

describe("the access-token panel of one user", () => {
  it("lists the user's tokens newest first, and offers 撤销 only on the one in force", async () => {
    const { identity } = identityWith()
    renderTokens(identity, RESEARCHER.user_id)
    await waitFor(() => expect(tokenRows()).toHaveLength(2))

    const rows = tokenRows()
    expect(rows[0]?.cells[0]?.textContent).toBe("命令行")
    expect(rows[0]?.cells[3]?.textContent).toBe("生效中")
    expect(rows[0]?.querySelector("button")?.textContent).toBe("撤销")
    expect(rows[1]?.cells[0]?.textContent).toBe("旧的脚本")
    expect(rows[1]?.cells[3]?.textContent).toBe("已撤销")
    expect(rows[1]?.querySelector("button")).toBeNull()
  })

  it("says so when the user holds no token", async () => {
    renderTokens(identityWith([]).identity, RESEARCHER.user_id)
    expect(await screen.findByText("没有访问令牌。")).toBeDefined()
    expect(screen.getByLabelText("令牌名称")).toBeDefined()
  })

  it("creates a token, shows its text once, and the text is gone after the box is closed", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    renderTokens(identity, RESEARCHER.user_id)
    await waitFor(() => expect(tokenRows()).toHaveLength(2))

    await user.type(screen.getByLabelText("令牌名称"), "新的脚本")
    await user.click(screen.getByRole("button", { name: "创建令牌" }))

    const created = await screen.findByRole("heading", { name: "请立即复制此访问令牌" })
    expect(created).toBeDefined()
    expect(screen.getByText("此令牌只显示这一次，关闭后将无法再次查看。")).toBeDefined()
    const box = screen.getByText("此令牌只显示这一次，关闭后将无法再次查看。").closest(".token-reveal")
    expect(box?.textContent).toContain("WSIM_GATEWAY_TOKEN")
    const value = box?.querySelector("code.token-value")?.textContent ?? ""
    expect(value).toMatch(/^wsim-token-/)

    // The new token joined the list, newest first.
    await waitFor(() => expect(tokenRows()[0]?.cells[0]?.textContent).toBe("新的脚本"))
    const sent = identity.requests.find(
      (request) => request.method === "POST" && request.path === `/api/v1/users/${RESEARCHER.user_id}/access-tokens`,
    )
    expect(sent?.body).toEqual({ name: "新的脚本" })

    await user.click(screen.getByRole("button", { name: "关闭" }))
    expect(document.body.textContent).not.toContain(value)
    expect(screen.queryByRole("heading", { name: "请立即复制此访问令牌" })).toBeNull()
  })

  it("asks for a name before it sends anything", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    renderTokens(identity, RESEARCHER.user_id)
    await waitFor(() => expect(screen.getByLabelText("令牌名称")).toBeDefined())

    await user.click(screen.getByRole("button", { name: "创建令牌" }))

    expect(await screen.findByText("请输入令牌名称。")).toBeDefined()
    expect(identity.requests.some((request) => request.method === "POST")).toBe(false)
  })

  it("revokes a token after a confirmation that says what revoking does", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    renderTokens(identity, RESEARCHER.user_id)
    await waitFor(() => expect(tokenRows()).toHaveLength(2))

    await user.click(screen.getByRole("button", { name: "撤销" }))

    expect(screen.getByText("撤销后该令牌立即失效，使用它的命令行请求将被拒绝。")).toBeDefined()

    // Changing one's mind keeps the token.
    await user.click(screen.getByRole("button", { name: "取消" }))
    expect(screen.queryByRole("button", { name: "确认撤销" })).toBeNull()

    await user.click(screen.getByRole("button", { name: "撤销" }))
    await user.click(screen.getByRole("button", { name: "确认撤销" }))

    await waitFor(() => expect(tokenRows()[0]?.cells[3]?.textContent).toBe("已撤销"))
    const sent = identity.requests.find(
      (request) => request.method === "DELETE" && request.path === "/api/v1/access-tokens/tok-2",
    )
    expect(sent).toBeDefined()
    expect(screen.queryByRole("button", { name: "撤销" })).toBeNull()
  })

  it("reports a refused request and recovers through 重试", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    identity.answer("GET", `/api/v1/users/${RESEARCHER.user_id}/access-tokens`, () => ({
      status: 500,
      body: { error_code: "INTERNAL", message: "the store is locked", details: {} },
    }))
    renderTokens(identity, RESEARCHER.user_id)

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("访问令牌加载失败。")
    expect(alert.textContent).toContain("the store is locked")

    identity.answer("GET", `/api/v1/users/${RESEARCHER.user_id}/access-tokens`, () => ({
      status: 200,
      body: TOKENS.slice().reverse(),
    }))
    await user.click(screen.getByRole("button", { name: "重试" }))

    await waitFor(() => expect(tokenRows()).toHaveLength(2))
    expect(screen.queryByRole("alert")).toBeNull()
  })
})
