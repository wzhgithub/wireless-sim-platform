/**
 * The coverage of the place as numbers and as a choice (features 23–27): how much of the ground is
 * covered, the field's median, who computed it, its Calibration and its errors, and the controls
 * that trace it again, keep it as the one to compare with, and turn the calibration on and off.
 * Which layer of the field is drawn over the plan is chosen apart (`CoverageLayerChoice`), where
 * the Twin Workspace floats the layers over the scene.
 *
 * A coverage field is an estimate — a link budget, not a run of the engine — and the panel says so
 * beside every number, and says who computed it in the words of the gateway's answer
 * (`coverageOriginWords`): Sionna RT, the built-in ray caster, or a measurement. One asked of
 * Sionna RT on a host without it is answered by the built-in ray caster, and the panel says both.
 *
 * The Calibration is the gateway's (the record's Q5): its error on the readings held out of the
 * fit is shown beside the field's error on them before any calibration, and the answer says
 * whether the walks were a measurement or synthetic reference data. A place with no measurement
 * says that it is not calibrated, and offers no calibration to switch on.
 *
 * The precomputed ray fields a venue ships are listed here by what the venue's document says of
 * them — their names, who computed them and under what digest they are stored. The walks are read
 * against the one chosen; the values of a shipped field are not handed back by any route, so the
 * plan keeps drawing the field that was computed here.
 */

import type { ReactElement } from "react"
import { Button, CheckField, LabeledField, Panel, SelectBox, StatusTag } from "../../ui/kit"
import type { Kpis } from "./workbenchMetrics"
import { formatDb, formatRate, formatRatio, kpisOfField } from "./workbenchMetrics"
import { confidenceLevelLabel } from "../../results/runData"
import type { BiasRegressionResponseJson, CoverageCalibrationJson, TwinVenueJson } from "../api/types"
import { notCalibratedWord, rayFieldIdsOf } from "./useCoverageField"
import type { CoverageController, CoverageLayer, RayMethod } from "./useCoverageField"
import { confidenceBoundary } from "../shared/ConfidenceBadge"
import { coverageOriginWords } from "../shared/coverageSource"

export interface CoveragePanelProps {
  readonly coverage: CoverageController
  readonly venue: TwinVenueJson | null
  /** The numbers of the scene the throughput card reads; null before the first window. */
  readonly kpis: Kpis | null
  /** The field's reading at the pointer, in dBm; null when the pointer is off the field. */
  readonly hoveredDbm: number | null
  /** The field's reading at the pointer, as a difference from the baseline. */
  readonly hoveredDeltaDb: number | null
}

const HEIGHTS: readonly (readonly [number, string])[] = [
  [1.5, "1.5 m（手持探针高度）"],
  [0.5, "0.5 m（机器狗高度）"],
  [3, "3 m（基站高度）"],
]

/** The tracer as the control's values name it: the empty value is no choice, and the host's own tracer applies. */
const methodValue = (method: RayMethod | null): string => method ?? ""

const db = (value: number | null | undefined): string => (typeof value === "number" ? value.toFixed(1) : "—")

/** How the held-out readings were chosen, in a word. */
const heldOutByWord = (fit: BiasRegressionResponseJson): string => {
  if (fit.held_out_by === "walk") {
    return "留出最后一次步行"
  }
  return fit.held_out_by === "group" ? "留出一次步行的最后一段" : "没有留出读数"
}

/** The Calibration's errors: the Hold-out Error beside the error before the calibration. */
export function CalibrationErrors({ calibration }: { readonly calibration: CoverageCalibrationJson }): ReactElement | null {
  const fit = calibration.fit
  if (fit === null) {
    return null
  }
  const held = typeof fit.held_out_mae_db === "number"
  return (
    <dl aria-label="校准误差" className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs leading-5">
      <dt className="text-muted-foreground">留出误差</dt>
      <dd className="tabular-nums text-foreground">
        {held ? (
          <>
            平均绝对 {db(fit.held_out_mae_db)} dB · 均方根 {db(fit.held_out_rmse_db)} dB
            <span className="text-muted-foreground">（{String(fit.held_out_count ?? 0)} 个读数，{heldOutByWord(fit)}）</span>
          </>
        ) : (
          "—"
        )}
      </dd>
      <dt className="text-muted-foreground">校准前的误差</dt>
      <dd className="tabular-nums text-foreground">
        {held ? (
          <>
            平均绝对 {db(fit.uncalibrated_mae_db)} dB · 均方根 {db(fit.uncalibrated_rmse_db)} dB
            <span className="text-muted-foreground">（同样这些留出读数上）</span>
          </>
        ) : (
          "—"
        )}
      </dd>
      <dt className="text-muted-foreground">拟合用过的读数上的误差</dt>
      <dd className="tabular-nums text-foreground">
        平均绝对 {db(fit.mae_db)} dB · 均方根 {db(fit.rmse_db)} dB
      </dd>
    </dl>
  )
}

