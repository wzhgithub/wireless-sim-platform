/**
 * The state of a thing in a word: a tag on a soft ground of the colour that state has, with a dot
 * of the same colour, so that the colour is never the only sign of it.
 */

import type { ReactElement, ReactNode } from "react"
import { cn } from "../lib/utils"

export type Tone = "success" | "error" | "warning" | "processing" | "neutral"

const toneClasses: Record<Tone, string> = {
  success:
    "bg-success/10 text-success-text ring-success/25",
  error: "bg-destructive/10 text-destructive ring-destructive/25 dark:bg-destructive/15 dark:text-red-300",
  warning:
    "bg-warning/10 text-warning-text ring-warning/30",
  processing:
    "bg-info/10 text-info-text ring-info/25",
  neutral:
    "bg-muted text-muted-foreground ring-border",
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
