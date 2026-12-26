import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { MemoryRouter } from "react-router-dom"
import { FakeGateway, fakeAdmin, fakeUser } from "../../testing/fakeGateway"
import { FakeIdentityGateway } from "../../testing/fakeIdentityGateway"
import type { FakeTokenRecord } from "../../testing/fakeIdentityGateway"
import { SessionProvider } from "../../session/SessionContext"
import { ConsoleRoutes } from "../../App"
import { AccessTokensPage } from "./AccessTokensPage"

const ADMIN = fakeAdmin()
const RESEARCHER = fakeUser()

const TOKENS: FakeTokenRecord[] = [
  {
    token_id: "tok-1",
    user_id: RESEARCHER.user_id,
    name: "命令行",
    created_at: "2026-12-20T08:00:00Z",
    last_used_at: null,
    revoked_at: null,
  },
  {
    token_id: "tok-9",
    user_id: ADMIN.user_id,
    name: "管理员自己的",
    created_at: "2026-12-21T08:00:00Z",
    last_used_at: null,
    revoked_at: null,
  },
]

function identityWith(signedIn: typeof ADMIN | typeof RESEARCHER = RESEARCHER): {
  gateway: FakeGateway
  identity: FakeIdentityGateway
} {
  const gateway = new FakeGateway(signedIn)
  const identity = new FakeIdentityGateway(gateway, { users: [ADMIN, RESEARCHER], tokens: TOKENS })
  return { gateway, identity }
}

/** The console as it really opens the page: through the registry's own routes. */
function renderThroughRoutes(identity: FakeIdentityGateway): void {
  render(
    <MemoryRouter initialEntries={["/access-tokens"]}>
      <SessionProvider fetch={identity.fetch}>
        <ConsoleRoutes />
      </SessionProvider>
    </MemoryRouter>,
  )
}

function renderPage(identity: FakeIdentityGateway): void {
  render(
    <SessionProvider fetch={identity.fetch}>
      <AccessTokensPage />
    </SessionProvider>,
  )
}

describe("the access-tokens page", () => {
  it("is in the console's navigation and opens for an ordinary user", async () => {
    renderThroughRoutes(identityWith().identity)

    const navigation = await screen.findByRole("navigation", { name: "控制台页面" })
    expect(navigation.textContent).toContain("访问令牌")
    expect(await screen.findByRole("heading", { name: "访问令牌" })).toBeDefined()
    expect(await screen.findByText("命令行")).toBeDefined()
    // The user list of the 用户 page stays out: this page manages one's own tokens alone.
    expect(screen.queryByRole("button", { name: "创建用户" })).toBeNull()
    expect(screen.queryByText("admin")).toBeNull()
  })

  it("manages only the signed-in user's own tokens", async () => {
    const { identity } = identityWith()
    renderPage(identity)

    await waitFor(() => expect(screen.getByText("命令行")).toBeDefined())
    expect(screen.queryByText("管理员自己的")).toBeNull()
    // Everything the page asked named the user's own id.
    for (const request of identity.requests) {
      expect(request.path).toContain(`/api/v1/users/${RESEARCHER.user_id}/access-tokens`)
    }
  })

  it("creates a token of its own user and revokes it", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    renderPage(identity)
    await waitFor(() => expect(screen.getByText("命令行")).toBeDefined())

    await user.type(screen.getByLabelText("令牌名称"), "过夜脚本")
    await user.click(screen.getByRole("button", { name: "创建令牌" }))

    const box = await screen.findByText("此令牌只显示这一次，关闭后将无法再次查看。")
    const value = box.closest(".token-reveal")?.querySelector("code.token-value")?.textContent ?? ""
    expect(value).toMatch(/^wsim-token-/)
    const created = identity.requests.find(
      (request) => request.method === "POST" && request.path === `/api/v1/users/${RESEARCHER.user_id}/access-tokens`,
    )
    expect(created?.body).toEqual({ name: "过夜脚本" })
    await user.click(screen.getByRole("button", { name: "关闭" }))
    expect(document.body.textContent).not.toContain(value)

    // Revoke the seeded token: its row is the one named 命令行.
    const row = Array.from(document.querySelectorAll("tbody tr")).find(
      (candidate) => (candidate as HTMLTableRowElement).cells[0]?.textContent === "命令行",
    )
    await user.click(row?.querySelector("button") as HTMLButtonElement)
    await user.click(screen.getByRole("button", { name: "确认撤销" }))

    await waitFor(() => expect(screen.getAllByText("已撤销").length).toBeGreaterThanOrEqual(1))
    const revoked = identity.requests.find(
      (request) => request.method === "DELETE" && request.path === "/api/v1/access-tokens/tok-1",
    )
    expect(revoked).toBeDefined()
  })
})

describe("the access-tokens page's layout", () => {
  it("leads with the list of tokens, and sets the offer that creates one beside it on a wide window", async () => {
    renderPage(identityWith().identity)

    const table = await screen.findByRole("table", { name: "访问令牌" })
    const form = screen.getByLabelText("令牌名称").closest("form")!
    // The list comes first…
    expect(table.compareDocumentPosition(form) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // …and stands beside the offer: the two are the columns of one row, the list the wider one.
    const offer = form.closest("section")!
    expect(offer.previousElementSibling?.contains(table) ?? false).toBe(true)
    expect(offer.parentElement!.className).toContain("xl:grid-cols-[minmax(0,1fr)_")
  })
})
