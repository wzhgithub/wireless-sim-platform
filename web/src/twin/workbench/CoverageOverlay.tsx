/**
 * The coverage field drawn over the plan (features 22 and 23): one cell for every point of the
 * field's grid, in the venue's own metres, coloured by what the point reads.
 *
 * Which field is drawn is the page's choice: the field itself, how it differs from the field it
 * was set against, or the field with the fit to a measured walk applied. The colours are the
 * chart theme's and follow the console's rules — one hue from light to full for how strong a
 * signal is, two opposite hues for a difference about a baseline — and the legend beside the plan
 * says what each colour reads. The layer lets the pointer through, so that the plan under it is
 * panned and its nodes picked as on every twin page.
 */

import { memo, useMemo } from "react"
import type { ReactElement } from "react"
import { useChartTheme } from "../../ui/chartTheme"
import type { BiasRegressionResponseJson, CoverageDeltaResponseJson, CoverageFieldResponseJson } from "../api/types"
import { coverageColour, deltaColour } from "../shared/coverageColours"
import { calibratedValues, cellsOf } from "./coverageMath"
import type { CoverageLayer } from "./useCoverageField"

export interface CoverageOverlayProps {
  readonly field: CoverageFieldResponseJson | null
  readonly delta: CoverageDeltaResponseJson | null
  readonly layer: CoverageLayer
  /** The fit whose line is applied when the calibrated field is drawn. */
  readonly fit: BiasRegressionResponseJson | null
}

/** How opaque a cell of a coverage field is, so that what stands on the plan still shows through. */
const OPACITY = 0.5

type FieldProps = CoverageOverlayProps

/** The cells of the layer shown, each with the colour it reads. */
function useCells({ field, delta, layer, fit }: FieldProps): { readonly layer: string; readonly label: string; readonly cells: ReactElement[] } | null {
  const theme = useChartTheme()
  return useMemo(() => {
    if (field === null) {
      return null
    }
    if (layer === "delta") {
      if (delta === null) {
        return null
      }
      return {
        layer: "coverage-delta",
        label: "覆盖差值图层",
        cells: cellsOf(delta, delta.delta_db).map((cell) => (
          <rect key={`${cell.x}:${cell.y}`} x={cell.x} y={cell.y} width={cell.width} height={cell.height} fill={deltaColour(cell.value, theme) ?? undefined} fillOpacity={OPACITY} data-delta-db={cell.value} />
        )),
      }
    }
    const values = layer === "calibrated" ? (fit === null ? null : calibratedValues(field, fit)) : field.values
    if (values === null) {
      return null
    }
    return {
      layer: layer === "calibrated" ? "coverage-calibrated" : "coverage",
      label: layer === "calibrated" ? "实测校准覆盖图层" : "覆盖场图层",
      cells: cellsOf(field, values).map((cell) => (
        <rect key={`${cell.x}:${cell.y}`} x={cell.x} y={cell.y} width={cell.width} height={cell.height} fill={coverageColour(cell.value, theme) ?? undefined} fillOpacity={OPACITY} data-dbm={cell.value} />
      )),
    }
  }, [field, delta, layer, fit, theme])
}

/** The coverage field, its difference from a baseline, or its calibrated form, over the plan. */
export const CoverageOverlay = memo(function CoverageOverlay(props: FieldProps): ReactElement | null {
  // The cells are made once for a field: a page that redraws for another reason does not make a thousand cells again.
  const drawn = useCells(props)
  if (drawn === null) {
    return null
  }
  return (
    <g data-layer={drawn.layer} className="workbench-layer" aria-label={drawn.label}>
      {drawn.cells}
    </g>
  )
})
