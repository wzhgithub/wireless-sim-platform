/**
 * The numbers the workbench leads with (features 24, 36 and 69): how much of the scene is
 * covered, the reference-signal power and the ratio the terminals hear, and what they carry — and
 * how far each has moved from the run it is read against.
 *
 * The same four cards show an instant estimate while the engine recomputes and the engine's own
 * result afterwards. Which of the two is under them is said on every card, never by colour alone.
 */

import { Gauge, Radio, Signal, Waves } from "lucide-react"
import type { ReactElement } from "react"
import { StatCard, StatGrid } from "../../ui/kit"
import type { ConfidenceSource } from "../shared/ConfidenceBadge"
import { ConfidenceBadge } from "../shared/ConfidenceBadge"
import type { ConfidenceLevel, EngineBackendKind } from "../api/types"
import { formatDb, formatDelta, formatRate, formatRatio } from "./workbenchMetrics"
import { kpiDeltas } from "./workbenchMetrics"
import type { Kpis } from "./workbenchMetrics"

export interface KpiCardsProps {
  readonly kpis: Kpis | null
  /** The same numbers of the run this one is read against; null when there is none. */
  readonly baseline: Kpis | null
  /** Where the numbers come from: an estimate while the engine recomputes, or the engine itself. */
  readonly source: ConfidenceSource
  readonly level: ConfidenceLevel
  readonly engineBackend?: EngineBackendKind
}

interface Card {
  readonly label: string
  readonly value: string
  readonly Icon: typeof Radio
  /** How far the number moved from the baseline's, in the words of its card. */
  readonly moved: string | null
}

/** One card of a number and its movement from the baseline's. */
function card(label: string, reading: string, Icon: typeof Radio, movement: string | null): Card {
  return { label, value: reading, Icon, moved: movement }
}

/** The four cards, each with its movement from the baseline's reading. */
export function KpiCards({ kpis, baseline, source, level, engineBackend }: KpiCardsProps): ReactElement {
  const moved = kpis !== null && baseline !== null ? kpiDeltas(kpis, baseline) : null
  const movedOr = (value: number | null | undefined, word: (delta: number) => string): string | null =>
    moved === null || value === null || value === undefined ? null : word(value)
  const cards: readonly Card[] = [
    card(
      "覆盖率",
      formatRatio(kpis?.coverage ?? null),
      Signal,
      movedOr(moved?.coverage, (delta) => `${formatDelta(delta * 100, 0)} 个百分点`),
    ),
    card(
      "平均 RSRP",
      `${formatDb(kpis?.meanRsrpDbm ?? null)} dBm`,
      Waves,
      movedOr(moved?.meanRsrpDbm, (delta) => `${formatDelta(delta, 1)} dB`),
    ),
    card(
      "平均 SINR",
      `${formatDb(kpis?.meanSinrDb ?? null)} dB`,
      Radio,
      movedOr(moved?.meanSinrDb, (delta) => `${formatDelta(delta, 1)} dB`),
    ),
    card(
      "有效吞吐",
      formatRate(kpis?.throughputMbps ?? null),
      Gauge,
      movedOr(moved?.throughputMbps, (delta) => `${formatDelta(delta, 2)} Mbit/s`),
    ),
  ]
  return (
    <section aria-label="关键指标" className="flex min-w-0 flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-medium text-foreground">关键指标</h3>
        <ConfidenceBadge level={level} source={source} engineBackend={engineBackend} />
      </div>
      {/* Two cards to a line: the numbers stand in the panel docked at the right of the workspace. */}
      <StatGrid className="grid-cols-2 md:grid-cols-2">
        {cards.map(({ label, value, Icon, moved: movement }) => (
          <StatCard
            key={label}
            label={label}
            value={value}
            icon={<Icon />}
            bare
            className="[&>p:last-child]:text-[22px]"
            tone={movement === null ? "neutral" : movement.startsWith("−") ? "error" : "success"}
          />
        ))}
      </StatGrid>
      {moved !== null && (
        <p data-kpi-deltas className="flex flex-wrap gap-x-4 gap-y-1 text-xs leading-5 text-muted-foreground">
          {cards.map(({ label, moved: movement }) => (
            <span key={label}>
              {label} 较对照 {movement ?? "—"}
            </span>
          ))}
        </p>
      )}
    </section>
  )
}
