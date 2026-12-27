/**
 * The coverage of the place as numbers and as a choice (features 23–27): how much of the ground is
 * covered, the field's median, who traced the field, and the controls that trace it again, keep it
 * as the one to compare with, and fit it to what was measured. Which layer of the field is drawn
 * over the plan is chosen apart (`CoverageLayerChoice`), where the Twin Workspace floats the
 * layers over the scene.
 *
 * A coverage field is an estimate — a link budget, not a run of the engine — and the panel says so
 * beside every number. It also says which of the gateway's two ways traced the field: one asked of
 * Sionna RT on a host without it is answered by the built-in ray caster, and the field itself says
 * which of the two made it.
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
import type { BiasRegressionResponseJson, TwinVenueJson } from "../api/types"
import { COVERAGE_SOURCE_WORD, rayFieldIdsOf } from "./useCoverageField"
import type { CoverageController, CoverageLayer, RayMethod } from "./useCoverageField"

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

/** The coverage of the place: its numbers, its source, and the way to trace it again or compare it. */
export function CoveragePanel({ coverage, venue, kpis, hoveredDbm, hoveredDeltaDb }: CoveragePanelProps): ReactElement {
  const field = coverage.field
  const words = field === null ? { coverage: null, medianDbm: null } : kpisOfField(field)
  const rayFields = (venue?.precomputed_fields ?? []).filter((item) => item.kind === "ray_field")
  const chosen = rayFields.find((item) => item.field_id === coverage.precomputedId) ?? null
  const delta = coverage.delta

  return (
    <Panel label="覆盖场" description="覆盖场是按场景的基站与场所几何估算的参考信号功率，不是引擎的运行结果。">
      <div className="flex min-w-0 flex-col gap-3">
        <div className="grid grid-cols-3 gap-3">
          <div className="rounded-lg bg-muted/50 p-3">
            <p className="truncate text-xs font-medium text-muted-foreground">覆盖率</p>
            <p className="text-xl font-semibold tabular-nums text-foreground">{formatRatio(words.coverage)}</p>
          </div>
          <div className="rounded-lg bg-muted/50 p-3">
            <p className="truncate text-xs font-medium text-muted-foreground">中位 RSRP</p>
            <p className="text-xl font-semibold tabular-nums text-foreground">{formatDb(words.medianDbm)} dBm</p>
          </div>
          <div className="rounded-lg bg-muted/50 p-3">
            <p className="truncate text-xs font-medium text-muted-foreground">吞吐</p>
            <p className="text-xl font-semibold tabular-nums text-foreground">{formatRate(kpis?.throughputMbps ?? null)}</p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <span className="text-muted-foreground">传播场来源：</span>
          {field === null ? (
            <span className="text-muted-foreground">{coverage.working ? "正在计算…" : "—"}</span>
          ) : (
            <>
              <StatusTag tone="neutral">{COVERAGE_SOURCE_WORD[field.source] ?? field.source}</StatusTag>
              <StatusTag tone={field.confidence_level === "hybrid_calibrated" ? "success" : "neutral"}>
                {confidenceLevelLabel(field.confidence_level)}
              </StatusTag>
              <span className="text-muted-foreground">链路预算估算 · {field.grid.step_m} m 网格 · 高度 {field.grid.height_m} m</span>
            </>
          )}
          {coverage.working && field !== null && <span className="text-muted-foreground">正在重新计算…</span>}
        </div>
        {coverage.failure !== null && <p className="text-sm text-destructive">{coverage.failure}</p>}

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <LabeledField label="射线追踪方法">
            <SelectBox
              value={coverage.method}
              onChange={(event) => coverage.setMethod(event.target.value as RayMethod)}
            >
              <option value="builtin_ray_caster">内置射线追踪</option>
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
            指针处的参考信号：{hoveredDbm.toFixed(1)} dBm
          </p>
        )}

        {rayFields.length > 0 && (
          <LabeledField label="预计算射线场" hint="场所随附的射线场。网关不回传它们的网格数值：这里列出它们的来源，并用它们对实测步行做偏置回归。">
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
        <CheckField label="实测偏置回归" checked={coverage.biasOn} onChange={coverage.setBias} />
        <p className="text-xs leading-5 text-muted-foreground">
          偏置回归把覆盖场与场所随附的实测步行拟合为一条直线，并给出校准后的场；校准场的置信级别为 HYBRID_CALIBRATED（混合校准）。
        </p>
        {rayFieldIdsOf(venue).length > 0 && (
          <p className="text-xs leading-5 text-muted-foreground">这个场所随附 {rayFieldIdsOf(venue).length} 个预计算射线场。</p>
        )}
        <FitsWord fits={coverage.fits} />
      </div>
    </Panel>
  )
}

/** Which coverage layer is drawn over the plan: the field itself, its difference from the baseline, or the calibrated field. */
export function CoverageLayerChoice({ coverage }: { readonly coverage: Pick<CoverageController, "layer" | "setLayer" | "delta" | "fits"> }): ReactElement {
  const ready = (layer: CoverageLayer): boolean =>
    layer === "field" || (layer === "delta" && coverage.delta !== null) || (layer === "calibrated" && coverage.fits.size > 0)
  return (
    <div role="radiogroup" aria-label="显示的图层" className="flex flex-wrap items-center gap-3 text-field">
      {(["field", "delta", "calibrated"] as const).map((layer) => {
        const word = layer === "field" ? "场强" : layer === "delta" ? "差值" : "实测校准"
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

/** What the fits say, once they are in. */
function FitsWord({ fits }: { readonly fits: ReadonlyMap<string, BiasRegressionResponseJson> }): ReactElement | null {
  if (fits.size === 0) {
    return null
  }
  return (
    <p className="flex flex-wrap items-center gap-1.5 text-xs">
      <StatusTag tone="success">混合校准（HYBRID_CALIBRATED）</StatusTag>
      <span className="text-muted-foreground">{fits.size} 次实测步行已拟合；各步行的误差见「实测步行对照」。</span>
    </p>
  )
}
