/**
 * The controls a page draws for an algorithm's parameters, made from the algorithm's own schema.
 *
 * An algorithm's manifest describes its parameters as a JSON Schema (`param_schema` of its entry
 * in the registry), and the registry refuses a parameter the schema does not name. So the page
 * draws one control per property of that schema and sends nothing else: an algorithm registered
 * tomorrow, with parameters nobody has heard of, gets its controls without the console changing.
 *
 * A number becomes a slider between the bounds the schema gives. Where the schema gives no bound
 * on one side, the slider still needs one: it is set from the parameter's default, far enough out
 * never to hold back a useful value — and the field beside the slider takes any number at all.
 */

export interface NumberControl {
  readonly kind: "number"
  readonly name: string
  readonly description: string
  /** The least value the slider offers. */
  readonly minimum: number
  /** The greatest value the slider offers. */
  readonly maximum: number
  readonly step: number
  readonly defaultValue: number
}

export interface SelectControl {
  readonly kind: "select"
  readonly name: string
  readonly description: string
  readonly options: readonly string[]
  readonly defaultValue: string
}

export interface TextControl {
  readonly kind: "text"
  readonly name: string
  readonly description: string
  readonly defaultValue: string
}

export interface BooleanControl {
  readonly kind: "boolean"
  readonly name: string
  readonly description: string
  readonly defaultValue: boolean
}

/** One parameter of an algorithm and the control it is drawn as. */
export type ParamControl = NumberControl | SelectControl | TextControl | BooleanControl

/** The parameters of a schema, in the order it names them. */
export type ParamValues = Readonly<Record<string, unknown>>

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value)

/** The JSON type a property declares: its own, or the first of several that is not null. */
function typeOf(property: Record<string, unknown>): string | null {
  const declared = property["type"]
  if (typeof declared === "string") {
    return declared
  }
  if (Array.isArray(declared)) {
    return declared.find((kind): kind is string => typeof kind === "string" && kind !== "null") ?? null
  }
  return null
}

/** A step that gives a slider about two hundred stops, rounded to one a person can read. */
function stepFor(range: number): number {
  if (!(range > 0) || !Number.isFinite(range)) {
    return 1
  }
  const raw = range / 200
  const magnitude = 10 ** Math.floor(Math.log10(raw))
  return [1, 2, 5, 10].map((multiple) => multiple * magnitude).find((step) => step >= raw) ?? magnitude
}

function numberControl(name: string, property: Record<string, unknown>, whole: boolean): NumberControl {
  const declaredDefault = property["default"]
  const fallbackDefault = typeof property["exclusiveMinimum"] === "number" || typeof property["minimum"] === "number" ? 1 : 0
  const defaultValue = typeof declaredDefault === "number" && Number.isFinite(declaredDefault) ? declaredDefault : fallbackDefault
  const lower = typeof property["minimum"] === "number" ? property["minimum"] : null
  const upper = typeof property["maximum"] === "number" ? property["maximum"] : null
  const exclusiveLower = typeof property["exclusiveMinimum"] === "number" ? property["exclusiveMinimum"] : null
  const exclusiveUpper = typeof property["exclusiveMaximum"] === "number" ? property["exclusiveMaximum"] : null
  // A side the schema leaves open runs to a hundred times the default (or from zero, below).
  const least = lower ?? exclusiveLower ?? (upper !== null && upper < 0 ? upper - 100 : 0)
  const most = upper ?? exclusiveUpper ?? Math.max(defaultValue, 1) * 100
  const step = whole ? 1 : stepFor(most - least)
  const minimum = least + (lower === null && exclusiveLower !== null ? step : 0)
  const maximum = most - (upper === null && exclusiveUpper !== null ? step : 0)
  return {
    kind: "number",
    name,
    description: descriptionOf(property),
    minimum,
    maximum: Math.max(maximum, minimum),
    step,
    defaultValue: Math.min(Math.max(defaultValue, minimum), Math.max(maximum, minimum)),
  }
}

function descriptionOf(property: Record<string, unknown>): string {
  const description = property["description"]
  return typeof description === "string" ? description : ""
}

/** One control, from one property of a schema. */
export function paramControlOf(name: string, property: unknown): ParamControl | null {
  if (!isRecord(property)) {
    return null
  }
  const choices = property["enum"]
  if (Array.isArray(choices) && choices.length > 0) {
    const options = choices.map((choice) => String(choice))
    const declaredDefault = property["default"]
    return {
      kind: "select",
      name,
      description: descriptionOf(property),
      options,
      defaultValue: typeof declaredDefault === "string" || typeof declaredDefault === "number" ? String(declaredDefault) : (options[0] ?? ""),
    }
  }
  const type = typeOf(property) ?? (typeof property["default"] === "boolean" ? "boolean" : typeof property["default"] === "number" ? "number" : null)
  if (type === "integer") {
    return numberControl(name, property, true)
  }
  if (type === "number") {
    return numberControl(name, property, false)
  }
  if (type === "boolean") {
    return { kind: "boolean", name, description: descriptionOf(property), defaultValue: property["default"] === true }
  }
  const declaredDefault = property["default"]
  return { kind: "text", name, description: descriptionOf(property), defaultValue: typeof declaredDefault === "string" ? declaredDefault : "" }
}

/** Every control a parameter schema draws, in the order the schema names its properties. */
export function paramControlsOf(schema: Readonly<Record<string, unknown>>): readonly ParamControl[] {
  const properties = schema["properties"]
  if (!isRecord(properties)) {
    return []
  }
  return Object.entries(properties).flatMap(([name, property]) => {
    const control = paramControlOf(name, property)
    return control === null ? [] : [control]
  })
}

/** The values the controls hold before a person touches them: each parameter's default. */
export function defaultValuesOf(controls: readonly ParamControl[]): Record<string, unknown> {
  return Object.fromEntries(controls.map((control) => [control.name, control.defaultValue]))
}

/** A number on the slider's stops, and no further than its bounds: what the slider shows for a value. */
export function onSlider(control: NumberControl, value: unknown): number {
  const number = typeof value === "number" && Number.isFinite(value) ? value : control.defaultValue
  const stops = Math.round((number - control.minimum) / control.step)
  return Math.min(Math.max(control.minimum + stops * control.step, control.minimum), control.maximum)
}

/** A number as a slider writes it, without the noise of binary rounding: 0.30000000000000004 reads as 0.3. */
export function sliderValue(control: NumberControl, value: unknown): string {
  const shown = onSlider(control, value)
  return String(Number(shown.toPrecision(12)))
}
