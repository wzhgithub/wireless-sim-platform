import { fireEvent, render, screen, within } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { HANDOVER, OCCLUSION, playbackMetaFixture, terminalSampleFixture } from "../api/twinFixtures"
import { TerminalInspector } from "./TerminalInspector"
import { TerminalList } from "./TerminalList"

const shape = { stationCount: 3, terminalCount: 1200 }
const meta = playbackMetaFixture(shape)

describe("a terminal in the window being shown", () => {
  it("says what it is, who serves it, what it measured and what it carried", () => {
    const sample = terminalSampleFixture(4, 0, 3)
    render(<TerminalInspector sample={sample} terminalType="agv" onLocate={() => undefined} onDrillDown={() => undefined} />)

    const panel = screen.getByRole("region", { name: "终端详情" })
    expect(panel.textContent).toContain("ue-004")
    expect(panel.textContent).toContain("AGV")
    expect(within(panel).getByText("服务基站")).toBeDefined()
    expect(within(panel).getByText("gnb-01")).toBeDefined()
    expect(panel.textContent).toContain(`${sample.rsrp_dbm!.toFixed(1)} dBm`)
    expect(panel.textContent).toContain(`${sample.sinr_db!.toFixed(1)} dB`)
    expect(panel.textContent).toContain(`${sample.effective_throughput_mbps.toFixed(2)} Mbit/s`)
    for (const word of ["队列深度", "丢包", "重传", "平均时延", "资源块"]) {
      expect(panel.textContent).toContain(word)
    }
  })

  it("says who computed its numbers: the engine, in this run, and not an estimate", () => {
    render(<TerminalInspector sample={terminalSampleFixture(4, 0, 3)} terminalType="agv" onLocate={() => undefined} onDrillDown={() => undefined} />)

    // The record's Q4: every link and metric says who computed it, in the back end's words.
    expect(screen.getByRole("note", { name: "数据来源" }).textContent).toContain("仿真引擎")
    expect(screen.getByRole("note", { name: "数据来源" }).textContent).toContain("不是估算")
    // The panel's own words call its numbers what they are — the engine's statistics of the window —
    // and never a measurement, which only a campaign or a Live Site makes.
    const panel = screen.getByRole("region", { name: "终端详情" })
    expect(panel.textContent).toContain("引擎的统计")
    expect(panel.textContent).not.toContain("测量")
  })

  it("names the buildings that stand between it and the station serving it", () => {
    const sample = terminalSampleFixture(5, OCCLUSION.fromWindow + 5, 3)
    render(<TerminalInspector sample={sample} terminalType="agv" onLocate={() => undefined} onDrillDown={() => undefined} />)

    const panel = screen.getByRole("region", { name: "终端详情" })
    expect(panel.textContent).toContain("被遮挡")
    expect(panel.textContent).toContain(OCCLUSION.obstacleId)
  })

  it("says a terminal is served by no station when none serves it, and reads nothing measured as a dash", () => {
    const sample = { ...terminalSampleFixture(1, 0, 3), serving_node_id: null, rsrp_dbm: null, sinr_db: null, mean_latency_ms: null }
    render(<TerminalInspector sample={sample} terminalType="agv" onLocate={() => undefined} onDrillDown={() => undefined} />)

    const panel = screen.getByRole("region", { name: "终端详情" })
    expect(panel.textContent).toContain("无服务基站")
    expect(panel.textContent).toContain("—")
    expect(panel.textContent).not.toContain("被遮挡")
  })

  it("leads to the terminal in the view, and into its slots", () => {
    const onLocate = vi.fn()
    const onDrillDown = vi.fn()
    render(<TerminalInspector sample={terminalSampleFixture(2, 0, 3)} terminalType="agv" onLocate={onLocate} onDrillDown={onDrillDown} />)

    fireEvent.click(screen.getByRole("button", { name: "在视图中定位" }))
    fireEvent.click(screen.getByRole("button", { name: "查看逐时隙明细" }))

    expect(onLocate).toHaveBeenCalledWith("ue-002")
    expect(onDrillDown).toHaveBeenCalledTimes(1)
  })
})

