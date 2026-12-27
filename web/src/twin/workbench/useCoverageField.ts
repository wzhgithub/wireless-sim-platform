/**
 * The coverage field of a session's scene (features 22–27): computed over the venue's ground,
 * compared with the field it was set against, and calibrated against the venue's walks.
 *
 * A coverage field is an estimate — a link budget from the scene's stations through the venue's
 * bodies — and never a run of the engine. It is asked for whenever the scene may have changed: when
 * the gateway's exact result replaces an edit, and after each edit the gateway takes, so that the
 * plan shows the new coverage at once. The gateway keeps the fields it computed, under their ids,
 * for a delta or a calibration to name.
 *
 * 「设为对照」 keeps the id of the field shown. Each field computed after it is then sent to the
 * gateway with that id, which answers how the two differ at every point.
 *
 * The Calibration (the record's Q5) is the gateway's. Of a field as computed (`plainField`) of
 * which none is held, the gateway is asked what its Calibration against the venue's walks is
 * (`POST /api/v1/twin/coverage/calibration`): a venue with no walk has none and says so; where
 * there is one, the answer carries the fit, its error on the readings held out of it — the
 * Hold-out Error — and the field's error on those before any calibration, and says whether the
 * walks were recorded or made as synthetic reference data. The gateway keeps one id for one field
 * — the digest of its values and of its grid — so a field asked for again as the scene stands is
 * the same field, and the Calibration already read of it, which is of that id against the venue's
 * version, is kept: it is let go of only for a field of another id, venue or version, and one
 * whose reading was refused is read again as the field is computed again. A switch turns the calibration on:
 * the field is then asked for calibrated (`?calibrated=true`), and the gateway answers the field
 * with its Calibration applied, so that switching it on and off fits nothing again. Each walk's
 * own fit is asked for beside, for the walk's chart (`MeasuredWalkCompare`).
 *
 * The tracer is named in a request only where a person chose one: a grid that names none is traced
 * by the best one the host has, and the field itself says which made it.
 */

import { useCallback, useEffect, useRef, useState } from "react"
import { GatewayError } from "../../api/gatewayClient"
import type { GatewayClient } from "../../api/gatewayClient"
import type { BiasRegressionResponseJson, CoverageCalibrationJson, CoverageDeltaResponseJson, CoverageFieldResponseJson } from "../api/types"
import type { TwinVenueJson } from "../api/types"
import { computeCoverage, coverageCalibration, coverageDelta, fitMeasuredBias, workbenchErrorMessage } from "./workbenchApi"
import { coverageGridFor } from "./liveEditModel"
import { COVERAGE_SOURCE_WORD } from "../shared/coverageSource"
import type { WorkbenchDraft } from "./liveEditModel"

/** Which field the plan draws: the field as computed or calibrated, or its difference from the one kept as the baseline. */
export type CoverageLayer = "field" | "delta"

/** How the rays of a field are traced, as the gateway names the two ways. */
export type RayMethod = "builtin_ray_caster" | "sionna_rt"

export interface CoverageController {
  /** The field shown: as computed, or with its Calibration applied while the calibration is on. */
  readonly field: CoverageFieldResponseJson | null
  /** The field as computed, which the Calibration is of; null before the first answer. */
  readonly plainField: CoverageFieldResponseJson | null
  /** The id of the field set as the one to compare with; null when none is. */
  readonly baselineId: string | null
  readonly delta: CoverageDeltaResponseJson | null
  readonly layer: CoverageLayer
  /** The tracer a person chose, or null where the host's own is to trace the field. */
  readonly method: RayMethod | null
  readonly heightM: number
  readonly working: boolean
  readonly failure: string | null
  /** Whether the field is shown with its Calibration applied. */
  readonly calibrated: boolean
  /** The Calibration of the field as computed against the venue's walks, as the gateway answers it; null before the answer. */
  readonly calibration: CoverageCalibrationJson | null
  /** What went wrong with reading the Calibration, when something did. */
  readonly calibrationFailure: string | null
  /** Each walk's fit, by the walk's id, while the calibration is on. */
  readonly fits: ReadonlyMap<string, BiasRegressionResponseJson>
  /** The precomputed ray field the walks are read against; null for the field computed here. */
  readonly precomputedId: string | null
  /** Computes the field again, as the scene and the settings stand. */
  retrace(): Promise<void>
  setBaseline(): void
  clearBaseline(): void
  setLayer(layer: CoverageLayer): void
  setMethod(method: RayMethod | null): void
  setHeight(heightM: number): void
  setCalibrated(on: boolean): void
  setPrecomputed(fieldId: string | null): void
}

