import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import type { ReactElement } from "react"
import { FakeGateway, fakeAdmin, fakeUser } from "../../testing/fakeGateway"
import { FakeIdentityGateway } from "../../testing/fakeIdentityGateway"
import type { FakeAuditRecord } from "../../testing/fakeIdentityGateway"
import { SessionProvider } from "../../session/SessionContext"
import { ConsoleLayout } from "../../layout/ConsoleLayout"
import { SignInPage } from "../SignInPage"
import { Card } from "../../ui/kit"
import { AuditPage } from "./AuditPage"
import { formatTimestamp } from "./timeFormat"

/** The console's accounts: an administrator looking at the records, and a researcher. */
const ADMIN = fakeAdmin()
const RESEARCHER = fakeUser()

/** Audit records in insertion order — oldest first, as the store appends them. */
const RECORDS: FakeAuditRecord[] = [
  {
    record_id: 1,
    occurred_at: "2026-12-20T08:00:00Z",
    user_id: ADMIN.user_id,
    action: "bootstrap_administrator",
    outcome: "success",
    detail: { username: "admin", assigned_jobs: 3 },
  },
  {
    record_id: 2,
    occurred_at: "2026-12-21T09:30:00Z",
    user_id: ADMIN.user_id,
    action: "create_user",
    outcome: "success",
    detail: { user_id: RESEARCHER.user_id, username: "researcher", is_admin: false },
  },
  {
    record_id: 3,
    occurred_at: "2026-12-22T10:15:00Z",
    user_id: RESEARCHER.user_id,
    action: "sign_in",
    outcome: "success",
    detail: { username: "researcher" },
  },
  {
    record_id: 4,
    occurred_at: "2026-12-22T11:00:00Z",
    user_id: null,
    action: "sign_in",
    outcome: "failure",
    detail: { username: "ghost", reason: "unknown_username" },
  },
  {
    record_id: 5,
    occurred_at: "2026-12-23T08:05:00Z",
    user_id: RESEARCHER.user_id,
    action: "submit_job",
    outcome: "success",
    detail: { job_id: "job-1" },
  },
]

function identityWith(
  records: FakeAuditRecord[] = RECORDS,
): { gateway: FakeGateway; identity: FakeIdentityGateway } {
  const gateway = new FakeGateway(ADMIN)
  const identity = new FakeIdentityGateway(gateway, { users: [ADMIN, RESEARCHER], audit: records })
  return { gateway, identity }
}

function renderAudit(identity: FakeIdentityGateway, element: ReactElement = <AuditPage />): void {
  render(
    <MemoryRouter initialEntries={["/audit"]}>
      <SessionProvider fetch={identity.fetch}>
        <Routes>
          <Route path="/login" element={<SignInPage />} />
          <Route element={<ConsoleLayout />}>
            <Route path="/audit" element={element} />
          </Route>
        </Routes>
      </SessionProvider>
    </MemoryRouter>,
  )
}

/** The table's record rows, without the detail rows a record may have opened. */
function recordRows(): HTMLTableRowElement[] {
  return Array.from(document.querySelectorAll("tbody tr")).filter(
    (row) => !row.classList.contains("audit-detail-row"),
  ) as HTMLTableRowElement[]
}

