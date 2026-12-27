import { describe, expect, it } from "vitest"
import { facadeFamilyOf, facadeStyleOf, facadeTilesOf, hashOf, paintFacade, windowShareOf } from "./facades"
import type { FacadeDrawing } from "./facades"

/** A drawing that keeps what was painted on it. */
class Recording implements FacadeDrawing {
  fillStyle = ""
  strokeStyle = ""
  lineWidth = 1
  readonly rects: { readonly x: number; readonly y: number; readonly width: number; readonly height: number; readonly style: string }[] = []
  readonly frames: { readonly width: number; readonly height: number; readonly style: string }[] = []
  fillRect(x: number, y: number, width: number, height: number): void {
    this.rects.push({ x, y, width, height, style: this.fillStyle })
  }
  strokeRect(_x: number, _y: number, width: number, height: number): void {
    this.frames.push({ width, height, style: this.strokeStyle })
  }
}

describe("how a wall is divided", () => {
  it("into floors about 3.8 m high and columns of windows about 1.85 m wide, each a whole number", () => {
    expect(facadeTilesOf(7.4, 19)).toEqual({ columns: 4, floors: 5, columnM: 1.85, floorM: 3.8 })
    expect(facadeTilesOf(3.7, 3.8)).toMatchObject({ columns: 2, floors: 1 })
    // A wall the size of neither keeps whole floors and columns, each a little off the drawn size.
    expect(facadeTilesOf(11.1, 7.2)).toMatchObject({ columns: 6, floors: 2, floorM: 3.6 })
    // A narrow pier still shows one column and one floor, not none.
    expect(facadeTilesOf(0.5, 2)).toMatchObject({ columns: 1, floors: 1 })
  })
})

describe("what a facade is made of", () => {
  it("follows the material the venue names, and a material the scene does not know is drawn as concrete", () => {
    expect(facadeFamilyOf("glass")).toBe("glass")
    expect(facadeFamilyOf("metal")).toBe("metal")
    expect(facadeFamilyOf("wood")).toBe("wood")
    expect(facadeFamilyOf("concrete")).toBe("concrete")
    expect(facadeFamilyOf("steel")).toBe("metal")
    expect(facadeFamilyOf("brick")).toBe("concrete")
    expect(facadeFamilyOf("")).toBe("concrete")
  })

  it("takes one of its material's variants by the building's own name, and always the same one", () => {
    expect(facadeStyleOf("glass", "bldg-a")).toBe(facadeStyleOf("glass", "bldg-a"))
    expect(facadeStyleOf("glass", "tower")).toMatch(/^glass/)
    expect(facadeStyleOf("wood", "shed")).toBe("wood")
    // A street of concrete buildings is not one grey slab: among many, more than one variant appears.
    const looks = new Set(Array.from({ length: 40 }, (_, index) => facadeStyleOf("concrete", `bldg-${index}`)))
    expect(looks.size).toBeGreaterThan(1)
    for (const look of looks) {
      expect(look).toMatch(/^concrete/)
    }
    expect(hashOf("bldg-a")).toBe(hashOf("bldg-a"))
    expect(hashOf("bldg-a")).not.toBe(hashOf("bldg-b"))
  })
})

describe("one tile of a facade", () => {
  it("of glass is mostly window, and one of concrete has a window set into it", () => {
    expect(windowShareOf("glass")).toBeGreaterThan(0.7)
    expect(windowShareOf("concrete")).toBeLessThan(0.4)
    expect(windowShareOf("concrete-band")).toBeGreaterThan(windowShareOf("concrete"))
  })

  it("is painted as a square with its window framed and divided by mullions, and a joint at the floor line", () => {
    const drawing = new Recording()
    paintFacade(drawing, "concrete", 256)
    // The wall under everything.
    expect(drawing.rects[0]).toEqual({ x: 0, y: 0, width: 256, height: 256, style: expect.stringMatching(/^#/) })
    // One window, framed.
    expect(drawing.frames).toHaveLength(1)
    expect(drawing.frames[0]?.width).toBeCloseTo(0.6 * 256, 6)
    expect(drawing.frames[0]?.height).toBeCloseTo(0.48 * 256, 6)
    // Mullions across the middle of the window, both ways.
    const mullions = drawing.rects.filter((rect) => rect.style === drawing.frames[0]?.style)
    expect(mullions.length).toBeGreaterThanOrEqual(2)
    // The joint at the floor line runs the whole width, at the bottom.
    const joint = drawing.rects[drawing.rects.length - 1]
    expect(joint?.y).toBeGreaterThan(256 - 8)
    expect(joint?.width).toBe(256)
  })

  it("of wood is painted in timber colours, and of metal in metal ones", () => {
    const wood = new Recording()
    paintFacade(wood, "wood", 64)
    const metal = new Recording()
    paintFacade(metal, "metal", 64)
    expect(wood.rects[0]?.style).not.toBe(metal.rects[0]?.style)
  })
})