export interface CoverageQuery {
  readonly draft: WorkbenchDraft | null
  readonly sessionId: string | null
  /** The venue version the session's scene names now: an edit to the place makes the gateway a new one. */
  readonly venueId: string | null
  readonly venueVersion: string | null
  /** Rises whenever the scene may have changed. */
  readonly revision: number
  /** Told of what went wrong with a comparison of fields, for the page to show. */
  readonly onNotice?: (notice: { readonly tone: "warning" | "error"; readonly title: string; readonly body: string }) => void
}

/** How long the scene rests before its field is computed, so that one change is one field. */
const REST_MS = 200

interface State {
  readonly field: CoverageFieldResponseJson | null
  readonly plainField: CoverageFieldResponseJson | null
  readonly baselineId: string | null
  readonly delta: CoverageDeltaResponseJson | null
  readonly layer: CoverageLayer
  readonly method: RayMethod | null
  readonly heightM: number
  readonly working: boolean
  readonly failure: string | null
  readonly calibrated: boolean
  readonly calibration: CoverageCalibrationJson | null
  readonly calibrationFailure: string | null
  readonly fits: ReadonlyMap<string, BiasRegressionResponseJson>
  readonly precomputedId: string | null
}

const START: State = {
  field: null,
  plainField: null,
  baselineId: null,
  delta: null,
  layer: "field",
  // No tracer is chosen until a person chooses one: the host's own traces the first field.
  method: null,
  heightM: 1.5,
  working: false,
  failure: null,
  calibrated: false,
  calibration: null,
  calibrationFailure: null,
  fits: new Map(),
  precomputedId: null,
}

/** How the gateway names where a field came from: the console's one table of those words, kept where the pages have taken them. */
export { COVERAGE_SOURCE_WORD }

/** The venue's walks, by id, as its document lists them. */
export const walkIdsOf = (venue: TwinVenueJson | null): readonly string[] =>
  (venue?.precomputed_fields ?? []).filter((item) => item.kind === "measured_walk").map((item) => item.field_id)

/** The venue's precomputed ray fields, by id, as its document lists them. */
export const rayFieldIdsOf = (venue: TwinVenueJson | null): readonly string[] =>
  (venue?.precomputed_fields ?? []).filter((item) => item.kind === "ray_field").map((item) => item.field_id)

/**
 * Whether a walk the venue ships was made by a program rather than recorded by a campaign. A
 * recorded walk's `method` is empty — nobody computed it — and one made as synthetic reference
 * data names what made it.
 */
export const walkIsSynthetic = (walk: { readonly kind: string; readonly method: string }): boolean =>
  walk.kind === "measured_walk" && walk.method !== ""

/** The word for a walk the venue ships, by what it is. */
export const walkKindWord = (walk: { readonly kind: string; readonly method: string }): string =>
  walk.kind === "ray_field" ? "射线场" : walkIsSynthetic(walk) ? "合成参考数据" : "实测步行"

/** Why a venue is not calibrated, in a sentence. */
export function notCalibratedWord(calibration: CoverageCalibrationJson): string {
  switch (calibration.reason) {
    case "no_measured_point_on_the_field":
      return "未校准：这个场所的步行读数都不在覆盖场的网格上，没有可以拟合的读数。"
    default:
      return "未校准：这个场所没有实测数据。"
  }
}

/** Whether a Calibration is the Calibration of a field, as its answer names it: of the field's id, in its venue and its version. */
const calibrationIsOf = (calibration: CoverageCalibrationJson | null, field: CoverageFieldResponseJson): boolean =>
  calibration !== null && calibration.field_id === field.field_id && calibration.venue_id === field.venue_id && calibration.venue_version === field.venue_version

