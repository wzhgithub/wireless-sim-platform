import { act, fireEvent, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { FakeGateway, fakeUser } from "../../testing/fakeGateway"
import type { FakeRequest } from "../../testing/fakeGateway"
import { assetSummaryFixture } from "../../testing/experimentFixtures"
import type { AssetSummaryJson } from "./measuredDataApi"
import { renderPageAt } from "./testRoutes"
import { localTextOf } from "../../testing/timeZone"

/** The listing's requests, with the way a test changes what the route answers next. */
function serveAssets(gateway: FakeGateway): FakeRequest[] & { answerWith(next: AssetSummaryJson[]): void } {
  let assets: AssetSummaryJson[] = []
  const requests: FakeRequest[] = []
  gateway.answer("GET", "/api/v1/assets", (request) => {
    requests.push(request)
    return { status: 200, body: [...assets] }
  })
  return Object.assign(requests, {
    answerWith(next: AssetSummaryJson[]): void {
      assets = next
    },
  })
}

describe("the 实测数据 page's list", () => {
  it("lists the user's assets: id, version, kind, when ingested, whether a SINR trace can use them, and the download", async () => {
    const gateway = new FakeGateway(fakeUser())
    const requests = serveAssets(gateway)
    requests.answerWith([
      assetSummaryFixture({ asset_id: "asset-trajectory-1", version: "1.0.0", kind: "trajectory_attitude" }),
      assetSummaryFixture({
        asset_id: "asset-psd-1",
        version: "2.0",
        kind: "interference_psd",
        usable_as_measured_sinr_trace: false,
        has_reference_signal_power_s: false,
        has_noise_plus_interference: false,
        has_full_psd: true,
      }),
    ])
    renderPageAt(gateway, "/measured-data")

    const table = await screen.findByRole("table", { name: "实测数据" })
    const rows = within(table).getAllByRole("row")
    expect(rows).toHaveLength(3) // the header row, then the two assets

    const first = within(rows[1]!)
    expect(first.getByText("asset-trajectory-1")).toBeDefined()
    expect(first.getByText("1.0.0")).toBeDefined()
    expect(first.getByText("轨迹与姿态")).toBeDefined()
    expect(first.getByText(localTextOf("2026-12-20T09:00:00Z"))).toBeDefined()
    expect(first.getByText("是")).toBeDefined() // a measured SINR trace can use it
    const download = first.getByRole("link", { name: "下载 asset-trajectory-1 1.0.0 的数据文件" })
    expect(download.getAttribute("href")).toBe("/api/v1/assets/asset-trajectory-1/versions/1.0.0/file")

    const second = within(rows[2]!)
    expect(second.getByText("asset-psd-1")).toBeDefined()
    expect(second.getByText("干扰功率谱密度")).toBeDefined()
    expect(second.getByText("否")).toBeDefined()
    expect(second.getByRole("link", { name: "下载 asset-psd-1 2.0 的数据文件" }).getAttribute("href")).toBe(
      "/api/v1/assets/asset-psd-1/versions/2.0/file",
    )
  })

  it("says so when the user has no assets yet", async () => {
    const gateway = new FakeGateway(fakeUser())
    const requests = serveAssets(gateway)
    requests.answerWith([])
    renderPageAt(gateway, "/measured-data")

    expect(await screen.findByRole("heading", { name: "还没有实测数据" })).toBeDefined()
    expect(screen.getByText("上传一个实测数据文件并导入后，它会出现在这里。")).toBeDefined()
    expect(screen.queryByRole("table")).toBeNull()
  })

  it("says it is loading while the list is on its way", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.latencyMs = 200
    const requests = serveAssets(gateway)
    requests.answerWith([assetSummaryFixture()])
    renderPageAt(gateway, "/measured-data")

    expect(screen.getByRole("status").textContent).toBe("正在加载实测数据…")
    await screen.findByRole("table", { name: "实测数据" })
    expect(screen.queryByRole("status")).toBeNull()
  })

  it("reports a refusal with a way to try again, and trying again loads the list", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    const requests = serveAssets(gateway)
    requests.answerWith([])
    gateway.answer("GET", "/api/v1/assets", () => ({
      status: 500,
      body: { error_code: "INTERNAL", message: "the gateway broke", details: {} },
    }))
    renderPageAt(gateway, "/measured-data")

    const notice = await screen.findByText("网关拒绝了这次请求。")
    expect(notice.getAttribute("role")).toBe("status")
    expect(notice.closest("section")?.textContent).toContain("the gateway broke")

    gateway.answer("GET", "/api/v1/assets", () => ({ status: 200, body: [assetSummaryFixture()] }))
    await user.click(screen.getByRole("button", { name: "重试" }))

    expect(await screen.findByRole("table", { name: "实测数据" })).toBeDefined()
    expect(screen.queryByRole("status")).toBeNull()
  })

  it("renders nothing of its own when the gateway cannot be reached", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.goDown()
    renderPageAt(gateway, "/measured-data")

    // The layout swaps the page for its unreachable notice and its 重试 while
    // the network is dead — the page itself renders no alert, no unreachable
    // sentence and no retry of its own.
    await act(async () => {})
    expect(screen.queryByRole("alert")).toBeNull()
    expect(screen.queryByRole("status")).toBeNull()
    expect(screen.queryByText("无法连接网关，请检查网络后重试。")).toBeNull()
    expect(screen.queryByRole("button", { name: "重试" })).toBeNull()
  })
})