describe("the audit page", () => {
  it("lists the records newest first, with Chinese names for the action and the outcome", async () => {
    renderAudit(identityWith().identity)
    await waitFor(() => expect(recordRows()).toHaveLength(5))

    const rows = recordRows()
    expect(rows.map((row) => row.cells[2]?.textContent)).toEqual([
      "提交作业",
      "登录",
      "登录",
      "创建用户",
      "创建首个管理员",
    ])
    expect(rows.map((row) => row.cells[3]?.textContent)).toEqual(["成功", "失败", "成功", "成功", "成功"])
    // The newest record is the first row, and its time is its own.
    expect(rows[0]?.cells[0]?.textContent).toBe(formatTimestamp("2026-12-23T08:05:00Z"))
  })

  it("names the operator: a known user by username, a record without one as 未知操作人", async () => {
    renderAudit(identityWith().identity)
    await waitFor(() => expect(recordRows()).toHaveLength(5))

    const rows = recordRows()
    expect(rows[0]?.cells[1]?.textContent).toBe("researcher")
    expect(rows[1]?.cells[1]?.textContent).toBe("未知操作人")
    expect(rows[2]?.cells[1]?.textContent).toBe("researcher")
    expect(rows[3]?.cells[1]?.textContent).toBe("admin")
  })

  it("shows a record's detail when it is opened, and hides it when it is closed", async () => {
    const user = userEvent.setup()
    renderAudit(identityWith().identity)
    await waitFor(() => expect(recordRows()).toHaveLength(5))

    const view = screen.getAllByRole("button", { name: "查看" })[0]!
    expect(view.getAttribute("aria-expanded")).toBe("false")
    await user.click(view)

    const detail = document.querySelector(".audit-detail")
    expect(detail?.textContent).toContain("记录编号5")
    expect(detail?.textContent).toContain("操作标识submit_job")
    expect(detail?.textContent).toContain("结果标识success")
    expect(detail?.textContent).toContain("作业编号job-1")

    await user.click(screen.getByRole("button", { name: "收起" }))
    expect(document.querySelector(".audit-detail")).toBeNull()
    expect(view.getAttribute("aria-expanded")).toBe("false")
    expect(view.textContent).toBe("查看")
  })

  it("keeps the English identifiers as detail: a failed sign-in names its reason", async () => {
    const user = userEvent.setup()
    renderAudit(identityWith().identity)
    await waitFor(() => expect(recordRows()).toHaveLength(5))

    // The second row is the failed sign-in nobody can be named for.
    await user.click(screen.getAllByRole("button", { name: "查看" })[1]!)

    const detail = document.querySelector(".audit-detail")
    expect(detail?.textContent).toContain("操作标识sign_in")
    expect(detail?.textContent).toContain("结果标识failure")
    expect(detail?.textContent).toContain("原因unknown_username")
    expect(detail?.textContent).toContain("用户名ghost")
  })

  it("filters by the operator through the user the gateway names", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    renderAudit(identity)
    await waitFor(() => expect(recordRows()).toHaveLength(5))

    await user.selectOptions(screen.getByLabelText("操作人"), RESEARCHER.user_id)

    await waitFor(() => expect(recordRows()).toHaveLength(2))
    const asked = identity.requests.filter((request) => request.path.includes("user_id=usr-researcher"))
    expect(asked.length).toBeGreaterThanOrEqual(1)
    for (const row of recordRows()) {
      expect(row.cells[1]?.textContent).toBe("researcher")
    }
  })

  it("filters by the action through the action identifier", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    renderAudit(identity)
    await waitFor(() => expect(recordRows()).toHaveLength(5))

    await user.selectOptions(screen.getByLabelText("操作类型"), "sign_in")

    await waitFor(() => expect(recordRows()).toHaveLength(2))
    const asked = identity.requests.filter((request) => request.path.includes("action=sign_in"))
    expect(asked.length).toBeGreaterThanOrEqual(1)
    for (const row of recordRows()) {
      expect(row.cells[2]?.textContent).toBe("登录")
    }
  })

  it("pages through the older records with what the gateway pages by", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    renderAudit(identity, <AuditPage pageSize={2} />)
    await waitFor(() => expect(recordRows()).toHaveLength(2))
    expect(recordRows()[0]?.cells[2]?.textContent).toBe("提交作业")

    await user.click(screen.getByRole("button", { name: "加载更早的记录" }))

    await waitFor(() => expect(recordRows()).toHaveLength(4))
    const older = identity.requests.filter((request) => request.path.includes("before=4"))
    expect(older.length).toBeGreaterThanOrEqual(1)

    await user.click(screen.getByRole("button", { name: "加载更早的记录" }))

    await waitFor(() => expect(recordRows()).toHaveLength(5))
    expect(screen.queryByRole("button", { name: "加载更早的记录" })).toBeNull()
  })

  it("says so when no record matches, instead of an empty table", async () => {
    renderAudit(identityWith([]).identity)
    const note = await screen.findByText("没有符合条件的审计记录。")
    expect(note).toBeDefined()
    expect(recordRows()).toHaveLength(0)
  })

  it("reports a refused request and recovers through 重试", async () => {
    const user = userEvent.setup()
    const { identity } = identityWith()
    identity.answer("GET", "/api/v1/audit", () => ({
      status: 500,
      body: { error_code: "INTERNAL", message: "the store is locked", details: {} },
    }))
    renderAudit(identity)

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("审计记录加载失败。")
    expect(alert.textContent).toContain("the store is locked")

    identity.answer("GET", "/api/v1/audit", () => ({ status: 200, body: RECORDS.slice().reverse() }))
    await user.click(screen.getByRole("button", { name: "重试" }))

    await waitFor(() => expect(recordRows()).toHaveLength(5))
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("when the gateway cannot be reached, the console says so and offers to try again", async () => {
    const user = userEvent.setup()
    const { gateway, identity } = identityWith()
    renderAudit(identity)
    await waitFor(() => expect(recordRows()).toHaveLength(5))

    gateway.goDown()
    await user.click(screen.getByRole("button", { name: "重新加载" }))

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toBe("无法连接网关，请检查网络后重试。")
    expect(screen.getByRole("button", { name: "重试" })).toBeDefined()
    expect(screen.queryByRole("navigation")).toBeNull()
  })

  it("offers no export and no control over a record", async () => {
    renderAudit(identityWith().identity)
    await waitFor(() => expect(recordRows()).toHaveLength(5))

    // The page's own controls only ever look at records; nothing exports or changes one.
    const names = Array.from(document.querySelectorAll(".audit-page button")).map(
      (button) => button.textContent,
    )
    for (const name of names) {
      expect(["重新加载", "查看", "收起", "加载更早的记录"]).toContain(name)
    }
    expect(screen.queryByRole("button", { name: "导出" })).toBeNull()
    expect(document.querySelector("a[download]")).toBeNull()
  })
})

describe("the audit page's layout", () => {
  it("sets its filters over the records, in the same card, with the way to reload at the end of the line", async () => {
    const { identity } = identityWith()
    renderAudit(identity)

    const table = await screen.findByRole("table", { name: "审计记录" })
    const card = table.closest(".shadow-card")
    expect(card).not.toBeNull()
    expect(card!.contains(screen.getByLabelText("操作人"))).toBe(true)
    expect(card!.contains(screen.getByLabelText("操作类型"))).toBe(true)
    expect(card!.contains(screen.getByRole("button", { name: "重新加载" }))).toBe(true)
  })

  it("holds them in the console's own card, the one the kit gives a page, and not in a card built beside it", async () => {
    const { identity } = identityWith()
    renderAudit(identity)

    const table = await screen.findByRole("table", { name: "审计记录" })
    const card = table.closest(".shadow-card")!
    // Everything the kit's Card gives a card, the page's card carries: a page takes its parts
    // from the kit, so the console keeps one card — one edge, one shadow — everywhere.
    const kitCard = render(<Card />)
    const given = Array.from(kitCard.container.firstElementChild!.classList)
    kitCard.unmount()
    expect(given.length).toBeGreaterThan(0)
    for (const name of given) {
      expect(card.classList.contains(name), name).toBe(true)
    }
  })
})
