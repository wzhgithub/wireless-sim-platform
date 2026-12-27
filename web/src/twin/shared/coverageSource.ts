/**
 * Who computed a coverage field, in the console's words. The plan's panels, the dock and the
 * scene's legend all name a source from this one table, so that the same tracer is never named
 * two ways on one screen.
 *
 * The words are the gateway's own, as its answers name who computed a field (`source`, and the
 * `method` of the grid): Sionna RT, the built-in ray caster, a measurement — and, where a model's
 * field was corrected by the venue's walks, the field as calibrated. A field is an estimate, a link
 * budget over the place and never a run of the engine, and the console says so beside it (the
 * record's Q4, the glossary's Data Origin).
 */

/** How the gateway names where a field came from, in the console's words. */
export const COVERAGE_SOURCE_WORD: Readonly<Record<string, string>> = {
  builtin_ray_caster: "内置射线投射器",
  sionna_rt: "Sionna RT",
  measured: "实测",
  measured_calibrated: "校准场",
}

/** What stands behind a coverage field, in words a person reads beside it. */
export interface CoverageOriginWords {
  /** Who computed the field, as its `source` says. */
  readonly computedBy: string
  /** Who was asked to compute it, when that is not who did: Sionna RT on a host without it. */
  readonly askedOf: string | null
  /** Whether the field is an estimate: a link budget, and not a measurement. */
  readonly estimate: boolean
  /** One sentence on who computed it and how it is to be read; empty for nothing to add. */
  readonly sentence: string
}

/**
 * The words for what stands behind a field, read off the gateway's answer alone.
 *
 * A field asked of Sionna RT on a host without it is answered by the built-in ray caster: the
 * answer says so in two places, `source` naming who traced it and the grid's `method` naming who
 * was asked. A calibrated field keeps naming the tracer of the model under the calibration in the
 * grid's `method`. A field imported from a measurement is the one that is not an estimate.
 *
 * `source` and `method` are the gateway's own words for them, as a field's answer carries them.
 */
/** A word set off by spaces where it is Latin, as `Sionna RT` is beside Chinese, and bare where it is Chinese. */
const spaced = (word: string): string => (/[A-Za-z]/.test(word) ? ` ${word} ` : word)

export function coverageOriginWords(source: string, method: string): CoverageOriginWords {
  const word = (name: string): string => COVERAGE_SOURCE_WORD[name] ?? name
  if (source === "measured") {
    return { computedBy: word(source), askedOf: null, estimate: false, sentence: "" }
  }
  if (source === "measured_calibrated") {
    return {
      computedBy: word(source),
      askedOf: null,
      estimate: true,
      sentence: `由${word(method)}计算，按场所随附的步行校准。`,
    }
  }
  const askedOf = method === source ? null : word(method)
  return {
    computedBy: word(source),
    askedOf,
    estimate: true,
    sentence: askedOf === null ? "" : `请求由${spaced(askedOf)}计算，这台主机上没有它，由${spaced(word(source))}计算。`,
  }
}