/** What the calibration was made against, in a word: a measurement, or synthetic reference data. */
export const calibrationBasisWord = (calibration: CoverageCalibrationJson): string =>
  calibration.measurement_kind === "synthetic_reference" ? "合成参考数据（未接入实测）" : "实测步行"

/** The boundary of a field calibrated against a measurement: the glossary's `hybrid_calibrated`, as `confidenceBoundary` words it. */
const CALIBRATED_AGAINST_A_MEASUREMENT = confidenceBoundary("hybrid_calibrated")

/** The boundary of a field calibrated against walks a program made from the venue's geometry, which brought nothing measured. */
const CALIBRATED_AGAINST_SYNTHETIC_REFERENCE =
  "模型按合成参考数据校准，未接入实测：这些步行由程序生成，不是测量，校准后的场仍只说明模型自身的结论。"

/** What the gateway says of a Calibration that is still being read: nothing of what it was made against is known yet. */
const CALIBRATION_NOT_READ = "校准场按场所随附的步行校准；它所依据的数据正在读取。"

/**
 * What a calibrated field may be trusted for, by what its Calibration was made against. Only walks
 * a campaign recorded make the field trustworthy near measured points; walks made as synthetic
 * reference data correct the model with the model's own geometry, and the field still says no more
 * than the model does. Until the Calibration is read, nothing is said of either.
 */
export function calibratedFieldBoundary(calibration: CoverageCalibrationJson | null): string {
  if (calibration === null) {
    return CALIBRATION_NOT_READ
  }
  return calibration.measurement_kind === "synthetic_reference" ? CALIBRATED_AGAINST_SYNTHETIC_REFERENCE : CALIBRATED_AGAINST_A_MEASUREMENT
}

