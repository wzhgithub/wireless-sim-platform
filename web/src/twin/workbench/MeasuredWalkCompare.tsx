/**
 * The venue's measured walks against the model (feature 52): what the gateway found when it fitted
 * the coverage field to each walk, and the walk drawn against the field along its route.
 *
 * A venue ships its walks as references — an id, a name, and the digest of the record — and, among
 * its routes, the path each walk followed. The fit is the gateway's: for each walk it answers how
 * many readings it took, the line from the model to the measurement (a slope and an intercept), how
 * much of the measurement the line leaves unexplained (MAE and RMSE) and how much it explains
 * (R²). A field with that line applied is a calibrated field, of the confidence level
 * `HYBRID_CALIBRATED`.
 *
 * The chart shows the model's field sampled along the walk's route, and the fitted line applied to
 * it — which is the calibrated field, and the closest statement of what was measured that the
 * gateway hands back. A reading of each walk is not sent point by point by any route, so the
 * measured points themselves are not drawn, and the chart says so. The playhead's moment moves a
 * mark along the route at the speed the venue says the probe walked.
 */

import type { ReactElement } from "react"
import { useChartTheme } from "../../ui/chartTheme"
import { DataTable, StatusTag } from "../../ui/kit"
import type { BiasRegressionResponseJson, CoverageFieldResponseJson } from "../api/types"
import type { TwinVenueJson } from "../api/types"
import { calibratedValues, fieldAlongRoute, pointAlongRoute, routeLengths } from "./coverageMath"
import { walkIsSynthetic } from "./useCoverageField"

const db = (value: number | null | undefined): string => (typeof value === "number" ? value.toFixed(1) : "—")

export interface MeasuredWalkCompareProps {
  readonly venue: TwinVenueJson | null
  readonly field: CoverageFieldResponseJson | null
  readonly fits: ReadonlyMap<string, BiasRegressionResponseJson>
  readonly walkId: string | null
  readonly simTimeS: number
  readonly onSelectWalk: (walkId: string) => void
}

const WIDTH = 560
const HEIGHT = 190
const LEFT = 44
const TOP = 14

/** The walks a venue ships, in the order its document lists them. */
const walksOf = (venue: TwinVenueJson | null) => (venue?.precomputed_fields ?? []).filter((item) => item.kind === "measured_walk")

