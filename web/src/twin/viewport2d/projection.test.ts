import { describe, expect, it } from "vitest"
import { fitView, screenToVenue, venueToScreen, zoomAt } from "./projection"

const bounds = { minX: 0, maxX: 40, minY: 0, maxY: 24, minZ: 0, maxZ: 4 }

describe("the view of a place in two dimensions", () => {
  it("fits the whole place inside the viewport, as large as it goes, with a margin", () => {
    const view = fitView(bounds, 800, 600)

    expect(view.centerX).toBe(20)
    expect(view.centerY).toBe(12)
    // 720 px for 40 m, or 540 px for 24 m: the tighter of the two, with nothing cut off.
    expect(view.scale).toBe(720 / 40)
    const corner = venueToScreen(view, 0, 24, 800, 600)
    expect(corner).toEqual([800 / 2 - 20 * view.scale, 600 / 2 - 12 * view.scale])
  })

  it("goes from the place's metres to the viewport's pixels and back", () => {
    const view = { centerX: 20, centerY: 12, scale: 10 }
    const [x, y] = venueToScreen(view, 25, 15, 800, 600)

    // Right of the centre, and above it: north is up.
    expect([x, y]).toEqual([450, 270])
    expect(screenToVenue(view, x, y, 800, 600)).toEqual([25, 15])
  })

  it("zooms about the point under the pointer, which stays where it is", () => {
    const view = { centerX: 20, centerY: 12, scale: 10 }
    const under = [530, 270] as const

    const zoomed = zoomAt(view, 2, under[0], under[1], 800, 600)

    expect(zoomed.scale).toBe(20)
    expect(venueToScreen(zoomed, ...screenToVenue(view, under[0], under[1], 800, 600), 800, 600)).toEqual([530, 270])
  })

  it("keeps a view that shows nothing at arm's length: it neither vanishes nor runs away", () => {
    const view = { centerX: 20, centerY: 12, scale: 10 }

    expect(zoomAt(view, 0, 400, 300, 800, 600).scale).toBeGreaterThan(0)
    expect(zoomAt(view, 1e9, 400, 300, 800, 600).scale).toBeLessThan(Infinity)
    expect(fitView(bounds, 0, 0).scale).toBeGreaterThan(0)
  })
})
