import { fireEvent, render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { ParamControls } from "./ParamControls"
import { defaultValuesOf, optionValueOf, paramControlOf, paramControlsOf } from "./paramSchema"
import type { SelectControl } from "./paramSchema"

/**
 * The controls drawn from an algorithm's parameter schema (feature 53). A schema comes from a
 * plugin its author registered, so it may say anything a JSON Schema allows: choices that are
 * numbers or yes-or-no values, bounds that contradict each other, or no usable bound at all. What
 * the page sends back must be what the schema declared.
 */

const select = (name: string, property: unknown): SelectControl => {
  const control = paramControlOf(name, property)
  if (control === null || control.kind !== "select") {
    throw new Error(`${name} is not drawn as a choice`)
  }
  return control
}

const number = (name: string, property: unknown) => {
  const control = paramControlOf(name, property)
  if (control === null || control.kind !== "number") {
    throw new Error(`${name} is not drawn as a number`)
  }
  return control
}

describe("a choice among a few", () => {
  it("keeps the type of each choice, so that a number or a yes-or-no is sent as the schema declares it", () => {
    expect(select("order", { type: "integer", enum: [1, 2, 3], default: 2 })).toMatchObject({
      kind: "select",
      options: [1, 2, 3],
      defaultValue: 2,
    })
    expect(select("on", { type: "boolean", enum: [true, false], default: false })).toMatchObject({
      options: [true, false],
      defaultValue: false,
    })
    // A text choice is as it was.
    expect(select("sampler", { type: "string", enum: ["euler", "dopri5"], default: "euler" })).toMatchObject({
      options: ["euler", "dopri5"],
      defaultValue: "euler",
    })
  })

  it("takes the first choice where the default is not one of the choices, or is of another type", () => {
    expect(select("sampler", { enum: ["euler", "dopri5"], default: "rk4" }).defaultValue).toBe("euler")
    expect(select("mode", { enum: ["a", "b"] }).defaultValue).toBe("a")
    expect(select("order", { enum: [1, 2], default: "1" }).defaultValue).toBe(1)
  })

  it("tells two choices apart in the page where they read the same", () => {
    const control = select("odd", { enum: [1, "1"] })
    const [asNumber, asText] = control.options
    expect(optionValueOf(control, asNumber as number)).not.toBe(optionValueOf(control, asText as string))
  })

  it("sends the choice back with its type when a person chooses it", () => {
    const controls = paramControlsOf({
      type: "object",
      properties: {
        order: { type: "integer", enum: [1, 2, 3], default: 2 },
        on: { type: "boolean", enum: [true, false], default: true },
        sampler: { type: "string", enum: ["euler", "dopri5"], default: "euler" },
      },
    })
    const sent: [string, unknown][] = []
    render(<ParamControls controls={controls} values={defaultValuesOf(controls)} onChange={(name, value) => sent.push([name, value])} />)

    // The browser's own list answers with text; the page answers the algorithm with the schema's value.
    fireEvent.change(screen.getByRole("combobox", { name: "order" }), { target: { value: "3" } })
    fireEvent.change(screen.getByRole("combobox", { name: "on" }), { target: { value: "false" } })
    fireEvent.change(screen.getByRole("combobox", { name: "sampler" }), { target: { value: "dopri5" } })

    expect(sent).toEqual([
      ["order", 3],
      ["on", false],
      ["sampler", "dopri5"],
    ])
  })
})

describe("the bounds of a number", () => {
  it("are the schema's own where they hold", () => {
    expect(number("frames", { type: "integer", minimum: 1, maximum: 200, default: 12 })).toMatchObject({
      minimum: 1,
      maximum: 200,
      step: 1,
      defaultValue: 12,
    })
    // A bound the schema keeps the value away from is moved by one step.
    expect(number("move_m", { type: "number", exclusiveMinimum: 0, default: 1 })).toMatchObject({ minimum: 0.5, defaultValue: 1 })
    // Of two bounds on one side, the nearer holds.
    expect(number("x", { type: "number", minimum: 0, exclusiveMinimum: 2, maximum: 10 })).toMatchObject({ minimum: 2.05 })
    // A whole number the schema keeps away from its bound moves to the next whole one.
    expect(number("count", { type: "integer", exclusiveMinimum: 2, exclusiveMaximum: 5 })).toMatchObject({ minimum: 3, maximum: 4 })
    expect(number("count", { type: "integer", exclusiveMinimum: 2.5, default: 9 })).toMatchObject({ minimum: 3, maximum: 900, defaultValue: 9 })
  })

  it("fall back to an open range where the schema's bounds contradict each other", () => {
    expect(number("x", { type: "number", minimum: 1e308, maximum: -1e308, default: 5 })).toMatchObject({
      minimum: 0,
      maximum: 500,
      defaultValue: 5,
    })
  })

  it("ignore a bound or a default that is not a finite number", () => {
    expect(number("x", { type: "number", minimum: NaN, maximum: Infinity, default: 2 })).toMatchObject({ minimum: 0, maximum: 200, defaultValue: 2 })
    expect(number("x", { type: "number", default: NaN, minimum: 1 }).defaultValue).toBe(1)
    expect(number("x", { type: "number", default: "7", minimum: 2, maximum: 8 }).defaultValue).toBe(2)
  })

  it("end in finite numbers however large the default is", () => {
    for (const property of [{ type: "number", default: 1e308 }, { type: "number", default: -1e308 }, { type: "number", minimum: -1e308 }]) {
      const control = number("x", property)
      expect(Number.isFinite(control.minimum)).toBe(true)
      expect(Number.isFinite(control.maximum)).toBe(true)
      expect(Number.isFinite(control.step)).toBe(true)
      expect(control.minimum).toBeLessThanOrEqual(control.maximum)
      expect(control.minimum).toBeLessThanOrEqual(control.defaultValue)
      expect(control.defaultValue).toBeLessThanOrEqual(control.maximum)
    }
  })
})
