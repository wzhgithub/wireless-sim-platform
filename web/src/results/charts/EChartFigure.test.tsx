import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { EChartFigure } from "./EChartFigure"

// Loading ECharts into the simulated browser is heavy, and this machine serves
// other work: five seconds is not always enough for one test.
vi.setConfig({ testTimeout: 15000 })

/**
 * ECharts renders into a canvas element it creates itself, which is what the
 * gateway's content security policy allows. jsdom draws nothing, so these tests
 * only hold the library to: no crash without a canvas, and a labelled region.
 */
describe("the chart figure the library draws into", () => {
  it("renders a labelled region and survives a browser that cannot draw", () => {
    render(<EChartFigure option={{ series: [] }} ariaLabel="测试图" />)
    expect(screen.getByRole("img", { name: "测试图" })).toBeDefined()
  })
})
