import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { ConfidenceBadge } from "./ConfidenceBadge"

describe("a confidence badge", () => {
  it("names the run's confidence level in a word, beside the fact that the engine computed the numbers", () => {
    render(<ConfidenceBadge level="hybrid_calibrated" />)

    const badge = screen.getByRole("note", { name: "数据来源与置信级别" })
    expect(badge.textContent).toContain("混合校准")
    expect(badge.textContent).toContain("引擎计算")
  })

  it("names the engine that computed the numbers when the run says which", () => {
    render(<ConfidenceBadge level="model_assumption" engineBackend="ns3_5g_lena" />)

    expect(screen.getByRole("note", { name: "数据来源与置信级别" }).textContent).toContain("ns-3 + 5G-LENA")
  })

  it("says a number is an estimate, and whether the exact recomputation is queued or running", () => {
    render(
      <>
        <ConfidenceBadge level="model_assumption" source="estimate" />
        <ConfidenceBadge level="model_assumption" source="recomputing" />
      </>,
    )

    expect(screen.getByText("估算中 · 精确重算排队中")).toBeDefined()
    expect(screen.getByText("估算中 · 精确重算运行中")).toBeDefined()
  })

  it("marks a reading that a Live Site reported as it happened", () => {
    render(<ConfidenceBadge level="measured_replay" source="live" />)

    expect(screen.getByText("实测（实时）")).toBeDefined()
  })

  it.each([
    ["measured_replay", "只适用于实测覆盖到的时间与位置"],
    ["hybrid_calibrated", "在实测点附近可信"],
    ["model_assumption", "未经实测校准"],
    ["extrapolated_or_fallback", "已超出模型的适用范围"],
  ] as const)("explains in one sentence what a %s number may be trusted for, on the badge itself", (level, words) => {
    render(<ConfidenceBadge level={level} explain />)

    expect(screen.getByRole("note", { name: "数据来源与置信级别" }).textContent).toContain(words)
  })

  it("keeps the explanation on the badge as its description when it is not written out", () => {
    render(<ConfidenceBadge level="model_assumption" />)

    const badge = screen.getByRole("note", { name: "数据来源与置信级别" })
    expect(badge.getAttribute("title")).toContain("未经实测校准")
    expect(badge.textContent).not.toContain("未经实测校准")
  })

  it("says of an estimate that it is not what the engine computed, and that the engine's result replaces it", () => {
    render(<ConfidenceBadge level="model_assumption" source="estimate" explain />)

    const text = screen.getByRole("note", { name: "数据来源与置信级别" }).textContent ?? ""
    expect(text).toContain("估算")
    expect(text).toContain("精确结果")
    expect(text).toContain("替换")
  })
})
