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
 * Bounds that cannot be used, because one is not a finite number or because they contradict each
 * other, are left out together.
 *
 * A choice among a few keeps the type each choice has in the schema — text, a number or a
 * yes-or-no — since the registry checks what is sent against that schema.
 */

/** What a choice may be: a JSON Schema enumeration holds text, numbers or yes-or-no values. */
export type EnumValue = string | number | boolean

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
  /** The choices as the schema declares them, each with its own type. */
  readonly options: readonly EnumValue[]
  readonly defaultValue: EnumValue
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

const isEnumValue = (value: unknown): value is EnumValue => typeof value === "string" || typeof value === "number" || typeof value === "boolean"

/** The value where it is a finite number, and null where it is anything else. */
const finiteOr = (value: unknown): number | null => (typeof value === "number" && Number.isFinite(value) ? value : null)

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

/** Where a side the schema leaves open ends: a hundred times the default, and the greatest number there is where that is beyond the numbers. */
function openEnd(defaultValue: number): number {
  const scaled = Math.max(defaultValue, 1) * 100
  return Number.isFinite(scaled) ? scaled : Number.MAX_VALUE
}

/** The least and the greatest value the schema lets the parameter take, each null where it names none on that side. */
function boundsOf(property: Record<string, unknown>): { readonly least: number | null; readonly most: number | null; readonly leastIsExclusive: boolean; readonly mostIsExclusive: boolean } {
  const lower = finiteOr(property["minimum"])
  const upper = finiteOr(property["maximum"])
  const exclusiveLower = finiteOr(property["exclusiveMinimum"])
  const exclusiveUpper = finiteOr(property["exclusiveMaximum"])
  // Of an inclusive and an exclusive bound on one side, the nearer holds.
  const least = lower === null ? exclusiveLower : exclusiveLower === null ? lower : Math.max(lower, exclusiveLower)
  const most = upper === null ? exclusiveUpper : exclusiveUpper === null ? upper : Math.min(upper, exclusiveUpper)
  return {
    least,
    most,
    leastIsExclusive: least !== null && exclusiveLower !== null && exclusiveLower === least && (lower === null || exclusiveLower > lower),
    mostIsExclusive: most !== null && exclusiveUpper !== null && exclusiveUpper === most && (upper === null || exclusiveUpper < upper),
  }
}

function numberControl(name: string, property: Record<string, unknown>, whole: boolean): NumberControl {
  const declaredDefault = finiteOr(property["default"])
  const { least, most, leastIsExclusive, mostIsExclusive } = boundsOf(property)
  // Bounds that contradict each other say nothing about the range: both are left out.
  const contradicted = least !== null && most !== null && least > most
  const from = contradicted ? null : least
  const to = contradicted ? null : most
  // A side the schema leaves open runs from zero, or to a hundred times the default (and from a hundred below, where the other end is below zero).
  const leastUsed = from ?? (to !== null && to < 0 ? to - 100 : 0)
  const mostUsed = to ?? openEnd(declaredDefault ?? 1)
  const step = whole ? 1 : stepFor(mostUsed - leastUsed)
  // A bound the schema keeps the value away from is moved by one step, so that the slider offers
  // no value the schema refuses; for a whole number the move is to the next whole one.
  const minimum = from === null ? leastUsed : leastIsExclusive ? (whole ? Math.floor(from) + 1 : from + step) : from
  const maximum = to === null ? mostUsed : mostIsExclusive ? (whole ? Math.ceil(to) - 1 : to - step) : to
  const greatest = Math.max(maximum, minimum)
  // Where the schema gives no default, the slider starts at zero where the range has one, and else at one.
  const fallbackDefault = Math.min(Math.max(leastUsed === 0 ? 0 : 1, minimum), greatest)
  const defaultValue = Math.min(Math.max(declaredDefault ?? fallbackDefault, minimum), greatest)
  return {
    kind: "number",
    name,
    description: descriptionOf(property),
    minimum,
    maximum: greatest,
    step,
    defaultValue,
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
  if (Array.isArray(choices)) {
    const options = choices.filter(isEnumValue)
    if (options.length > 0) {
      // The default is a choice of the enumeration, with the type the schema gives it; any other default is no default.
      const declaredDefault = property["default"]
      return {
        kind: "select",
        name,
        description: descriptionOf(property),
        options,
        defaultValue: isEnumValue(declaredDefault) && options.includes(declaredDefault) ? declaredDefault : (options[0] ?? ""),
      }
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

/** What a choice is known by in the page's own list, where a list knows its options by text: the choice's text, or its place among the choices where two choices read the same. */
export function optionValueOf(control: SelectControl, option: EnumValue): string {
  const text = String(option)
  const place = control.options.indexOf(option)
  return control.options.findIndex((other) => String(other) === text) === place ? text : `#${String(place)}`
}

/** The choice a page's list named by its text, as the schema declares it; null where the list named no choice of this control. */
export function optionAtValue(control: SelectControl, value: string): EnumValue | null {
  return control.options.find((option) => optionValueOf(control, option) === value) ?? null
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