describe("the 实测数据 page's upload", () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  interface UploadRequests {
    posts: FakeRequest[]
    answer(next: { status: number; body: unknown }): void
  }

  function serveUpload(gateway: FakeGateway): UploadRequests {
    const posts: FakeRequest[] = []
    let answer: { status: number; body: unknown } = {
      status: 201,
      body: assetSummaryFixture({ asset_id: "asset-new-1", version: "1.0.0" }),
    }
    gateway.answer("POST", "/api/v1/assets", (request) => {
      posts.push(request)
      return answer as { status: number; body: unknown }
    })
    return { posts, answer(next: { status: number; body: unknown }): void { answer = next } }
  }

  async function fillUploadForm(
    user: ReturnType<typeof userEvent.setup>,
    overrides: { adapter?: string; bindingMap?: string; alignment?: string } = {},
  ): Promise<void> {
    const card = screen.getByRole("region", { name: "上传实测数据" })
    const file = new File(["time_s,attitude\n0,up\n1,down"], "vendor-export.csv", { type: "text/csv" })
    await user.upload(within(card).getByLabelText("实测数据文件（CSV、JSON 或 Parquet）"), file)
    if (overrides.adapter !== undefined) {
      await user.selectOptions(within(card).getByLabelText("数据适配器"), overrides.adapter)
    }
    await user.type(within(card).getByLabelText("数据资产编号"), "asset-new-1")
    // The version field starts filled with the gateway's usual first version.
    if (overrides.bindingMap !== undefined) {
      const binding = within(card).getByLabelText("绑定映射（JSON）") as HTMLTextAreaElement
      // user.type reads braces as key names, so the JSON text is set directly.
      fireEvent.change(binding, { target: { value: overrides.bindingMap } })
    }
    if (overrides.alignment !== undefined) {
      const alignment = within(card).getByLabelText("对齐策略（JSON，可选）") as HTMLTextAreaElement
      fireEvent.change(alignment, { target: { value: overrides.alignment } })
    }
  }

  it("sends the multipart fields the gateway expects, with the session's credentials", async () => {
    vi.stubGlobal("fetch", (async () => { throw new Error("replaced below") }) as typeof fetch)
    const gateway = new FakeGateway(fakeUser())
    const upload = serveUpload(gateway)
    const requests = serveAssets(gateway)
    requests.answerWith([])
    renderPageAt(gateway, "/measured-data")
    await screen.findByRole("heading", { name: "还没有实测数据" })
    vi.stubGlobal("fetch", gateway.fetch)

    const user = userEvent.setup()
    await fillUploadForm(user, {
      bindingMap: '{"raw_to_node_id": {"uav-1": "node-1"}}',
    })
    await user.click(screen.getByRole("button", { name: "上传并导入" }))

    const post = upload.posts[0]
    expect(post).toBeDefined()
    expect(post!.method).toBe("POST")
    expect(post!.path).toBe("/api/v1/assets")
    expect(post!.credentials).toBe("include")
    expect(post!.headers["X-CSRF-Token"]).not.toBe("")
    const body = post!.body as FormData
    expect(body).toBeInstanceOf(FormData)
    const sentFile = body.get("file") as File
    expect(sentFile.name).toBe("vendor-export.csv")
    expect(body.get("adapter")).toBe("trajectory_attitude")
    expect(body.get("asset_id")).toBe("asset-new-1")
    expect(body.get("version")).toBe("1.0.0")
    expect(body.get("binding_map")).toBe('{"raw_to_node_id": {"uav-1": "node-1"}}')
    expect(body.get("alignment")).toBeNull() // left empty: the gateway's default policy applies

    // A success says so and the list comes back with the new asset.
    expect(await screen.findByText("导入成功。")).toBeDefined()
    expect(requests.length).toBeGreaterThanOrEqual(2) // the listing was asked again
  })

  it("takes back the file's name from the field once the upload succeeded", async () => {
    vi.stubGlobal("fetch", (async () => { throw new Error("replaced below") }) as typeof fetch)
    const gateway = new FakeGateway(fakeUser())
    serveUpload(gateway)
    const requests = serveAssets(gateway)
    requests.answerWith([])
    renderPageAt(gateway, "/measured-data")
    await screen.findByRole("heading", { name: "还没有实测数据" })
    vi.stubGlobal("fetch", gateway.fetch)

    const user = userEvent.setup()
    await fillUploadForm(user)
    expect(screen.getByText("已选择：vendor-export.csv")).toBeDefined()
    await user.click(screen.getByRole("button", { name: "上传并导入" }))

    // The page owns the field's name and takes it back on success: the form
    // stands ready for the next file, with no stale 已选择 line above it.
    expect(await screen.findByText("导入成功。")).toBeDefined()
    expect(screen.queryByText(/已选择：/)).toBeNull()
  })

  it("sends the alignment policy when the user fills one", async () => {
    const gateway = new FakeGateway(fakeUser())
    const upload = serveUpload(gateway)
    const requests = serveAssets(gateway)
    requests.answerWith([])
    renderPageAt(gateway, "/measured-data")
    await screen.findByRole("heading", { name: "还没有实测数据" })
    vi.stubGlobal("fetch", gateway.fetch)

    const user = userEvent.setup()
    await fillUploadForm(user, { alignment: '{"gap_policy": "fail_fast"}' })
    await user.click(screen.getByRole("button", { name: "上传并导入" }))

    const post = upload.posts[0]
    expect(post).toBeDefined()
    expect((post!.body as FormData).get("alignment")).toBe('{"gap_policy": "fail_fast"}')
  })

  it("reports a file the gateway refuses as too large, with the gateway's detail", async () => {
    const gateway = new FakeGateway(fakeUser())
    const upload = serveUpload(gateway)
    upload.answer({
      status: 400,
      body: {
        error_code: "SCHEMA_VALIDATION_ERROR",
        message: "the upload is larger than the gateway accepts",
        details: { reason: "file_too_large", limit_bytes: 268435456 },
      },
    })
    const requests = serveAssets(gateway)
    requests.answerWith([])
    renderPageAt(gateway, "/measured-data")
    await screen.findByRole("heading", { name: "还没有实测数据" })
    vi.stubGlobal("fetch", gateway.fetch)

    const user = userEvent.setup()
    await fillUploadForm(user)
    await user.click(screen.getByRole("button", { name: "上传并导入" }))

    expect(
      await screen.findByText("文件太大：超过网关允许的上传上限（256 MiB），没有写入存储。"),
    ).toBeDefined()
    expect(screen.getByText("网关返回：the upload is larger than the gateway accepts")).toBeDefined()
  })

  it("reports an id and version that already exist", async () => {
    const gateway = new FakeGateway(fakeUser())
    const upload = serveUpload(gateway)
    upload.answer({
      status: 409,
      body: {
        error_code: "ARTIFACT_INTEGRITY_ERROR",
        message: "asset asset-new-1 version 1.0.0 is already registered",
        details: { reason: "asset_owner_conflict" },
      },
    })
    const requests = serveAssets(gateway)
    requests.answerWith([])
    renderPageAt(gateway, "/measured-data")
    await screen.findByRole("heading", { name: "还没有实测数据" })
    vi.stubGlobal("fetch", gateway.fetch)

    const user = userEvent.setup()
    await fillUploadForm(user)
    await user.click(screen.getByRole("button", { name: "上传并导入" }))

    expect(await screen.findByText("这个编号和版本的实测数据已经存在，内容不可更改。")).toBeDefined()
  })

  it("reports an upload whose content is already registered, without naming whose it is", async () => {
    // The platform keeps one copy of a file: the same bytes are one asset, whoever uploads
    // them. The second user's upload under their own new id is refused, and the page must say
    // what happened — it is the content that collided, not the id and version they chose.
    const gateway = new FakeGateway(fakeUser())
    const upload = serveUpload(gateway)
    upload.answer({
      status: 409,
      body: {
        error_code: "ARTIFACT_INTEGRITY_ERROR",
        message:
          "asset (asset_id='my-link-loss', version='1.0.0'): its content is already registered as an asset you do not own",
        details: { reason: "duplicate_content", asset_id: "my-link-loss", version: "1.0.0" },
      },
    })
    const requests = serveAssets(gateway)
    requests.answerWith([])
    renderPageAt(gateway, "/measured-data")
    await screen.findByRole("heading", { name: "还没有实测数据" })
    vi.stubGlobal("fetch", gateway.fetch)

    const user = userEvent.setup()
    await fillUploadForm(user)
    await user.click(screen.getByRole("button", { name: "上传并导入" }))

    const notice = await screen.findByText(/同样内容的实测数据已经存在/)
    expect(notice.textContent).not.toContain("这个编号和版本")
  })

  it("reports an adapter the gateway does not know", async () => {
    const gateway = new FakeGateway(fakeUser())
    const upload = serveUpload(gateway)
    upload.answer({
      status: 404,
      body: {
        error_code: "RESOURCE_NOT_FOUND",
        message: "no data adapter is named like that",
        details: { known: ["trajectory_attitude"] },
      },
    })
    const requests = serveAssets(gateway)
    requests.answerWith([])
    renderPageAt(gateway, "/measured-data")
    await screen.findByRole("heading", { name: "还没有实测数据" })
    vi.stubGlobal("fetch", gateway.fetch)

    const user = userEvent.setup()
    await fillUploadForm(user)
    await user.click(screen.getByRole("button", { name: "上传并导入" }))

    expect(await screen.findByText("网关不认识这个数据适配器。")).toBeDefined()
  })

  it("reports an export the adapter cannot read", async () => {
    const gateway = new FakeGateway(fakeUser())
    const upload = serveUpload(gateway)
    upload.answer({
      status: 422,
      body: {
        error_code: "SEMANTIC_VALIDATION_ERROR",
        message: "the export is missing the attitude column",
        details: {},
      },
    })
    const requests = serveAssets(gateway)
    requests.answerWith([])
    renderPageAt(gateway, "/measured-data")
    await screen.findByRole("heading", { name: "还没有实测数据" })
    vi.stubGlobal("fetch", gateway.fetch)

    const user = userEvent.setup()
    await fillUploadForm(user)
    await user.click(screen.getByRole("button", { name: "上传并导入" }))

    expect(await screen.findByText("实测数据没有通过适配器的检查。")).toBeDefined()
    expect(screen.getByText("网关返回：the export is missing the attitude column")).toBeDefined()
  })

  it("checks the form before any request leaves the page", async () => {
    const gateway = new FakeGateway(fakeUser())
    const upload = serveUpload(gateway)
    const requests = serveAssets(gateway)
    requests.answerWith([])
    renderPageAt(gateway, "/measured-data")
    await screen.findByRole("heading", { name: "还没有实测数据" })
    vi.stubGlobal("fetch", gateway.fetch)

    const user = userEvent.setup()
    // Nothing chosen yet: the form says what is missing and sends nothing.
    await user.click(screen.getByRole("button", { name: "上传并导入" }))
    expect(screen.getByText("请选择要上传的实测数据文件。")).toBeDefined()
    expect(upload.posts).toHaveLength(0)

    await fillUploadForm(user, { bindingMap: "not json" })
    await user.click(screen.getByRole("button", { name: "上传并导入" }))
    expect(screen.getByText("绑定映射必须是一段 JSON 文本（一个键值映射）。")).toBeDefined()
    expect(upload.posts).toHaveLength(0)
  })

  it("says what each adapter reads, and states the upload limit the gateway applies", async () => {
    const gateway = new FakeGateway(fakeUser())
    const requests = serveAssets(gateway)
    requests.answerWith([])
    renderPageAt(gateway, "/measured-data")
    await screen.findByRole("heading", { name: "还没有实测数据" })

    const card = screen.getByRole("region", { name: "上传实测数据" })
    expect(within(card).getByText("单个文件最大 256 MiB，超过上限的文件会被网关拒绝。")).toBeDefined()
    expect(within(card).getByText("导入记录节点位置和姿态随时间变化的数据。")).toBeDefined()

    const user = userEvent.setup()
    await user.selectOptions(within(card).getByLabelText("数据适配器"), "per_bler_table")
    expect(within(card).getByText("导入按 SINR 给出误包率的表格数据。")).toBeDefined()
    expect(within(card).queryByText("导入记录节点位置和姿态随时间变化的数据。")).toBeNull()
  })
})