/** The walks a venue ships against the model: each one's fit with its Hold-out Error beside the error before it, and the chosen walk's route against the field. */
export function MeasuredWalkCompare({ venue, field, fits, walkId, simTimeS, onSelectWalk }: MeasuredWalkCompareProps): ReactElement {
  const theme = useChartTheme()
  const walks = walksOf(venue)
  const walk = walks.find((item) => item.field_id === walkId) ?? walks[0] ?? null
  const route = venue?.routes.find((item) => item.route_id === walk?.field_id) ?? null
  const fit = walk === null ? undefined : fits.get(walk.field_id)
  const count = fit?.sample_count ?? 48

  let chart: ReactElement | null = null
  let readout = ""
  if (route !== null && field !== null && walk !== null) {
    const samples = fieldAlongRoute(field, field.values, route.waypoints_m, route.closed_loop, count)
    const corrected = fit === undefined ? null : calibratedValues(field, fit)
    const fitted = corrected === null ? null : fieldAlongRoute(field, corrected, route.waypoints_m, route.closed_loop, count)
    // Each point keeps its place on the route beside the fitted line's point for the same place: a
    // sample the field has no reading for is left out of both lines, not of one.
    const pairs = samples.flatMap((sample, index) => {
      const fittedValue = fitted?.[index]?.valueDbm ?? null
      return sample.valueDbm === null || fittedValue === null ? [] : [{ distanceM: sample.distanceM, model: sample.valueDbm, fitted: fittedValue }]
    })
    const model = pairs.map((point) => point.model)
    const calibrated = fit === undefined ? [] : pairs.map((point) => point.fitted)
    const values = [...model, ...calibrated]
    const low = values.length === 0 ? -100 : Math.min(...values) - 4 - (fit?.rmse_db ?? 0)
    const high = values.length === 0 ? -60 : Math.max(...values) + 4 + (fit?.rmse_db ?? 0)
    const x = (distanceM: number): number => LEFT + ((WIDTH - LEFT - 12) * distanceM) / Math.max(1, samples.at(-1)?.distanceM ?? 1)
    const y = (valueDbm: number): number => TOP + ((HEIGHT - TOP - 26) * (high - valueDbm)) / Math.max(1e-9, high - low)
    const line = (series: readonly number[]): string => series.map((value, index) => `${x(pairs[index]?.distanceM ?? 0).toFixed(1)},${y(value).toFixed(1)}`).join(" ")
    const band =
      fit === undefined || calibrated.length === 0
        ? null
        : `${calibrated.map((value, index) => `${x(pairs[index]?.distanceM ?? 0).toFixed(1)},${y(value + fit.rmse_db).toFixed(1)}`).join(" ")} ${calibrated
            .map((value, index) => `${x(pairs[index]?.distanceM ?? 0).toFixed(1)},${y(value - fit.rmse_db).toFixed(1)}`)
            .reverse()
            .join(" ")}`
    const total = routeLengths(route.waypoints_m, route.closed_loop).total
    const walked = route.default_speed_mps * simTimeS
    const at = pointAlongRoute(route.waypoints_m, route.closed_loop, walked)
    // A route of no length is stood on, not walked round: there is nothing to take a remainder of.
    const distance = total <= 0 ? 0 : route.closed_loop ? (((walked % total) + total) % total) : Math.min(walked, total)
    const along = samples.reduce((best, sample) => (Math.abs(sample.distanceM - distance) < Math.abs(best.distanceM - distance) ? sample : best), samples[0] ?? { distanceM: 0, valueDbm: null, x: 0, y: 0 })
    readout = `${walk.name === "" ? walk.field_id : walk.name} · 全长 ${total.toFixed(1)} m · ${count} 个采样点 · 播放头对应第 ${Math.round((distance / Math.max(total, 1e-9)) * (count - 1)) + 1} 个采样点（${distance.toFixed(1)} m）`
    chart = (
      <svg
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        role="img"
        aria-label={`步行曲线 ${walk.field_id}`}
        className="h-auto w-full"
        data-walk-chart={walk.field_id}
        style={{ color: theme.text }}
      >
        <title>{`${walk.name || walk.field_id}：沿路线采样的模型场与回归拟合线`}</title>
        {[0.25, 0.5, 0.75].map((share) => (
          <line key={share} x1={LEFT} x2={WIDTH - 12} y1={TOP + (HEIGHT - TOP - 26) * share} y2={TOP + (HEIGHT - TOP - 26) * share} stroke={theme.grid} strokeWidth={1} />
        ))}
        {band !== null && <polygon points={band} fill={theme.palette[3]} fillOpacity={0.16} data-walk-band />}
        {model.length > 1 && <polyline points={line(model)} fill="none" stroke={theme.primary} strokeWidth={2} data-walk-line="model" />}
        {calibrated.length > 1 && <polyline points={line(calibrated)} fill="none" stroke={theme.palette[3]} strokeWidth={2} strokeDasharray="6 4" data-walk-line="fitted" />}
        {at !== null && <circle cx={x(distance)} cy={y(along.valueDbm ?? low)} r={4} fill={theme.text} data-walk-playhead />}
        <text x={LEFT} y={HEIGHT - 6} fontSize={11} fill={theme.mutedText}>
          0 m
        </text>
        <text x={WIDTH - 12} y={HEIGHT - 6} fontSize={11} fill={theme.mutedText} textAnchor="end">
          {total.toFixed(1)} m
        </text>
        <text x={4} y={TOP + 10} fontSize={11} fill={theme.mutedText}>
          {high.toFixed(0)}
        </text>
        <text x={4} y={HEIGHT - 18} fontSize={11} fill={theme.mutedText}>
          {low.toFixed(0)} dBm
        </text>
      </svg>
    )
  }

  return (
    <section aria-label="步行对照" className="flex min-w-0 flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-medium text-foreground">步行对照</h3>
        {walks.length > 0 && (
          <StatusTag tone={walks.every(walkIsSynthetic) ? "warning" : "neutral"}>
            {walks.every(walkIsSynthetic) ? "合成参考数据（未接入实测）" : "实测步行"}
          </StatusTag>
        )}
        {fits.size > 0 && <StatusTag tone="success">混合校准（HYBRID_CALIBRATED）</StatusTag>}
      </div>
      {walks.length === 0 ? (
        <p className="text-sm text-muted-foreground">这个场所没有随附步行，没有可以校准的读数。</p>
      ) : (
        <>
          <DataTable
            caption="步行对照"
            columns={["步行", "采样点", "斜率", "截距 (dB)", "R²", "拟合读数上的 MAE (dB)", "留出误差 MAE (dB)", "校准前 MAE (dB)", "RMSE (dB)"]}
            bare
          >
            {walks.map((item) => {
              const itemFit = fits.get(item.field_id)
              return (
                <tr key={item.field_id} data-walk-row={item.field_id} aria-selected={walk?.field_id === item.field_id}>
                  <td>
                    <button
                      type="button"
                      aria-label={`步行对照 ${item.field_id}`}
                      aria-pressed={walk?.field_id === item.field_id}
                      className="cursor-pointer rounded-md px-1.5 py-0.5 text-left text-sm text-link underline-offset-4 hover:underline aria-[pressed=true]:font-medium"
                      onClick={() => onSelectWalk(item.field_id)}
                    >
                      {item.name === "" ? item.field_id : item.name}
                    </button>
                    {walkIsSynthetic(item) && <span className="ml-1.5 text-xs text-muted-foreground">合成参考数据</span>}
                  </td>
                  <td className="cell-number">{itemFit?.sample_count ?? "—"}</td>
                  <td className="cell-number">{itemFit === undefined ? "—" : itemFit.slope.toFixed(2)}</td>
                  <td className="cell-number">{itemFit === undefined ? "—" : itemFit.intercept_db.toFixed(1)}</td>
                  <td className="cell-number">{itemFit === undefined || itemFit.r_squared === null ? "—" : itemFit.r_squared.toFixed(3)}</td>
                  <td className="cell-number">{itemFit === undefined ? "—" : itemFit.mae_db.toFixed(1)}</td>
                  <td className="cell-number">{db(itemFit?.held_out_mae_db)}</td>
                  <td className="cell-number">{db(itemFit?.uncalibrated_mae_db)}</td>
                  <td className="cell-number">{itemFit === undefined ? "—" : itemFit.rmse_db.toFixed(1)}</td>
                </tr>
              )
            })}
          </DataTable>
          {chart}
          <p role="status" aria-label="步行读数" className="text-xs leading-5 text-muted-foreground">
            {readout}
          </p>
          <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs leading-5 text-muted-foreground">
            <li>
              <span aria-hidden="true" className="mr-1 inline-block h-0.5 w-4 align-middle" style={{ backgroundColor: theme.primary }} />
              沿路线采样的模型场
            </li>
            <li>
              <span aria-hidden="true" className="mr-1 inline-block h-0.5 w-4 align-middle" style={{ backgroundColor: theme.palette[3] }} />
              回归拟合线（实测 ≈ 斜率 × 模型 + 截距），阴影为 ±RMSE
            </li>
          </ul>
          <p className="text-xs leading-5 text-muted-foreground">
            读数由网关对每一次步行分别拟合并给出误差统计，不逐点下发，所以这里画的是模型场与拟合线，而不是读数本身。留出误差是拟合线在没有参与拟合的读数上的误差，校准前的误差是模型场在同样这些读数上的误差；整个场所的校准见「校准」一栏。
          </p>
        </>
      )}
    </section>
  )
}
