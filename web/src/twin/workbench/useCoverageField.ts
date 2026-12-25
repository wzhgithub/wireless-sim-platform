/**
 * The coverage field of a session's scene (features 22–27): computed over the venue's ground,
 * compared with the field it was set against, and fitted to the venue's measured walks.
 *
 * A coverage field is an estimate — a link budget from the scene's stations through the venue's
 * bodies — and never a run of the engine. It is asked for whenever the scene may have changed: when
 * the gateway's exact result replaces an edit, and after each edit the gateway takes, so that the
 * plan shows the new coverage at once. The gateway keeps the fields it computed, under their ids,
 * for a delta or a fit to name.
 *
 * 「设为对照」 keeps the id of the field shown. Each field computed after it is then sent to the
 * gateway with that id, which answers how the two differ at every point.
 *
 * The measured walks a venue ships are fitted by the gateway: each fit says how far the field is
 * from what was measured, as a line. The field with that line applied is what the gateway calls a
 * calibrated field (`measured_calibrated`, confidence `HYBRID_CALIBRATED`); it is drawn here from
 * the same two numbers, slope and intercept, since no route hands a kept field back.
 */

import { useCallback, useEffect, useRef, useState } from "react"
import { GatewayError } from "../../api/gatewayClient"
import type { GatewayClient } from "../../api/gatewayClient"
import type { BiasRegressionResponseJson, CoverageDeltaResponseJson, CoverageFieldResponseJson } from "../api/types"
import type { TwinVenueJson } from "../api/types"
import { computeCoverage, coverageDelta, fitMeasuredBias, workbenchErrorMessage } from "./workbenchApi"
import { coverageGridFor } from "./liveEditModel"
import type { WorkbenchDraft } from "./liveEditModel"

/** Which field the plan draws. */
export type CoverageLayer = "field" | "delta" | "calibrated"

/** How the rays of a field are traced, as the gateway names the two ways. */
export type RayMethod = "builtin_ray_caster" | "sionna_rt"

export interface CoverageController {
  readonly field: CoverageFieldResponseJson | null
  /** The id of the field set as the one to compare with; null when none is. */
  readonly baselineId: string | null
  readonly delta: CoverageDeltaResponseJson | null
  readonly layer: CoverageLayer
  readonly method: RayMethod
  readonly heightM: number
  readonly working: boolean
  readonly failure: string | null
  /** Whether the field is fitted to the venue's measured walks. */
  readonly biasOn: boolean
  /** Each walk's fit, by the walk's id. */
  readonly fits: ReadonlyMap<string, BiasRegressionResponseJson>
  /** The precomputed ray field the walks are read against; null for the field computed here. */
  readonly precomputedId: string | null
  /** Computes the field again, as the scene and the settings stand. */
  retrace(): Promise<void>
  setBaseline(): void
  clearBaseline(): void
  setLayer(layer: CoverageLayer): void
  setMethod(method: RayMethod): void
  setHeight(heightM: number): void
  setBias(on: boolean): void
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
  readonly baselineId: string | null
  readonly delta: CoverageDeltaResponseJson | null
  readonly layer: CoverageLayer
  readonly method: RayMethod
  readonly heightM: number
  readonly working: boolean
  readonly failure: string | null
  readonly biasOn: boolean
  readonly fits: ReadonlyMap<string, BiasRegressionResponseJson>
  readonly precomputedId: string | null
}

const START: State = {
  field: null,
  baselineId: null,
  delta: null,
  layer: "field",
  method: "builtin_ray_caster",
  heightM: 1.5,
  working: false,
  failure: null,
  biasOn: false,
  fits: new Map(),
  precomputedId: null,
}

/** How the gateway names where a field came from, in the console's words. */
export const COVERAGE_SOURCE_WORD: Readonly<Record<string, string>> = {
  builtin_ray_caster: "内置射线追踪",
  sionna_rt: "Sionna RT",
  measured: "实测",
  measured_calibrated: "实测校准",
}

/** The venue's measured walks, by id, as its document lists them. */
export const walkIdsOf = (venue: TwinVenueJson | null): readonly string[] =>
  (venue?.precomputed_fields ?? []).filter((item) => item.kind === "measured_walk").map((item) => item.field_id)

/** The venue's precomputed ray fields, by id, as its document lists them. */
export const rayFieldIdsOf = (venue: TwinVenueJson | null): readonly string[] =>
  (venue?.precomputed_fields ?? []).filter((item) => item.kind === "ray_field").map((item) => item.field_id)

/** The coverage field of a session's scene, its difference from a baseline, and its fits to measured walks. */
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
  const { method, heightM } = state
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

  const retrace = useCallback(async (): Promise<void> => {
    if (draft === null || sessionId === null || venueId === null) {
      return
    }
    retraces.current += 1
    const mine = retraces.current
    setState((current) => ({ ...current, working: true, failure: null }))
    try {
      const field = await computeCoverage(client, { venue_id: venueId, grid: coverageGridFor(draft.venue, { heightM, method }) }, { sessionId })
      if (!alive.current || mine !== retraces.current) {
        return
      }
      shownField.current = field.field_id
      setState((current) => ({ ...current, field, working: false }))
      await takeDeltaOf(field)
    } catch (error) {
      if (alive.current && mine === retraces.current) {
        setState((current) => ({ ...current, working: false, failure: workbenchErrorMessage(error) }))
      }
    }
    // The scene, the session and the settings are read when the field is asked for.
  }, [client, draft, sessionId, venueId, heightM, method])

  // The field is computed when the scene may have changed: as it is opened, after each edit, and when the settings change.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      void retrace()
    }, REST_MS)
    return () => window.clearTimeout(timer)
  }, [retrace, revision, venueVersion])

  const { biasOn, precomputedId } = state
  const fieldId = state.field?.field_id ?? null

  // Each walk the venue ships is fitted by the gateway, against the field computed here or a precomputed one.
  useEffect(() => {
    if (!biasOn || fieldId === null || venueId === null || venueVersion === null || walksKey === "") {
      return
    }
    let current = true
    const fits = new Map<string, BiasRegressionResponseJson>()
    const walksNow = walksKey.split("|")
    for (const walk of walksNow) {
      fitMeasuredBias(client, {
        venue_id: venueId,
        field_id: precomputedId ?? fieldId,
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
  }, [client, biasOn, fieldId, precomputedId, venueId, venueVersion, walksKey])

  return {
    ...state,
    retrace,
    setBaseline: (): void => setState((current) => ({ ...current, baselineId: current.field?.field_id ?? null, delta: null })),
    clearBaseline: (): void => setState((current) => ({ ...current, baselineId: null, delta: null, layer: "field" })),
    setLayer: (layer): void => setState((current) => ({ ...current, layer })),
    setMethod: (method): void => setState((current) => ({ ...current, method })),
    setHeight: (heightM): void => setState((current) => ({ ...current, heightM })),
    setBias: (on): void => setState((current) => ({ ...current, biasOn: on, ...(on ? {} : { fits: new Map() }) })),
    setPrecomputed: (fieldId): void => setState((current) => ({ ...current, precomputedId: fieldId })),
  }
}