/**
 * The rule the console's stylesheet gives a table cell that holds a machine's name. The test
 * runner hands a stylesheet to a test as an empty module, so its text is read from its file.
 */
async function codeCellRule(): Promise<string> {
  const specifier = ["node", "fs"].join(":")
  const fs = (await import(specifier)) as { readFileSync(path: string, encoding: string): string }
  const stylesheet = fs.readFileSync("src/index.css", "utf8")
  const start = stylesheet.indexOf(".console-table td.cell-code {")
  expect(start).toBeGreaterThanOrEqual(0)
  return stylesheet.slice(start, stylesheet.indexOf("}", start))
}

/** The header cells of a table, and the cells of its first row, column by column. */
function columnsOf(table: HTMLElement): readonly { readonly header: HTMLElement; readonly cell: HTMLElement }[] {
  const headers = Array.from(table.querySelectorAll<HTMLTableCellElement>("thead th"))
  const cells = Array.from((table as HTMLTableElement).tBodies[0]!.rows[0]!.cells)
  return headers.map((header, index) => ({ header, cell: cells[index]! }))
}

describe("the 实测数据 page's layout", () => {
  it("leads with the list of assets, and sets the upload form beside it only where the list keeps room", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveAssets(gateway).answerWith([
      assetSummaryFixture({ asset_id: "asset-trajectory-1", version: "1.0.0", kind: "trajectory_attitude" }),
    ])
    renderPageAt(gateway, "/measured-data")

    const table = await screen.findByRole("table", { name: "实测数据" })
    const upload = screen.getByRole("region", { name: "上传实测数据" })
    // The list comes first…
    expect(table.compareDocumentPosition(upload) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // …and stands beside the form only from 1536px (`2xl`), where the six columns have 800px
    // beside the 26rem form. Below it the list has the whole width of the page: beside the form
    // it had 704px at 1440 and 544px at 1280, which folded a long id onto three lines or pushed
    // the 操作 column out of the panel.
    expect(upload.previousElementSibling?.contains(table) ?? false).toBe(true)
    const columns = upload.parentElement!.className
    expect(columns).toContain("2xl:grid-cols-[minmax(0,1fr)_26rem]")
    expect(columns).not.toMatch(/(?:^|\s)xl:grid-cols/)
  })

  it("keeps the form that follows the list on a narrower window to a measure a form reads well across", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveAssets(gateway).answerWith([])
    renderPageAt(gateway, "/measured-data")

    const upload = screen.getByRole("region", { name: "上传实测数据" })
    // Under the list the form is no wider than it needs to be, and takes its column's whole
    // width again where it stands beside the list.
    expect(upload.className).toMatch(/(?:^|\s)max-w-3xl(?:\s|$)/)
    expect(upload.className).toMatch(/(?:^|\s)2xl:max-w-none(?:\s|$)/)
  })

  it("lets a long id break inside its column, and lets no other column give way, so the table is never wider than its panel", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveAssets(gateway).answerWith([
      assetSummaryFixture({ asset_id: "high-speed-rail-cabin-07-carriage-2-seat-14a-20261221" }),
    ])
    renderPageAt(gateway, "/measured-data")

    const table = await screen.findByRole("table", { name: "实测数据" })
    const [id, ...others] = columnsOf(table)
    // An id is one long word: the cell is one the stylesheet lets break wherever it must…
    expect(id!.cell.classList.contains("cell-code")).toBe(true)
    expect(await codeCellRule()).toMatch(/overflow-wrap:\s*anywhere/)
    // …and every other column is only as wide as the one short value it holds, kept on one line,
    // so that the room the panel has beyond them is the id's. (A header is kept on one line by
    // the stylesheet's own rule for a table's headers.)
    expect(id!.header.classList.contains("w-px")).toBe(false)
    expect(others.map((column) => column.header.textContent)).toEqual([
      "版本",
      "类型",
      "导入时间",
      "可用于实测 SINR 回放",
      "操作",
    ])
    for (const { header, cell } of others) {
      expect(header.classList.contains("w-px"), header.textContent ?? "").toBe(true)
      expect(cell.classList.contains("whitespace-nowrap"), cell.textContent ?? "").toBe(true)
    }
  })

  it("keeps the list first when there is nothing to list yet, so the form never hides it", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveAssets(gateway).answerWith([])
    renderPageAt(gateway, "/measured-data")

    const upload = screen.getByRole("region", { name: "上传实测数据" })
    expect(await screen.findByRole("heading", { name: "还没有实测数据" })).toBeDefined()
    expect(upload.previousElementSibling?.textContent).toContain("还没有实测数据")
  })
})
