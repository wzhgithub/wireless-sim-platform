/**
 * Who computed a coverage field, in the console's words. The plan's panels, the dock and the
 * scene's legend all name a source from this one table, so that the same tracer is never named
 * two ways on one screen.
 */

/** How the gateway names where a field came from, in the console's words. */
export const COVERAGE_SOURCE_WORD: Readonly<Record<string, string>> = {
  builtin_ray_caster: "内置射线追踪",
  sionna_rt: "Sionna RT",
  measured: "实测",
  measured_calibrated: "实测校准",
}
