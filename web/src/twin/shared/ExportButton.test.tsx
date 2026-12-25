import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { DIGESTS, twinRunManifestFixture } from "../api/twinFixtures"
import { ExportButton, buildCsv, buildExportJson } from "./ExportButton"

const columns = ["node_id", "rsrp_dbm", "serving_node_id"] as const
const rows = [
  { node_id: "ue-001", rsrp_dbm: -88.5, serving_node_id: "gnb-01" },
  { node_id: 'ue-002, "walk"', rsrp_dbm: null, serving_node_id: "two\nlines" },
]

describe("what an export carries", () => {
  it("writes the run's confidence level and its manifest's digests into every row", () => {
    const csv = buildCsv(columns, rows, { manifest: twinRunManifestFixture() })

    const lines = csv.trim().split("\n")
    expect(lines[0]).toBe(
      "run_id,confidence_level,estimated,scenario_canonical_digest,build_plan_digest,engine_image_digest,node_id,rsrp_dbm,serving_node_id",
    )
    expect(lines[1]).toBe(
      `run-1,model_assumption,false,${DIGESTS.scenario},${DIGESTS.buildPlan},${DIGESTS.image},ue-001,-88.5,gnb-01`,
    )
  })

  it("keeps a cell with a comma, quotes or a new line whole, and writes nothing measured as an empty cell", () => {
    const csv = buildCsv(columns, rows, { manifest: twinRunManifestFixture() })

    // A comma or a quote inside a cell is quoted, and its quotes doubled.
    expect(csv).toContain(`,${DIGESTS.image},"ue-002, ""walk""",`)
    // A new line inside a cell stays inside its quotes.
    expect(csv).toContain('"two\nlines"')
    // Nothing measured is an empty cell, not a word for it.
    expect(csv).not.toContain("null")
    expect(csv).not.toContain("undefined")
  })

  it("marks every row of an estimate as estimated", () => {
    const csv = buildCsv(columns, rows, { manifest: twinRunManifestFixture(), estimated: true })

    expect(csv.trim().split("\n")[1]).toMatch(/^run-1,[a-z_]+,true,/)
  })

  it("writes a JSON document with the same provenance beside the rows", () => {
    const parsed = JSON.parse(
      buildExportJson(columns, rows, { manifest: twinRunManifestFixture({ engine_backend: "ns3_5g_lena" }) }),
    ) as Record<string, unknown>

    expect(parsed["provenance"]).toEqual({
      run_id: "run-1",
      confidence_level: "model_assumption",
      engine_backend: "ns3_5g_lena",
      estimated: false,
      run_manifest: {
        scenario_canonical_digest: DIGESTS.scenario,
        build_plan_digest: DIGESTS.buildPlan,
        engine_image_digest: DIGESTS.image,
      },
    })
    expect(parsed["rows"]).toEqual([
      { node_id: "ue-001", rsrp_dbm: -88.5, serving_node_id: "gnb-01" },
      { node_id: 'ue-002, "walk"', rsrp_dbm: null, serving_node_id: "two\nlines" },
    ])
  })
})

describe("a cell a spreadsheet would read as a formula", () => {
  it.each([
    ["=1+1", "'=1+1"],
    ["+cmd", "'+cmd"],
    ["-1", "'-1"],
    ["@SUM(A1)", "'@SUM(A1)"],
    ["  =1+1", "'  =1+1"],
  ])("is written with an apostrophe before it, so that %j is read as the text it is", (cell, written) => {
    const csv = buildCsv(["node_id"], [{ node_id: cell }], { manifest: twinRunManifestFixture() })

    expect(csv.trimEnd().split("\n")[1]?.endsWith(`,${written}`)).toBe(true)
  })

  it("guards a cell led by a tab and needing quoting, so that a hidden formula is neither run nor cut", () => {
    const csv = buildCsv(["node_id"], [{ node_id: '\t=HYPERLINK("http://example.invalid")' }], { manifest: twinRunManifestFixture() })

    // The apostrophe comes first, then the cell is quoted as CSV quotes any cell with quotes in it.
    expect(csv.trimEnd().split("\n")[1]?.endsWith(`,"'\t=HYPERLINK(""http://example.invalid"")"`)).toBe(true)
  })

  it("guards the cells of the run's provenance the same way as the cells of the page's table", () => {
    const csv = buildCsv(["node_id"], [{ node_id: "ue-001" }], { manifest: twinRunManifestFixture({ run_id: "=run-1", scenario_canonical_digest: "@SUM(A1)" as never }) })

    expect(csv.trimEnd().split("\n")[1]).toBe("'=run-1,model_assumption,false,'@SUM(A1)," + DIGESTS.buildPlan + "," + DIGESTS.image + ",ue-001")
  })

  it("writes a negative number as the number it is, since a number runs nothing", () => {
    const csv = buildCsv(["rsrp_dbm"], [{ rsrp_dbm: -88.5 }], { manifest: twinRunManifestFixture() })

    expect(csv.trimEnd().split("\n")[1]?.endsWith(",-88.5")).toBe(true)
  })

  it.each(["gnb-01", "ue-001", "a@b", "1+1", "5-3=2", ""])("leaves %j alone, since it does not begin as a formula does", (cell) => {
    const csv = buildCsv(["serving_node_id"], [{ serving_node_id: cell }], { manifest: twinRunManifestFixture() })

    expect(csv.trimEnd().split("\n")[1]?.endsWith(`,${cell}`)).toBe(true)
  })

  it("guards a cell that needs quoting as well, and keeps what it says whole", () => {
    const csv = buildCsv(["serving_node_id"], [{ serving_node_id: '=HYPERLINK("a,b")' }], { manifest: twinRunManifestFixture() })

    expect(csv).toContain(`,"'=HYPERLINK(""a,b"")"`)
  })
})

