import { fireEvent, render, screen, within } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { playbackFrameFixture } from "../api/twinFixtures"
import { StationInspector } from "./StationInspector"
import { StationTable } from "./StationTable"

const shape = { stationCount: 3, terminalCount: 6 }
const frame = playbackFrameFixture(0, shape)

describe("a station in the window being shown", () => {
  it("says whether it is on, who it serves, what it carries and how busy it is", () => {
    const station = frame.stations[0]
    if (station === undefined) {
      throw new Error("no station")
    }
    render(<StationInspector sample={station} onLocate={() => undefined} onDrillDown={() => undefined} />)

    const panel = screen.getByRole("region", { name: "基站详情" })
    expect(panel.textContent).toContain(station.node_id)
    expect(panel.textContent).toContain("在线")
    expect(panel.textContent).toContain(`${station.attached_terminals} 个终端`)
    expect(panel.textContent).toContain("12.50 Mbit/s")
    // The load is a meter a reader can measure, not a colour alone.
    const load = within(panel).getByRole("meter", { name: "PRB 负载" })
    expect(Number(load.getAttribute("aria-valuenow"))).toBe(Math.round(station.prb_utilization * 100))
    expect(panel.textContent).toContain(`${Math.round(station.prb_utilization * 100)}%`)
  })

  it("says who computed its numbers: the engine, in this run, and not an estimate", () => {
    const station = frame.stations[0]
    if (station === undefined) {
      throw new Error("no station")
    }
    render(<StationInspector sample={station} onLocate={() => undefined} onDrillDown={() => undefined} />)

    // The record's Q4: every metric says who computed it, in the back end's words.
    expect(screen.getByRole("note", { name: "数据来源" }).textContent).toContain("仿真引擎")
    expect(screen.getByRole("note", { name: "数据来源" }).textContent).toContain("不是估算")
  })

  it("says a station is off, and carries nothing in the window", () => {
    const off = playbackFrameFixture(320, shape).stations[1]
    if (off === undefined || off.online) {
      throw new Error("the station was not off")
    }
    render(<StationInspector sample={off} onLocate={() => undefined} onDrillDown={() => undefined} />)

    const panel = screen.getByRole("region", { name: "基站详情" })
    expect(within(panel).getByText("离线")).toBeDefined()
    expect(within(panel).getByRole("meter", { name: "PRB 负载" }).getAttribute("aria-valuenow")).toBe("0")
  })

  it("leads to the station in the view, and into its slots", () => {
    const station = frame.stations[0]
    if (station === undefined) {
      throw new Error("no station")
    }
    const onLocate = vi.fn()
    const onDrillDown = vi.fn()
    render(<StationInspector sample={station} onLocate={onLocate} onDrillDown={onDrillDown} />)

    fireEvent.click(screen.getByRole("button", { name: "在视图中定位" }))
    fireEvent.click(screen.getByRole("button", { name: "查看逐时隙明细" }))

    expect(onLocate).toHaveBeenCalledWith(station.node_id)
    expect(onDrillDown).toHaveBeenCalledTimes(1)
  })

  it("reads a load that is not a whole number of per cent honestly, to the nearest per cent", () => {
    const station = { ...frame.stations[0]!, prb_utilization: 0.425 }
    render(<StationInspector sample={station} onLocate={() => undefined} onDrillDown={() => undefined} />)

    expect(screen.getByRole("region", { name: "基站详情" }).textContent).toContain("43%")
  })
})

describe("the stations of the window as a table", () => {
  it("lists each station with its state, its traffic and its load as a bar", () => {
    render(<StationTable samples={frame.stations} selectedNodeId={null} onSelect={() => undefined} onLocate={() => undefined} />)

    const table = screen.getByRole("table", { name: "基站列表" })
    const rows = within(table).getAllByRole("row")
    expect(rows).toHaveLength(4)
    expect(within(table).getAllByRole("columnheader").map((header) => header.textContent)).toEqual([
      "基站",
      "状态",
      "接入终端",
      "下行吞吐",
      "上行吞吐",
      "PRB 负载",
    ])
    expect(within(table).getAllByRole("meter", { name: /PRB 负载/ })).toHaveLength(3)
    expect(within(table).getByText("gnb-03")).toBeDefined()
  })

  it("chooses a station when its row is chosen, and marks the one chosen", () => {
    const onSelect = vi.fn()
    const onLocate = vi.fn()
    const { rerender } = render(
      <StationTable samples={frame.stations} selectedNodeId={null} onSelect={onSelect} onLocate={onLocate} />,
    )

    fireEvent.click(screen.getByRole("button", { name: "选择 gnb-02" }))
    expect(onSelect).toHaveBeenCalledWith("gnb-02")

    rerender(<StationTable samples={frame.stations} selectedNodeId="gnb-02" onSelect={onSelect} onLocate={onLocate} />)
    expect(screen.getByRole("row", { name: /gnb-02/ }).getAttribute("aria-selected")).toBe("true")

    fireEvent.click(screen.getByRole("button", { name: "定位 gnb-02" }))
    expect(onLocate).toHaveBeenCalledWith("gnb-02")
  })

  it("says there is no station in the window when there is none", () => {
    render(<StationTable samples={[]} selectedNodeId={null} onSelect={() => undefined} onLocate={() => undefined} />)

    expect(screen.getByText("这个窗口没有基站。")).toBeDefined()
    expect(screen.queryByRole("table")).toBeNull()
  })
})
