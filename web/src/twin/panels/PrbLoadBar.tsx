/**
 * How busy a base station's Physical Resource Blocks were over a window (feature 65), as a meter:
 * the share of its blocks in use, read from the engine's own allocation statistics.
 *
 * The meter says its measure to a reader who hears the page as well as to one who sees it, and
 * the number is written beside it — colour alone says nothing here. A run on the containerized
 * engine may report no allocation at all; that is a load of zero, and is shown as one. Where
 * nothing has measured the load — a scene shown as the preview of its script — the meter is empty
 * and reads a dash.
 *
 * Where the blocks are divided among terminals, the bar is stacked: one share for each terminal
 * they were given to and the share left idle, each named beside the bar in a legend, so that a
 * share is never known by its colour alone.
 */

import type { ReactElement } from "react"
import { cn } from "../../lib/utils"
import { formatPercent } from "./formatters"

/** One share of a station's blocks over a window. */
export interface PrbShare {
  /** What the share was given to: a terminal's id. */
  readonly label: string
  /** How much of the whole bar the share takes, from 0 to 1. */
  readonly value: number
  /** The share's colour: its place among `SHARE_GROUNDS`, counted from zero. */
  readonly slot: number
}

export interface PrbLoadBarProps {
  /** The share of the station's Physical Resource Blocks in use over the window, from 0 to 1; null where nothing has measured it. */
  readonly utilization: number | null
  /** The meter's name; a table gives each one the station it is of. */
  readonly label?: string
  /** Whether the number is written beside the meter. */
  readonly withText?: boolean
  /** The blocks in use, one share for each terminal they were given to; the bar is then stacked, and what is left idle closes it. */
  readonly shares?: readonly PrbShare[]
  /** Whether the bar takes the whole room it is given, as a stacked bar in a table of the dock does. */
  readonly stacked?: boolean
  readonly className?: string
}

/**
 * The ground of each share by its place, as a class written out for each place: the chart palette's
 * own order — blue, teal, purple, orange — and then the quiet grey-blue of what is neither one thing
 * nor another, for the terminals named together. Each is a colour the design system names
 * (`src/index.css`), so the stylesheet tool writes a rule for it.
 */
export const SHARE_GROUNDS: readonly string[] = ["bg-blue", "bg-teal", "bg-purple", "bg-orange", "bg-idle"]

/** The ground of the share left idle: the same grey-blue, a quarter solid. */
const IDLE_GROUND = "bg-idle/25"

/** What the idle share is called. */
const IDLE = "空闲"

/** The colour the fill takes as the load grows: the accent, then a caution, then what is too much. */
function fillClass(percent: number): string {
  if (percent >= 90) {
    return "bg-destructive"
  }
  return percent >= 70 ? "bg-warning" : "bg-control"
}

/** A share kept to the bar: nothing below zero, and a share that is not a number is nothing. */
const inBar = (value: number): number => (Number.isFinite(value) ? Math.max(0, value) : 0)

/** The shares of a stacked bar as they are drawn: each kept to the bar, and together no more than the bar. */
function sharesInBar(shares: readonly PrbShare[]): readonly { readonly label: string; readonly value: number; readonly slot: number | "idle"; readonly ground: string }[] {
  const kept = shares.map((share) => ({ label: share.label, value: inBar(share.value), slot: share.slot, ground: SHARE_GROUNDS[share.slot] ?? SHARE_GROUNDS[0] ?? "" }))
  const total = kept.reduce((sum, share) => sum + share.value, 0)
  // Shares that together overrun the bar are scaled back to it, each keeping its share of the whole.
  const drawn = total > 1 ? kept.map((share) => ({ ...share, value: share.value / total })) : kept
  const idle = 1 - Math.min(1, total)
  return idle > 1e-9 ? [...drawn, { label: IDLE, value: idle, slot: "idle" as const, ground: IDLE_GROUND }] : drawn
}

/** A base station's load over a window, as a meter. */
export function PrbLoadBar({ utilization, label = "PRB 负载", withText = true, shares, stacked = false, className }: PrbLoadBarProps): ReactElement {
  // What the meter reads is the share in use, where anything measured it: shares alone say how the
  // blocks were divided, and not how many were used. A share that is not a number is a load of zero.
  const measured = utilization !== null
  const used: number = typeof utilization === "number" && Number.isFinite(utilization) ? utilization : 0
  const percent = measured ? Math.round(Math.min(1, Math.max(0, used)) * 100) : 0
  const stackedShares = shares === undefined ? [] : sharesInBar(shares)
  return (
    <span className={cn("inline-flex min-w-0 flex-col gap-1", stacked && "w-full", className)}>
      <span className="flex min-w-0 items-center gap-2">
        <span
          role="meter"
          aria-label={label}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={measured ? percent : undefined}
          aria-valuetext={measured ? formatPercent(used) : "—"}
          className={cn("block h-2 overflow-hidden rounded-chip bg-control/15", stacked ? "h-[23px] w-full flex-1 rounded-chip" : "w-24 min-w-12")}
        >
          {stackedShares.length > 0 ? (
            stackedShares.map((share) => (
              <span
                key={share.label}
                data-share={share.label}
                data-share-of-bar={share.value}
                data-slot={share.slot}
                aria-hidden="true"
                className={cn("block h-full", share.ground)}
                style={{ width: `${share.value * 100}%` }}
              />
            ))
          ) : (
            <span aria-hidden="true" className={cn("block h-full rounded-full transition-[width]", fillClass(percent))} style={{ width: `${measured ? percent : 0}%` }} />
          )}
        </span>
        {withText && <span className="text-sm leading-5 tabular-nums text-foreground">{measured ? formatPercent(used) : "—"}</span>}
      </span>
      {stackedShares.length > 0 && (
        <span className="twin-monitor-prb-legend">
          {stackedShares.map((share) => (
            <span key={share.label}>
              <i aria-hidden="true" className={share.ground} />
              {share.label}
            </span>
          ))}
        </span>
      )}
    </span>
  )
}