/** Every file the button handed over, as its text was caught. */
let downloads: { readonly filename: string; readonly text: string; readonly mime: string }[] = []

describe("the export button", () => {
  const browserCreateObjectUrl = URL.createObjectURL
  const browserRevokeObjectUrl = URL.revokeObjectURL
  const browserAnchorClick = HTMLAnchorElement.prototype.click

  beforeEach(() => {
    downloads = []
    // The test browser cannot hand a file to a person: the file is caught as it is made.
    URL.createObjectURL = (object: Blob | MediaSource) => {
      const reader = new FileReader()
      reader.onload = () => {
        const handed = downloads[downloads.length - 1]
        if (handed !== undefined) {
          downloads[downloads.length - 1] = {
            ...handed,
            text: String(reader.result ?? ""),
            mime: object instanceof Blob ? object.type : "",
          }
        }
      }
      reader.readAsText(object as Blob)
      return "blob:console.local/export"
    }
    URL.revokeObjectURL = () => undefined
    HTMLAnchorElement.prototype.click = function click(this: HTMLAnchorElement) {
      downloads.push({ filename: this.download, text: "", mime: "" })
    }
  })

  afterEach(() => {
    URL.createObjectURL = browserCreateObjectUrl
    URL.revokeObjectURL = browserRevokeObjectUrl
    HTMLAnchorElement.prototype.click = browserAnchorClick
  })

  it("downloads a CSV file under its name, carrying the confidence level and the manifest's digests", async () => {
    render(
      <ExportButton
        label="导出终端 CSV"
        filename="run-1-terminals.csv"
        format="csv"
        columns={columns}
        rows={rows}
        provenance={{ manifest: twinRunManifestFixture() }}
      />,
    )

    await userEvent.click(screen.getByRole("button", { name: "导出终端 CSV" }))
    await waitForDownload()

    expect(downloads).toHaveLength(1)
    expect(downloads[0]?.filename).toBe("run-1-terminals.csv")
    expect(downloads[0]?.text).toContain("confidence_level")
    expect(downloads[0]?.text).toContain(DIGESTS.scenario)
  })

  it("downloads a JSON document when asked for one", async () => {
    render(
      <ExportButton label="导出 JSON" filename="run-1.json" format="json" columns={columns} rows={rows} provenance={{ manifest: twinRunManifestFixture() }} />,
    )

    await userEvent.click(screen.getByRole("button", { name: "导出 JSON" }))
    await waitForDownload()

    expect(downloads[0]?.mime).toContain("application/json")
    expect(JSON.parse(downloads[0]?.text ?? "{}")).toHaveProperty("provenance")
  })

  it("is the gateway's own file when the export is the gateway's to make", () => {
    render(<ExportButton label="导出全部窗口" filename="run-1-windows.csv" href="/api/v1/twin/runs/run-1/export?format=csv" />)

    const link = screen.getByRole("link", { name: "导出全部窗口" })
    expect(link.getAttribute("href")).toBe("/api/v1/twin/runs/run-1/export?format=csv")
    expect(link.getAttribute("download")).toBe("run-1-windows.csv")
  })

  it("takes no click while there is nothing to export yet", () => {
    render(
      <ExportButton
        label="导出终端 CSV"
        filename="run-1-terminals.csv"
        format="csv"
        columns={columns}
        rows={[]}
        provenance={{ manifest: twinRunManifestFixture() }}
      />,
    )

    expect((screen.getByRole("button", { name: "导出终端 CSV" }) as HTMLButtonElement).disabled).toBe(true)
  })
})

async function waitForDownload(): Promise<void> {
  // The click hands the file over at once; its text is read a tick later.
  for (let tick = 0; tick < 20 && downloads[0]?.text === ""; tick += 1) {
    await new Promise((resolve) => setTimeout(resolve, 0))
  }
  expect(downloads.length).toBeGreaterThan(0)
}
