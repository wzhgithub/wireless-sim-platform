/**
 * How the numbers of a twin page are written. The console's shared formatting
 * (`src/results/metrics.ts`) covers counts, ratios and powers; these are the measures a
 * playback adds — traffic in Mbit/s, time in milliseconds, and a share as a whole percentage —
 * written the same plain way, with nothing measured as a dash.
 */

const DASH = "—"

/** A rate in Mbit/s to two decimals: "12.50 Mbit/s". Nothing measured is a dash. */
export function formatMbps(value: number | null | undefined): string {
  return value === null || value === undefined || !Number.isFinite(value) ? DASH : `${value.toFixed(2)} Mbit/s`
}

/** A duration in milliseconds to one decimal: "8.0 ms". Nothing measured is a dash. */
export function formatMs(value: number | null | undefined): string {
  return value === null || value === undefined || !Number.isFinite(value) ? DASH : `${value.toFixed(1)} ms`
}

/** A power in dBm or dB to one decimal. Nothing measured is a dash. */
export function formatPower(value: number | null | undefined): string {
  return value === null || value === undefined || !Number.isFinite(value) ? DASH : value.toFixed(1)
}

/** A share from 0 to 1 as a whole percentage: "43%". */
export function formatPercent(share: number): string {
  return `${Math.round(Math.min(1, Math.max(0, Number.isFinite(share) ? share : 0)) * 100)}%`
}
