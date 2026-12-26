import { render, screen, within } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { LegendColorbar } from "./LegendColorbar"

describe("a legend colorbar", () => {
  it.each([
    ["rsrp", "RSRP 色标（dBm）", ["弱", "-110", "-90", "-70", "强"]],
    ["sinr", "SINR 色标（dB）", ["差", "0", "15", "30", "好"]],
    ["prb", "PRB 负载色标", ["空闲", "0%", "50%", "100%", "满载"]],
    ["delta", "覆盖差值色标（dB）", ["变差", "-10", "持平", "0", "变好", "+10"]],
  ] as const)("names the %s scale and what each of its ends means", (scale, name, words) => {
    render(<LegendColorbar scale={scale} />)

    const legend = screen.getByRole("group", { name })
    for (const word of words) {
      expect(legend.textContent).toContain(word)
    }
  })

  it("names the scale of a throughput field by the top a page gives it", () => {
    render(<LegendColorbar scale="throughput" maxMbps={40} />)

    const legend = screen.getByRole("group", { name: "吞吐量色标（Mbit/s）" })
    expect(legend.textContent).toContain("0")
    expect(legend.textContent).toContain("20")
    expect(legend.textContent).toContain("40")
  })

  it("gives each confidence level its own word and mark, so that the colour is never the only sign", () => {
    render(<LegendColorbar scale="confidence" />)

    const legend = screen.getByRole("group", { name: "置信级别" })
    const levels = within(legend).getAllByRole("listitem")
    expect(levels.map((level) => level.textContent)).toEqual([
      "实测回放",
      "混合校准",
      "模型假定",
      "外推或回退",
    ])
    for (const level of levels) {
      expect(level.querySelector("svg")).not.toBeNull()
    }
  })
})
