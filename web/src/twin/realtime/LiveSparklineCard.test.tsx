import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { LiveSparklineCard } from "./LiveSparklineCard"

/** The points of the curve a card draws, as its `points` attribute writes them. */
const pointsOf = (title: string): readonly string[] =>
  (screen.getByRole("img", { name: `${title} 迷你曲线` }).querySelector("polyline")?.getAttribute("points") ?? "").split(" ").filter((point) => point !== "")

describe("a reading as a small curve", () => {
  it("draws every value at a point that is a number, as far apart as the values may be", () => {
    render(<LiveSparklineCard title="n1 · speed_mps" values={[1e308, -1e308]} unit="m/s" source={{ kind: "live" }} />)

    const points = pointsOf("n1 · speed_mps")
    expect(points).toHaveLength(2)
    for (const point of points) {
      expect(point).not.toMatch(/NaN|Infinity/)
    }
    // The greatest value is high in the card and the least low: the two do not meet.
    const high = Number(points[0]?.split(",")[1])
    const low = Number(points[1]?.split(",")[1])
    expect(high).toBeLessThan(low)
  })
})
