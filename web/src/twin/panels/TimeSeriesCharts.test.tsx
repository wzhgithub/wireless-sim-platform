import { fireEvent, render, screen, within } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { OCCLUSION, playbackFrameFixture, playbackMetaFixture, terminalSampleFixture } from "../api/twinFixtures"
import { compactWindow } from "../playback/frameStore"
import { TimeSeriesCharts } from "./TimeSeriesCharts"

const shape = { stationCount: 2, terminalCount: 6 }
const meta = playbackMetaFixture(shape)
/** The windows from 19 s to 26 s of the run, as the store keeps them. */
const points = Array.from({ length: 70 }, (_, index) => compactWindow(playbackFrameFixture(190 + index, shape), meta))

/** The left edge of the plot and its width, in the chart's own units, as the chart lays them out. */
const PLOT_LEFT = 44
const PLOT_WIDTH = 544
const xOf = (seconds: number): number => PLOT_LEFT + ((seconds - 19) / 7) * PLOT_WIDTH

describe("the curves of a run over time", () => {
  it("draws each chart with its table of values beside it", () => {
    render(<TimeSeriesCharts points={points} meta={meta} simTimeS={20} nodeId="gnb-01" onSeek={() => undefined} />)

    expect(screen.getAllByRole("table")).toHaveLength(4)
  })

  it("draws as a dock has room for it where a page asks: the curves alone, one to a line, each with its events and its playhead", () => {
    render(<TimeSeriesCharts compact points={points} meta={meta} simTimeS={22} nodeId="gnb-01" onSeek={() => undefined} />)

    expect(screen.getAllByRole("img").map((chart) => chart.getAttribute("aria-label"))).toEqual(["全网平均 SINR", "下行吞吐", "上行吞吐", "PRB 利用率"])
    expect(screen.queryAllByRole("table")).toHaveLength(0)
    for (const chart of screen.getAllByRole("img")) {
      expect(chart.querySelector("[data-playhead]")).not.toBeNull()
      expect(chart.querySelector("[data-event-kind]")).not.toBeNull()
    }
    // The readout under the curves is still there, for a measure at any moment.
    expect(screen.getByRole("status", { name: "图表读数" })).toBeDefined()
  })

  it("draws the network's mean SINR, and each measure of the chosen terminal, on a chart of its own", () => {
    render(<TimeSeriesCharts points={points} meta={meta} simTimeS={20} nodeId="ue-002" onSeek={() => undefined} />)

    const charts = screen.getAllByRole("img").map((chart) => chart.getAttribute("aria-label"))
    expect(charts).toEqual(["全网平均 SINR", "RSRP", "SINR", "有效吞吐", "队列深度"])
  })

  it("draws a station's traffic and its load on a chart of its own", () => {
    render(<TimeSeriesCharts points={points} meta={meta} simTimeS={20} nodeId="gnb-01" onSeek={() => undefined} />)

    expect(screen.getAllByRole("img").map((chart) => chart.getAttribute("aria-label"))).toEqual([
      "全网平均 SINR",
      "下行吞吐",
      "上行吞吐",
      "PRB 利用率",
    ])
  })

  it("never puts two measures on one chart", () => {
    render(<TimeSeriesCharts points={points} meta={meta} simTimeS={20} nodeId="ue-002" onSeek={() => undefined} />)

    for (const chart of screen.getAllByRole("img")) {
      expect(chart.querySelectorAll("[data-series]")).toHaveLength(1)
    }
  })

  it("keeps the line of the playhead in step with the run's time on every chart", () => {
    render(<TimeSeriesCharts points={points} meta={meta} simTimeS={22} nodeId="ue-002" onSeek={() => undefined} />)

    for (const chart of screen.getAllByRole("img")) {
      const playhead = chart.querySelector("[data-playhead]")
      expect(Number(playhead?.getAttribute("x1"))).toBeCloseTo(xOf(22), 1)
      expect(Number(playhead?.getAttribute("x2"))).toBeCloseTo(xOf(22), 1)
    }
  })

  it("shades the windows in which the chosen terminal was behind a building", () => {
    render(<TimeSeriesCharts points={points} meta={meta} simTimeS={20} nodeId={OCCLUSION.terminal} onSeek={() => undefined} />)

    const band = screen.getAllByRole("img")[0]?.querySelector("[data-band='occlusion']")
    // Terminal 5 is behind the second building from window 200 to window 240.
    expect(Number(band?.getAttribute("x"))).toBeCloseTo(xOf(20), 1)
    expect(Number(band?.getAttribute("width"))).toBeCloseTo(xOf(24) - xOf(20), 1)
  })

  it("marks every event of the timeline that falls in the charts' time", () => {
    render(<TimeSeriesCharts points={points} meta={meta} simTimeS={20} nodeId="ue-002" onSeek={() => undefined} />)

    // Of the run's five events, the interference at 20 s and the fault at 25 s fall between 19 s and 26 s.
    const marks = within(screen.getAllByRole("img")[0] as HTMLElement).getAllByRole("button")
    expect(marks.map((mark) => mark.getAttribute("data-event-kind"))).toEqual(["interference", "fault"])
    expect(marks[0]?.getAttribute("aria-label")).toContain("干扰")
  })

  it("gives a table beside each chart with the chart's values, and a dash where nothing was measured", () => {
    render(<TimeSeriesCharts points={points} meta={meta} simTimeS={22.5} nodeId="ue-002" onSeek={() => undefined} />)

    const table = screen.getByRole("table", { name: "RSRP 的数值" })
    expect(within(table).getByRole("columnheader", { name: "时间" })).toBeDefined()
    // The playhead's window is one of the rows, and so is each event in the charts' time.
    const times = within(table).getAllByRole("row").map((row) => row.textContent)
    expect(times.some((time) => time?.includes("00:22.5"))).toBe(true)
    expect(times.some((time) => time?.includes("00:20.0"))).toBe(true)
  })

  it("reads the chosen terminal's own readings, not those of a station or of another terminal", () => {
    render(<TimeSeriesCharts points={points} meta={meta} simTimeS={22.5} nodeId="ue-002" onSeek={() => undefined} />)

    // The playhead is in window 225: the table reads that terminal's RSRP there.
    const rsrp = screen.getByRole("table", { name: "RSRP 的数值" })
    expect(within(rsrp).getByRole("row", { name: /00:22\.5/ }).textContent).toContain(`${terminalSampleFixture(2, 225).rsrp_dbm!.toFixed(1)} dBm`)
    // The stations come first in the run's cast; a reading taken by the terminal's place in the whole cast would be another's.
    expect(within(rsrp).getByRole("row", { name: /00:22\.5/ }).textContent).not.toContain(`${terminalSampleFixture(4, 225).rsrp_dbm!.toFixed(1)} dBm`)
  })

  it("reads out the values under the pointer on every chart at once", () => {
    render(<TimeSeriesCharts points={points} meta={meta} simTimeS={20} nodeId="ue-002" onSeek={() => undefined} />)
    const svg = screen.getAllByRole("img")[0]
    if (svg === undefined) {
      throw new Error("no chart")
    }

    // The pointer a quarter of the way across the plot.
    fireEvent.pointerMove(svg, { clientX: PLOT_LEFT + PLOT_WIDTH / 4, clientY: 40 })

    const readout = screen.getByRole("status", { name: "图表读数" })
    expect(readout.textContent).toContain("20.75")
    expect(readout.textContent).toContain("RSRP")
  })

  it("says so, and draws no chart, while no window has been read", () => {
    render(<TimeSeriesCharts points={[]} meta={meta} simTimeS={0} nodeId={null} onSeek={() => undefined} />)

    expect(screen.getByText("还没有可绘制的窗口。")).toBeDefined()
    expect(screen.queryByRole("img")).toBeNull()
  })
})