/** The coverage field of a session's scene, its difference from a baseline, and its Calibration. */
export function useCoverageField(client: GatewayClient, query: CoverageQuery): CoverageController {
  const [state, setState] = useState<State>(START)
  const latest = useRef(state)
  latest.current = state
  const alive = useRef(true)
  const retraces = useRef(0)
  const notice = useRef(query.onNotice)
  notice.current = query.onNotice
  /** The id of the field shown, kept as soon as it arrives: an answer that follows at once is read against it. */
  const shownField = useRef<string | null>(null)

  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])

  const { draft, sessionId, venueId, venueVersion, revision } = query
  const { method, heightM, calibrated } = state
  const walks = walkIdsOf(draft?.venue ?? null)
  const walksKey = walks.join("|")
  const bindingMap = draft?.bindingMap ?? { raw_to_node_id: {}, raw_to_interface_id: {}, raw_time_origin_iso: "" }

  /** How the field differs from the one kept as its baseline, as the gateway answers it. */
  const takeDeltaOf = useCallback(
    async (field: CoverageFieldResponseJson): Promise<void> => {
      const baseline = latest.current.baselineId
      if (baseline === null || baseline === field.field_id) {
        return
      }
      try {
        const delta = await coverageDelta(client, { current_field_id: field.field_id, baseline_field_id: baseline })
        if (alive.current && shownField.current === field.field_id) {
          setState((current) => ({ ...current, delta, layer: current.layer === "field" ? "delta" : current.layer }))
        }
      } catch (error) {
        // A baseline the gateway no longer keeps is let go of, and the field stays; any other
        // refusal is told of. Either way the page does not wait for a difference that will not come.
        if (!alive.current || shownField.current !== field.field_id) {
          return
        }
        const forgotten = error instanceof GatewayError && error.status === 404
        setState((current) =>
          forgotten
            ? { ...current, baselineId: null, delta: null, layer: "field" }
            : { ...current, failure: workbenchErrorMessage(error) },
        )
        notice.current?.({
          tone: forgotten ? "warning" : "error",
          title: forgotten ? "对照场已取消" : "覆盖差值没有算出",
          body: `${workbenchErrorMessage(error)}${forgotten ? " 网关不再保留设为对照的那个覆盖场，对照已取消。" : ""}`,
        })
      }
    },
    [client],
  )

  /** The Calibration of the field as computed against every walk the venue ships, read unless the one held is already of this field. */
  const takeCalibrationOf = useCallback(
    async (plain: CoverageFieldResponseJson, mine: number): Promise<void> => {
      if (calibrationIsOf(latest.current.calibration, plain)) {
        return
      }
      try {
        const calibration = await coverageCalibration(client, { venue_id: plain.venue_id, venue_version: plain.venue_version, field_id: plain.field_id })
        if (alive.current && mine === retraces.current) {
          setState((now) => ({ ...now, calibration, calibrationFailure: null }))
        }
      } catch (error) {
        if (alive.current && mine === retraces.current) {
          setState((now) => ({ ...now, calibration: null, calibrationFailure: workbenchErrorMessage(error) }))
        }
      }
    },
    [client],
  )

  /** The field with its Calibration applied, as the gateway answers it; a venue that has none refuses, and the calibration is switched off. */
  const takeCalibratedOf = useCallback(
    async (plain: CoverageFieldResponseJson, mine: number, session: string): Promise<void> => {
      try {
        const field = await computeCoverage(client, { venue_id: plain.venue_id, grid: plain.grid }, { sessionId: session, calibrated: true })
        if (!alive.current || mine !== retraces.current) {
          return
        }
        shownField.current = field.field_id
        setState((current) => ({ ...current, field, working: false }))
        await takeDeltaOf(field)
      } catch (error) {
        if (!alive.current || mine !== retraces.current) {
          return
        }
        // A venue the gateway will not calibrate has no calibration to show: the switch goes off
        // and the field as computed stays, with what the gateway said beside it.
        setState((current) => ({ ...current, working: false, calibrated: false, failure: workbenchErrorMessage(error) }))
      }
    },
    [client, takeDeltaOf],
  )

  const retrace = useCallback(async (): Promise<void> => {
    if (draft === null || sessionId === null || venueId === null) {
      return
    }
    retraces.current += 1
    const mine = retraces.current
    setState((current) => ({ ...current, working: true, failure: null }))
    try {
      // The field as computed is always asked for: the Calibration is of it, and its error before
      // any calibration is taken on it.
      const plain = await computeCoverage(client, { venue_id: venueId, grid: coverageGridFor(draft.venue, { heightM, method }) }, { sessionId })
      if (!alive.current || mine !== retraces.current) {
        return
      }
      shownField.current = plain.field_id
      // The gateway keeps one id for one field, so a field it answers again is the same field and
      // the Calibration already read of it is kept. Of another field the one held is not the
      // Calibration, and is let go of; this field's is read beside the rest.
      setState((current) => {
        const kept = calibrationIsOf(current.calibration, plain)
        return {
          ...current,
          plainField: plain,
          field: plain,
          calibration: kept ? current.calibration : null,
          calibrationFailure: kept ? current.calibrationFailure : null,
        }
      })
      void takeCalibrationOf(plain, mine)
      if (calibrated) {
        await takeCalibratedOf(plain, mine, sessionId)
      } else {
        setState((current) => ({ ...current, working: false }))
        await takeDeltaOf(plain)
      }
    } catch (error) {
      if (alive.current && mine === retraces.current) {
        setState((current) => ({ ...current, working: false, failure: workbenchErrorMessage(error) }))
      }
    }
    // The scene, the session and the settings are read when the field is asked for.
  }, [client, draft, sessionId, venueId, heightM, method, calibrated, takeCalibrationOf, takeCalibratedOf, takeDeltaOf])

  // The field is computed when the scene may have changed: as it is opened, after each edit, and when the settings change.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      void retrace()
    }, REST_MS)
    return () => window.clearTimeout(timer)
  }, [retrace, revision, venueVersion])

  const { precomputedId } = state
  const plainFieldId = state.plainField?.field_id ?? null

  // Each walk the venue ships is fitted by the gateway while the calibration is on, against the field computed here or a precomputed one.
  useEffect(() => {
    if (!calibrated || plainFieldId === null || venueId === null || venueVersion === null || walksKey === "") {
      return
    }
    let current = true
    const fits = new Map<string, BiasRegressionResponseJson>()
    const walksNow = walksKey.split("|")
    for (const walk of walksNow) {
      fitMeasuredBias(client, {
        venue_id: venueId,
        field_id: precomputedId ?? plainFieldId,
        asset_id: walk,
        asset_version: venueVersion,
        binding_map: bindingMap,
      }).then(
        (fit) => {
          if (current) {
            fits.set(walk, fit)
            setState((now) => ({ ...now, fits: new Map(fits) }))
          }
        },
        (error: unknown) => {
          if (current) {
            setState((now) => ({ ...now, failure: workbenchErrorMessage(error) }))
          }
        },
      )
    }
    return () => {
      current = false
    }
    // A fit is asked for the field, the walks and the venue as they stand.
  }, [client, calibrated, plainFieldId, precomputedId, venueId, venueVersion, walksKey])

  return {
    ...state,
    retrace,
    setBaseline: (): void => setState((current) => ({ ...current, baselineId: current.field?.field_id ?? null, delta: null })),
    clearBaseline: (): void => setState((current) => ({ ...current, baselineId: null, delta: null, layer: "field" })),
    setLayer: (layer): void => setState((current) => ({ ...current, layer })),
    setMethod: (method): void => setState((current) => ({ ...current, method })),
    setHeight: (heightM): void => setState((current) => ({ ...current, heightM })),
    setCalibrated: (on): void => setState((current) => ({ ...current, calibrated: on, ...(on ? {} : { fits: new Map() }) })),
    setPrecomputed: (fieldId): void => setState((current) => ({ ...current, precomputedId: fieldId })),
  }
}