describe("the list of terminals", () => {
  function renderList(windowIndex = 0) {
    const samples = new Map(
      Array.from({ length: 1200 }, (_, index) => {
        const sample = terminalSampleFixture(index + 1, windowIndex, 3)
        return [sample.node_id, sample] as const
      }),
    )
    const onSelect = vi.fn()
    const onLocate = vi.fn()
    const view = render(
      <TerminalList
        nodes={meta.nodes.filter((node) => node.role === "terminal")}
        samples={samples}
        selectedNodeId={null}
        onSelect={onSelect}
        onLocate={onLocate}
      />,
    )
    return { onSelect, onLocate, ...view }
  }

  const rowsOf = (): HTMLElement[] => within(screen.getByRole("list", { name: "终端" })).getAllByRole("listitem")

  it("lists twelve hundred terminals in a window of rows, not in twelve hundred rows", () => {
    renderList()

    expect(screen.getByText(/共 1,200 个终端/)).toBeDefined()
    const rows = rowsOf()
    expect(rows.length).toBeGreaterThan(5)
    expect(rows.length).toBeLessThan(60)
  })

  it("finds a terminal as its id is typed, wherever it stands in the list", () => {
    renderList()

    fireEvent.change(screen.getByRole("searchbox", { name: "搜索终端" }), { target: { value: "ue-1200" } })

    expect(rowsOf().map((row) => row.textContent)).toEqual([expect.stringContaining("ue-1200")])
    expect(screen.getByText(/符合 1 个/)).toBeDefined()
  })

  it("finds a terminal by its type or by the station serving it", () => {
    renderList()

    fireEvent.change(screen.getByRole("searchbox", { name: "搜索终端" }), { target: { value: "gnb-03" } })
    expect(screen.getByText(/符合 400 个/)).toBeDefined()

    fireEvent.change(screen.getByRole("searchbox", { name: "搜索终端" }), { target: { value: "机器狗" } })
    expect(screen.getByText(/符合 0 个/)).toBeDefined()
  })

  it("keeps only the terminals that handed over in the window when asked", () => {
    renderList(HANDOVER.windowIndex)

    fireEvent.click(screen.getByRole("checkbox", { name: "仅看发生切换的" }))

    expect(rowsOf().map((row) => row.textContent)).toEqual([expect.stringContaining(HANDOVER.terminal)])
  })

  it("keeps only the terminals behind a building in the window when asked", () => {
    renderList(OCCLUSION.fromWindow + 5)

    fireEvent.click(screen.getByRole("checkbox", { name: "仅看被遮挡的" }))

    expect(rowsOf().map((row) => row.textContent)).toEqual([expect.stringContaining(OCCLUSION.terminal)])
  })

  it("keeps to one type of terminal when a type is chosen", () => {
    renderList()

    fireEvent.change(screen.getByRole("combobox", { name: "终端类型" }), { target: { value: "agv" } })

    expect(screen.getByText(/符合 600 个/)).toBeDefined()
    expect(rowsOf().every((row) => row.textContent?.includes("AGV"))).toBe(true)
  })

  it("chooses a terminal from the list, and offers to find it in the view", () => {
    const { onSelect, onLocate } = renderList()

    fireEvent.click(screen.getByRole("button", { name: "选择 ue-003" }))
    fireEvent.click(screen.getByRole("button", { name: "定位 ue-003" }))

    expect(onSelect).toHaveBeenCalledWith("ue-003")
    expect(onLocate).toHaveBeenCalledWith("ue-003")
  })

  it("scrolls down to the terminals further along the run's cast", () => {
    renderList()
    const list = screen.getByRole("list", { name: "终端" })
    expect(rowsOf()[0]?.textContent).toContain("ue-001")

    // A row is 36 pixels high: scrolling 720 rows down brings the terminals around 720 into view.
    fireEvent.scroll(list, { target: { scrollTop: 720 * 36 } })

    const firstShown = Number(rowsOf()[0]?.textContent?.match(/ue-(\d+)/)?.[1])
    expect(firstShown).toBeGreaterThan(700)
    expect(firstShown).toBeLessThan(730)
    expect(document.querySelectorAll('[role="list"][aria-label="终端"] [role="listitem"]').length).toBeLessThan(60)
  })

  it("says nothing matches when nothing does", () => {
    renderList()

    fireEvent.change(screen.getByRole("searchbox", { name: "搜索终端" }), { target: { value: "no-such-terminal" } })

    expect(screen.getByText("没有符合这些条件的终端。")).toBeDefined()
    expect(screen.queryByRole("list", { name: "终端" })).toBeNull()
  })
})
