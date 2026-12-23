import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { SinrOverTimeLineChart, summarizeSinrSeries } from "./SinrOverTimeLineChart"

// Loading ECharts into the simulated browser is heavy, and this machine serves
// other work: five seconds is not always enough for one test.
vi.setConfig({ testTimeout: 15000 })

describe("summarizeSinrSeries", () => {
  it("summarizes each series: how many points, when, and the smallest, largest and mean SINR", () => {
    const summaries = summarizeSinrSeries({
      delivered: [
        [0, 10],
        [1, 12],
        [2, 8],
      ],
      lost: [[0.5, 2]],
    })
    expect(summaries).toEqual([
      {
        key: "delivered",
        name: "已送达",
        points: 3,
        firstTimeS: 0,
        lastTimeS: 2,
        minSinrDb: 8,
        maxSinrDb: 12,
        meanSinrDb: 10,
      },
      {
        key: "lost",
        name: "丢失",
        points: 1,
        firstTimeS: 0.5,
        lastTimeS: 0.5,
        minSinrDb: 2,
        maxSinrDb: 2,
        meanSinrDb: 2,
      },
    ])
  })

  it("summarizes an empty series as nothing measured", () => {
    const summaries = summarizeSinrSeries({ delivered: [], lost: [] })
    expect(summaries).toEqual([
      {
        key: "delivered",
        name: "已送达",
        points: 0,
        firstTimeS: null,
        lastTimeS: null,
        minSinrDb: null,
        maxSinrDb: null,
        meanSinrDb: null,
      },
      {
        key: "lost",
        name: "丢失",
        points: 0,
        firstTimeS: null,
        lastTimeS: null,
        minSinrDb: null,
        maxSinrDb: null,
        meanSinrDb: null,
      },
    ])
  })
})

describe("the SINR-over-time line chart", () => {
  it("draws the chart from the gateway's pairs and shows the same values as a table", () => {
    render(
      <SinrOverTimeLineChart
        data={{
          delivered: [
            [0, 10],
            [1, 12],
            [2, 8],
          ],
          lost: [[0.5, 2]],
        }}
      />,
    )

    expect(screen.getByRole("img", { name: "SINR 随时间变化折线图" })).toBeDefined()

    const table = screen.getByRole("table", { name: "SINR 随时间变化" })
    const deliveredRow = screen.getByRole("row", { name: /已送达/ })
    expect(deliveredRow.textContent).toContain("3")
    expect(deliveredRow.textContent).toContain("10 dB") // the mean
    const lostRow = screen.getByRole("row", { name: /丢失/ })
    expect(lostRow.textContent).toContain("2 dB")
    // The table carries the whole shape, not only the mean.
    expect(table.textContent).toContain("8 dB") // the delivered minimum
    expect(table.textContent).toContain("12 dB") // the delivered maximum
  })

  it("says so when no packet carried a measured SINR", () => {
    render(<SinrOverTimeLineChart data={{ delivered: [], lost: [] }} />)
    expect(screen.getByRole("heading", { name: "没有 SINR 记录" })).toBeDefined()
    expect(screen.queryByRole("table")).toBeNull()
    expect(screen.queryByRole("img")).toBeNull()
  })
})
