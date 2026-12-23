import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { FailureReasonBarChart, failureReasonLabel } from "./FailureReasonBarChart"

// Loading ECharts into the simulated browser is heavy, and this machine serves
// other work: five seconds is not always enough for one test.
vi.setConfig({ testTimeout: 15000 })

describe("failureReasonLabel", () => {
  it("names the platform's unified failure reasons in Chinese", () => {
    expect(failureReasonLabel("LOW_SINR")).toBe("SINR 过低")
    expect(failureReasonLabel("NO_ROUTE")).toBe("无路由")
  })
  it("shows a reason it does not know as the code the gateway sent", () => {
    expect(failureReasonLabel("SOMETHING_NEW")).toBe("SOMETHING_NEW")
  })
})

describe("the failure-reason bar chart", () => {
  it("draws the chart from the gateway's counts and shows the same values as a table", () => {
    render(
      <FailureReasonBarChart
        data={[
          { reason: "LOW_SINR", count: 12 },
          { reason: "NO_ROUTE", count: 5 },
        ]}
      />,
    )

    // The chart itself: a region the library draws into (jsdom draws nothing).
    expect(screen.getByRole("img", { name: "失败原因分布柱状图" })).toBeDefined()

    // The text alternative: a table of the same values.
    const table = screen.getByRole("table", { name: "失败原因分布" })
    expect(table.textContent).toContain("SINR 过低")
    expect(table.textContent).toContain("12")
    expect(table.textContent).toContain("无路由")
    expect(table.textContent).toContain("5")
    expect(screen.queryByText("SOMETHING_NEW")).toBeNull()
  })

  it("names a reason it does not know by its code", () => {
    render(<FailureReasonBarChart data={[{ reason: "SOMETHING_NEW", count: 2 }]} />)
    const table = screen.getByRole("table", { name: "失败原因分布" })
    expect(table.textContent).toContain("SOMETHING_NEW")
  })

  it("groups thousands in the counts", () => {
    render(<FailureReasonBarChart data={[{ reason: "CRC_FAILED", count: 12345 }]} />)
    expect(screen.getByRole("table", { name: "失败原因分布" }).textContent).toContain("12,345")
  })

  it("says so when nothing failed, instead of drawing an empty chart", () => {
    render(<FailureReasonBarChart data={[]} />)
    expect(screen.getByRole("heading", { name: "没有失败的数据包" })).toBeDefined()
    expect(screen.queryByRole("table")).toBeNull()
    expect(screen.queryByRole("img")).toBeNull()
  })
})
