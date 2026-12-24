/**
 * The state of a thing in a word: a tag on a soft ground of the colour that state has, with a dot
 * of the same colour, so that the colour is never the only sign of it.
 */

import type { ReactElement, ReactNode } from "react"
import { cn } from "../lib/utils"

export type Tone = "success" | "error" | "warning" | "processing" | "neutral"

const toneClasses: Record<Tone, string> = {
  success:
    "bg-emerald-50 text-emerald-700 ring-emerald-600/20 dark:bg-emerald-500/10 dark:text-emerald-300 dark:ring-emerald-400/20",
  error: "bg-red-50 text-red-700 ring-red-600/20 dark:bg-red-500/10 dark:text-red-300 dark:ring-red-400/20",
  warning:
    "bg-amber-50 text-amber-800 ring-amber-600/25 dark:bg-amber-500/10 dark:text-amber-300 dark:ring-amber-400/20",
  processing:
    "bg-blue-50 text-blue-700 ring-blue-600/20 dark:bg-blue-500/10 dark:text-blue-300 dark:ring-blue-400/20",
  neutral:
    "bg-zinc-100 text-zinc-700 ring-zinc-500/20 dark:bg-zinc-500/10 dark:text-zinc-300 dark:ring-zinc-400/20",
}

/** The dot of a state that is still going: it breathes, where a state that has ended is still. */
const unsettledTones: ReadonlySet<Tone> = new Set(["processing", "warning"])

export interface StatusTagProps {
  readonly tone: Tone
  readonly className?: string
  readonly children: ReactNode
}

/** The state of a thing — a job, a user — in a word on a ground of its colour. */
export function StatusTag({ tone, className, children }: StatusTagProps): ReactElement {
  return (
    <span
      className={cn(
        "inline-flex max-w-full items-center gap-1.5 rounded-full px-2 py-0.5 text-xs leading-5 font-medium whitespace-nowrap ring-1 ring-inset",
        toneClasses[tone],
        className,
      )}
    >
      <span
        aria-hidden="true"
        className={cn("size-1.5 shrink-0 rounded-full bg-current", unsettledTones.has(tone) && "animate-pulse")}
      />
      {children}
    </span>
  )
}

export interface BadgeProps {
  /** A word that is not a state but sorts a thing: the kind of a job, the role of a user. */
  readonly tone?: "outline" | "soft"
  readonly className?: string
  readonly children: ReactNode
}

/** A word that sorts a thing, on a ground quieter than a state's. */
export function Badge({ tone = "outline", className, children }: BadgeProps): ReactElement {
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-md border px-1.5 py-0.5 text-xs leading-5 font-medium whitespace-nowrap",
        tone === "outline"
          ? "border-border bg-card text-muted-foreground"
          : "border-transparent bg-secondary text-secondary-foreground",
        className,
      )}
    >
      {children}
    </span>
  )
}
