/**
 * How busy a base station's Physical Resource Blocks were over a window (feature 65), as a meter:
 * the share of its blocks in use, read from the engine's own allocation statistics.
 *
 * The meter says its measure to a reader who hears the page as well as to one who sees it, and
 * the number is written beside it — colour alone says nothing here. A run on the containerized
 * engine may report no allocation at all; that is a load of zero, and is shown as one.
 */

import type { ReactElement } from "react"
import { cn } from "../../lib/utils"
import { formatPercent } from "./formatters"

export interface PrbLoadBarProps {
  /** The share of the station's Physical Resource Blocks in use over the window, from 0 to 1. */
  readonly utilization: number
  /** The meter's name; a table gives each one the station it is of. */
  readonly label?: string
  /** Whether the share is written beside the meter. */
  readonly withText?: boolean
  readonly className?: string
}

/** The colour the fill takes as the load grows: the accent, then a caution, then what is too much. */
function fillClass(percent: number): string {
  if (percent >= 90) {
    return "bg-destructive"
  }
  return percent >= 70 ? "bg-warning" : "bg-control"
}

/** A base station's load over a window, as a meter. */
export function PrbLoadBar({ utilization, label = "PRB 负载", withText = true, className }: PrbLoadBarProps): ReactElement {
  const percent = Math.round(Math.min(1, Math.max(0, Number.isFinite(utilization) ? utilization : 0)) * 100)
  return (
    <span className={cn("inline-flex min-w-0 items-center gap-2", className)}>
      <span
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        aria-valuetext={formatPercent(utilization)}
        className="block h-2 w-24 min-w-12 overflow-hidden rounded-full bg-control/15"
      >
        <span className={cn("block h-full rounded-full transition-[width]", fillClass(percent))} style={{ width: `${percent}%` }} />
      </span>
      {withText && <span className="text-sm leading-5 tabular-nums text-foreground">{formatPercent(utilization)}</span>}
    </span>
  )
}
