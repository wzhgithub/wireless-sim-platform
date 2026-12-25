import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { CurveChart } from "./CurvesChart"

/** The points of the line a chart draws, as its `points` attribute writes them. */
const pointsOf = (name: string): readonly string[] =>
  (screen.getByRole("img", { name }).querySelector("polyline")?.getAttribute("points") ?? "").split(" ").filter((point) => point !== "")

describe("a chart of a curve", () => {
  it("draws every reading at a point that is a number, as far apart as the readings may be", () => {
    render(<CurveChart name="far apart" unit="" lines={[{ label: "far apart", origin: "measured", values: [1e308, -1e308, 0] }]} />)

    const points = pointsOf("far apart")
    expect(points).toHaveLength(3)
    for (const point of points) {
      expect(point).not.toMatch(/NaN|Infinity/)
      const [x, y] = point.split(",").map(Number)
      expect(Number.isFinite(x)).toBe(true)
      expect(Number.isFinite(y)).toBe(true)
    }
    // The greatest reading is at the top of the plot and the least at the bottom: the two do not meet.
    const top = Number(points[0]?.split(",")[1])
    const bottom = Number(points[1]?.split(",")[1])
    expect(top).toBeLessThan(bottom)
  })

  it("leaves out a reading that is not a number, and draws the rest", () => {
    render(<CurveChart name="gaps" unit="" lines={[{ label: "gaps", origin: "modelled", values: [1, NaN, 3, Infinity, 5] }]} />)

    expect(pointsOf("gaps")).toHaveLength(3)
  })
})
