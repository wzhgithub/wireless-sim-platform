/**
 * How the console writes a metric: the shared formatting every result view uses,
 * so the same number reads the same way on the job's page, the run's page and
 * the experiment's comparison table. Every function answers plain text — never
 * a React element — so tables, charts and tests can share it, and none of them
 * reads the clock or the locale: the shapes are the same on every machine.
 */

/** The kinds of value a result view shows, one formatting each. */
export type MetricKind = "count" | "ratio" | "dbm" | "db" | "seconds" | "utc_time" | "text"

const DASH = "—"

/** Groups the digits of a whole number in thousands: 12345 becomes "12,345". */
export function formatCount(value: number): string {
  const whole = Math.round(Math.abs(value)).toString()
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",")
  return value < 0 ? `-${grouped}` : grouped
}

/** Shows a share as a percentage with one decimal, dropping a trailing zero. */
export function formatRatio(value: number): string {
  const rounded = Math.round(value * 1000) / 10
  const text = Number.isInteger(rounded) ? rounded.toString() : rounded.toFixed(1)
  return `${text}%`
}

/** Rounds to two decimals and trims the trailing zeros: the way a measured value reads. */
function formatMeasured(value: number, unit: string): string {
  return `${Number(value.toFixed(2)).toString()} ${unit}`
}

/** Shows a power in dBm; nothing measured is a dash. */
export function formatDbm(value: number | null | undefined): string {
  return value === null || value === undefined ? DASH : formatMeasured(value, "dBm")
}

/** Shows a SINR in dB; nothing measured is a dash. */
export function formatDb(value: number | null | undefined): string {
  return value === null || value === undefined ? DASH : formatMeasured(value, "dB")
}

/** Shows a point of simulation time in seconds. */
export function formatSeconds(value: number): string {
  return `${Number(value.toFixed(2)).toString()} s`
}

/**
 * Shows an instant the gateway wrote, in the time zone of the person reading the console.
 *
 * The gateway writes an instant in UTC, with a trailing `Z`; the console shows it as the
 * reader's own local time, to the second. A time written without a zone (a time of the
 * simulation, which is the same for every reader) is shown as it was written, and so is text
 * the browser cannot read as a time: never a blank where a time should be.
 */
export function formatUtcTime(iso: string): string {
  if (!/(?:Z|[+-]\d{2}:?\d{2})$/i.test(iso)) {
    const zoned = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})/.exec(iso)
    return zoned === null ? iso : `${zoned[1]} ${zoned[2]}`
  }
  const moment = new Date(iso)
  if (Number.isNaN(moment.getTime())) {
    return iso
  }
  const pad = (value: number): string => String(value).padStart(2, "0")
  return (
    `${moment.getFullYear()}-${pad(moment.getMonth() + 1)}-${pad(moment.getDate())} ` +
    `${pad(moment.getHours())}:${pad(moment.getMinutes())}:${pad(moment.getSeconds())}`
  )
}

/** Shows one written knob value the way it was written: numbers, flags, text, structures. */
export function formatKnobValue(value: unknown): string {
  if (typeof value === "string") {
    return value
  }
  if (value === undefined) {
    return DASH
  }
  if (typeof value === "number" || typeof value === "boolean" || value === null) {
    return String(value)
  }
  return JSON.stringify(value)
}

/** One value in the kind a column asked for; a value that is not there is a dash. */
export function formatMetric(kind: MetricKind, value: number | string | null | undefined): string {
  if (kind === "text") {
    return value === null || value === undefined ? DASH : String(value)
  }
  if (kind === "utc_time") {
    return value === null || value === undefined ? DASH : formatUtcTime(String(value))
  }
  if (value === null || value === undefined) {
    return DASH
  }
  const number = Number(value)
  if (kind === "count") {
    return formatCount(number)
  }
  if (kind === "ratio") {
    return formatRatio(number)
  }
  if (kind === "dbm") {
    return formatDbm(number)
  }
  if (kind === "db") {
    return formatDb(number)
  }
  return formatSeconds(number)
}
