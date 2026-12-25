/**
 * How the numbers of the twin's later pages are written: a measurement with as many decimals as
 * its leading digits leave room for, and nothing measured as a dash.
 */

const DASH = "—"

/**
 * A number for reading: three significant decimals after its leading digits, and no zero that
 * says nothing — 142.7, 18.4, 7.76, 4.096, 0.25. A whole number is written whole.
 */
export function formatMeasure(value: number): string {
  if (!Number.isFinite(value)) {
    return DASH
  }
  if (Number.isInteger(value)) {
    return String(value)
  }
  // Three decimals after the leading digits, and never fewer than one: 142.7, 18.4, 7.76, 0.25, 0.047.
  const leadingDigits = Math.floor(Math.log10(Math.abs(value))) + 1
  const decimals = Math.min(6, Math.max(1, 3 - leadingDigits))
  return value.toFixed(decimals).replace(/\.?0+$/, "")
}

/** A measurement with its unit after a space, as its contract gives it; a unitless one alone. */
export function formatWithUnit(value: number | null | undefined, unit: string): string {
  if (value === null || value === undefined) {
    return DASH
  }
  return unit === "" ? formatMeasure(value) : `${formatMeasure(value)} ${unit}`
}

/** A duration in milliseconds to two decimals at most: 911.75, 12.5, 500. Nothing measured is a dash. */
export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) {
    return DASH
  }
  return ms.toFixed(2).replace(/\.?0+$/, "")
}

/** A whole number as a person counts it: thousands set off. */
export function formatCount(value: number): string {
  return Number.isFinite(value) ? value.toLocaleString("en-US") : DASH
}

/** A digest as it is named on a page: its first digits, with the rest standing behind an ellipsis. */
export function shortDigest(digest: string | null | undefined, digits = 8): string {
  return digest === null || digest === undefined || digest === "" ? DASH : `${digest.slice(0, digits)}…`
}
