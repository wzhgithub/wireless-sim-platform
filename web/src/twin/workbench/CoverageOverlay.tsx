/**
 * The coverage field drawn over the plan (features 22 and 23): one cell for every point of the
 * field's grid, in the venue's own metres, coloured by what the point reads.
 *
 * Which field is drawn is the page's choice: the field itself — as computed, or as the gateway
 * answers it with its Calibration applied — or how it differs from the field it was set against.
 * The colours are the
 * chart theme's and follow the console's rules — one hue from light to full for how strong a
 * signal is, two opposite hues for a difference about a baseline — and the legend beside the plan
 * says what each colour reads. The layer lets the pointer through, so that the plan under it is
 * panned and its nodes picked as on every twin page.
 */

import { memo, useMemo } from "react"
import type { ReactElement } from "react"
import { useChartTheme } from "../../ui/chartTheme"
import type { CoverageDeltaResponseJson, CoverageFieldResponseJson } from "../api/types"
import { coverageColour, deltaColour } from "../shared/coverageColours"
import { cellsOf } from "./coverageMath"
import type { CoverageLayer } from "./useCoverageField"

export interface CoverageOverlayProps {
  readonly field: CoverageFieldResponseJson | null
  readonly delta: CoverageDeltaResponseJson | null
  readonly layer: CoverageLayer
}

/** How opaque a cell of a coverage field is, so that what stands on the plan still shows through. */
const OPACITY = 0.5

type FieldProps = CoverageOverlayProps

/** The cells of the layer shown, each with the colour it reads. */
function useCells({ field, delta, layer }: FieldProps): { readonly layer: string; readonly label: string; readonly cells: ReactElement[] } | null {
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
    // A calibrated field is the gateway's own answer, drawn as it came: the console applies no line.
    const calibrated = field.source === "measured_calibrated"
    return {
      layer: "coverage",
      label: calibrated ? "校准场图层" : "覆盖场图层",
      cells: cellsOf(field, field.values).map((cell) => (
        <rect key={`${cell.x}:${cell.y}`} x={cell.x} y={cell.y} width={cell.width} height={cell.height} fill={coverageColour(cell.value, theme) ?? undefined} fillOpacity={OPACITY} data-dbm={cell.value} />
      )),
    }
  }, [field, delta, layer, theme])
}

/** The coverage field — as computed or calibrated — or its difference from a baseline, over the plan. */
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