/** The coverage of the place: its numbers, its source, its calibration and the way to trace it again or compare it. */
export function CoveragePanel({ coverage, venue, kpis, hoveredDbm, hoveredDeltaDb }: CoveragePanelProps): ReactElement {
  const field = coverage.field
  const plain = coverage.plainField
  const words = plain === null ? { coverage: null, medianDbm: null } : kpisOfField(plain)
  const rayFields = (venue?.precomputed_fields ?? []).filter((item) => item.kind === "ray_field")
  const chosen = rayFields.find((item) => item.field_id === coverage.precomputedId) ?? null
  const delta = coverage.delta
  const calibration = coverage.calibration
  const walks = (venue?.precomputed_fields ?? []).filter((item) => item.kind === "measured_walk")
  const synthetic = walks.length > 0 && walks.every((walk) => walk.method !== "")
  const origin = field === null ? null : coverageOriginWords(field.source, field.grid.method)

  return (
    <Panel label="覆盖场" description="覆盖场是按场景的基站与场所几何估算的参考信号功率，不是引擎的运行结果。">
      <div className="flex min-w-0 flex-col gap-3">
        <div className="grid grid-cols-3 gap-3">
          <div className="rounded-lg bg-muted/50 p-3">
            <p className="truncate text-xs font-medium text-muted-foreground">覆盖率</p>
            <p className="text-xl font-semibold tabular-nums text-foreground">{formatRatio(words.coverage)}</p>
          </div>
          <div className="rounded-lg bg-muted/50 p-3">
            <p className="truncate text-xs font-medium text-muted-foreground">中位接收功率</p>
            <p className="text-xl font-semibold tabular-nums text-foreground">{formatDb(words.medianDbm)} dBm</p>
          </div>
          <div className="rounded-lg bg-muted/50 p-3">
            <p className="truncate text-xs font-medium text-muted-foreground">吞吐</p>
            <p className="text-xl font-semibold tabular-nums text-foreground">{formatRate(kpis?.throughputMbps ?? null)}</p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5 text-xs" aria-label="覆盖场的来源">
          <span className="text-muted-foreground">覆盖场来源：</span>
          {origin === null ? (
            <span className="text-muted-foreground">{coverage.working ? "正在计算…" : "—"}</span>
          ) : (
            <>
              <StatusTag tone="neutral">{origin.computedBy}</StatusTag>
              <StatusTag tone={field?.confidence_level === "hybrid_calibrated" ? "success" : "neutral"}>
                {field === null ? "" : confidenceLevelLabel(field.confidence_level)}
              </StatusTag>
              {origin.estimate && <span className="text-muted-foreground">估算（链路预算，不是引擎的运行结果）</span>}
              {plain !== null && <span className="text-muted-foreground">· {plain.grid.step_m} m 网格 · 高度 {plain.grid.height_m} m</span>}
            </>
          )}
          {coverage.working && field !== null && <span className="text-muted-foreground">正在重新计算…</span>}
        </div>
        {origin?.sentence !== undefined && origin?.sentence !== "" && (
          <p role="status" aria-label="覆盖场的计算者" className="text-xs leading-5 text-muted-foreground">
            {origin.sentence}
          </p>
        )}
        {coverage.failure !== null && <p className="text-sm text-destructive">{coverage.failure}</p>}

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <LabeledField label="射线追踪方法" hint="不选时由主机决定：装有 Sionna RT 时用它，否则用内置射线投射器。">
            <SelectBox value={methodValue(coverage.method)} onChange={(event) => coverage.setMethod(event.target.value === "" ? null : (event.target.value as RayMethod))}>
              <option value="">由主机决定</option>
              <option value="builtin_ray_caster">内置射线投射器</option>
              <option value="sionna_rt">Sionna RT</option>
            </SelectBox>
          </LabeledField>
          <LabeledField label="测量高度">
            <SelectBox value={String(coverage.heightM)} onChange={(event) => coverage.setHeight(Number(event.target.value))}>
              {HEIGHTS.map(([height, word]) => (
                <option key={height} value={String(height)}>
                  {word}
                </option>
              ))}
            </SelectBox>
          </LabeledField>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" size="sm" disabled={coverage.working} onClick={() => void coverage.retrace()}>
            重算射线
          </Button>
          {coverage.baselineId === null ? (
            <Button variant="outline" size="sm" disabled={field === null} onClick={coverage.setBaseline}>
              设为对照
            </Button>
          ) : (
            <Button variant="outline" size="sm" onClick={coverage.clearBaseline}>
              取消对照
            </Button>
          )}
        </div>
        <p role="status" aria-label="对照场" className="text-xs leading-5 text-muted-foreground">
          {coverage.baselineId === null
            ? "尚未设置对照场：设置后，之后计算的覆盖场都与它逐点比较。"
            : `对照场：${coverage.baselineId}${delta === null ? "（等待下一个覆盖场以比较）" : ""}`}
        </p>
        {delta !== null && (
          <p role="status" aria-label="差值读数" className="text-xs leading-5 text-muted-foreground">
            平均差值 {delta.mean_delta_db >= 0 ? "+" : ""}{delta.mean_delta_db.toFixed(1)} dB · 最差 {delta.min_delta_db.toFixed(1)} dB · 最好{" "}
            {delta.max_delta_db.toFixed(1)} dB{hoveredDeltaDb === null ? "" : ` · 指针处 ${hoveredDeltaDb >= 0 ? "+" : ""}${hoveredDeltaDb.toFixed(1)} dB`}
          </p>
        )}
        {hoveredDbm !== null && (
          <p role="status" aria-label="场强读数" className="text-xs leading-5 text-muted-foreground">
            指针处的接收功率：{hoveredDbm.toFixed(1)} dBm
          </p>
        )}

        <section aria-label="校准" className="flex flex-col gap-2 border-t border-border pt-3">
          <h3 className="text-sm font-medium text-foreground">校准</h3>
          {calibration === null ? (
            <p className="text-xs leading-5 text-muted-foreground">
              {coverage.calibrationFailure ?? (coverage.working || plain !== null ? "正在读取校准…" : "覆盖场算出后，这里读取它的校准。")}
            </p>
          ) : calibration.calibrated ? (
            <>
              <p role="status" aria-label="校准依据" className="text-xs leading-5">
                <StatusTag tone={synthetic ? "warning" : "success"}>{calibrationBasisWord(calibration)}</StatusTag>
                <span className="text-muted-foreground">
                  {" "}按场所随附的 {String(calibration.walk_count)} 次步行校准；留出误差是校准在没有参与拟合的读数上的误差，说明这个场在没人测过的地方能信到多远。
                </span>
              </p>
              <CalibrationErrors calibration={calibration} />
            </>
          ) : (
            <p role="status" aria-label="校准" className="text-xs leading-5 text-muted-foreground">
              {notCalibratedWord(calibration)}
            </p>
          )}
          <CheckField
            label="校准：按场所随附的步行校准覆盖场"
            checked={coverage.calibrated}
            disabled={calibration === null || !calibration.calibrated}
            onChange={coverage.setCalibrated}
          />
          <p className="text-xs leading-5 text-muted-foreground">打开后，覆盖场按场所随附的步行校准；关闭后回到校准前的场。校准场仍是估算，它的置信级别为 HYBRID_CALIBRATED（混合校准）。</p>
        </section>

        {rayFields.length > 0 && (
          <LabeledField label="预计算射线场" hint="场所随附的射线场。网关不回传它们的网格数值：这里列出它们的来源，并用它们对步行做拟合。">
            <SelectBox value={coverage.precomputedId ?? ""} onChange={(event) => coverage.setPrecomputed(event.target.value === "" ? null : event.target.value)}>
              <option value="">当前重算的覆盖场</option>
              {rayFields.map((item) => (
                <option key={item.field_id} value={item.field_id}>
                  {item.name === "" ? item.field_id : item.name}
                </option>
              ))}
            </SelectBox>
          </LabeledField>
        )}
        {chosen !== null && (
          <dl className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs leading-5">
            <dt className="text-muted-foreground">计算方法</dt>
            <dd className="font-mono text-foreground">{chosen.method === "" ? "—" : chosen.method}</dd>
            <dt className="text-muted-foreground">频率</dt>
            <dd className="font-mono text-foreground">{chosen.center_freq_hz === null ? "—" : `${(chosen.center_freq_hz / 1e9).toFixed(2)} GHz`}</dd>
            <dt className="text-muted-foreground">摘要</dt>
            <dd className="break-all font-mono text-foreground">{chosen.artifact_sha256.slice(0, 16)}…</dd>
            <dt className="text-muted-foreground">说明</dt>
            <dd className="text-foreground">{chosen.source_note}</dd>
          </dl>
        )}
        {walks.length > 0 && (
          <p className="text-xs leading-5 text-muted-foreground">
            这个场所随附 {walks.length} 次步行（{synthetic ? "合成参考数据：由程序按场所几何生成，未接入实测" : "实测步行"}）和 {rayFieldIdsOf(venue).length} 个预计算射线场。
          </p>
        )}
      </div>
    </Panel>
  )
}

/** Which coverage layer is drawn over the plan: the field itself or its difference from the baseline. */
export function CoverageLayerChoice({ coverage }: { readonly coverage: Pick<CoverageController, "layer" | "setLayer" | "delta" | "calibrated"> }): ReactElement {
  const ready = (layer: CoverageLayer): boolean => layer === "field" || (layer === "delta" && coverage.delta !== null)
  return (
    <div role="radiogroup" aria-label="显示的图层" className="flex flex-wrap items-center gap-3 text-field">
      {(["field", "delta"] as const).map((layer) => {
        const word = layer === "field" ? (coverage.calibrated ?? false ? "校准场" : "场强") : "差值"
        return (
          <label key={layer} className="inline-flex cursor-pointer items-center gap-1.5 has-disabled:cursor-not-allowed">
            <input
              type="radio"
              name="workbench-coverage-layer"
              value={layer}
              checked={coverage.layer === layer}
              disabled={!ready(layer)}
              onChange={() => coverage.setLayer(layer)}
            />
            {word}
          </label>
        )
      })}
    </div>
  )
}
