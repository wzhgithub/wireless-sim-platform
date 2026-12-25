/**
 * The numbers the workbench leads with, from each of the three things it reads: an instant
 * estimate, a window of an exact run, and a coverage field. They are read the same way from each,
 * so that a card means the same thing whether an estimate or the engine's result is under it.
 *
 * A terminal is covered where it hears its serving station at least `COVERAGE_RSRP_DBM`, as the
 * gateway's estimator decides it. Nothing measured is written as a number it is not: where there
 * is nothing to read, the reading is null and the card says so.
 */

import type { CoverageFieldResponseJson, PlaybackFrameJson } from "../api/types"
import type { EstimateJson } from "./workbenchApi"

/** A terminal is covered where it hears at least this strongly, in dBm. */
export const COVERAGE_RSRP_DBM = -100

/** The numbers of the workbench's cards. */
export interface Kpis {
  /** The share of terminals that are covered, from 0 to 1. */
  readonly coverage: number | null
  /** The mean reference-signal power the terminals hear, in dBm. */
  readonly meanRsrpDbm: number | null
  /** The mean signal-to-interference-and-noise ratio, in dB. */
  readonly meanSinrDb: number | null
  /** The Effective Throughput of every terminal together, in Mbit/s. */
  readonly throughputMbps: number | null
}

const meanOf = (values: readonly number[]): number | null =>
  values.length === 0 ? null : values.reduce((sum, value) => sum + value, 0) / values.length

const finite = (value: number | null | undefined): value is number => typeof value === "number" && Number.isFinite(value)

/** The cards of an instant estimate. */
export function kpisOfEstimate(estimate: EstimateJson): Kpis {
  return {
    coverage: finite(estimate.coverage_ratio) ? estimate.coverage_ratio : null,
    meanRsrpDbm: finite(estimate.mean_rsrp_dbm) ? estimate.mean_rsrp_dbm : null,
    meanSinrDb: finite(estimate.mean_sinr_db) ? estimate.mean_sinr_db : null,
    throughputMbps: finite(estimate.effective_throughput_mbps) ? estimate.effective_throughput_mbps : null,
  }
}

/** The cards of one window of an exact run. */
export function kpisOfFrame(frame: PlaybackFrameJson): Kpis {
  const terminals = frame.terminals
  const heard = terminals.map((terminal) => terminal.rsrp_dbm).filter(finite)
  const covered = heard.filter((rsrp) => rsrp >= COVERAGE_RSRP_DBM).length
  const sinr = frame.network.mean_sinr_db
  return {
    coverage: terminals.length === 0 ? null : covered / terminals.length,
    meanRsrpDbm: meanOf(heard),
    meanSinrDb: finite(sinr) ? sinr : meanOf(terminals.map((terminal) => terminal.sinr_db).filter(finite)),
    throughputMbps:
      terminals.length === 0 ? null : terminals.reduce((sum, terminal) => sum + terminal.effective_throughput_mbps, 0),
  }
}

/** The cards of a coverage field: how much of the ground is covered, and the field's median. */
export function kpisOfField(field: CoverageFieldResponseJson): { readonly coverage: number | null; readonly medianDbm: number | null } {
  const values = field.values.flat().filter(finite).sort((left, right) => left - right)
  if (values.length === 0) {
    return { coverage: null, medianDbm: null }
  }
  const middle = Math.floor(values.length / 2)
  const median = values.length % 2 === 1 ? values[middle] : ((values[middle - 1] ?? 0) + (values[middle] ?? 0)) / 2
  return { coverage: values.filter((value) => value >= COVERAGE_RSRP_DBM).length / values.length, medianDbm: median ?? null }
}

/** What each number moved by from the baseline's, where both were measured. */
export function kpiDeltas(current: Kpis, baseline: Kpis): Kpis {
  const delta = (now: number | null, was: number | null): number | null => (now === null || was === null ? null : now - was)
  return {
    coverage: delta(current.coverage, baseline.coverage),
    meanRsrpDbm: delta(current.meanRsrpDbm, baseline.meanRsrpDbm),
    meanSinrDb: delta(current.meanSinrDb, baseline.meanSinrDb),
    throughputMbps: delta(current.throughputMbps, baseline.throughputMbps),
  }
}

const DASH = "—"

/** A power in dBm or dB to one decimal; nothing measured is a dash. */
export function formatDb(value: number | null): string {
  return value === null ? DASH : value.toFixed(1)
}

/** A share from 0 to 1 as a whole percentage. */
export function formatRatio(value: number | null): string {
  return value === null ? DASH : `${Math.round(Math.min(1, Math.max(0, value)) * 100)}%`
}

/** A rate in Mbit/s to two decimals. */
export function formatRate(value: number | null): string {
  return value === null ? DASH : `${value.toFixed(2)} Mbit/s`
}

/** How far a number moved, with its sign: "+1.2", "-0.5", "±0.0". */
export function formatDelta(value: number | null, digits: number, unit = ""): string {
  if (value === null) {
    return DASH
  }
  const rounded = Number(value.toFixed(digits))
  const sign = rounded > 0 ? "+" : rounded < 0 ? "−" : "±"
  return `${sign}${Math.abs(rounded).toFixed(digits)}${unit}`
}
