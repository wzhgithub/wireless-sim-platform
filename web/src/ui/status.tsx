/**
 * The state of a thing in a word: a tag on the tint of the colour that state has, with a dot of
 * the same colour and the word in the colour's step for text, so that the colour is never the
 * only sign of it — the word is.
 *
 * Each state keeps the colour the reference pages give its meaning: what runs and what went
 * right is teal, a warning is orange, what went wrong is red, and what is still going is blue.
 */

import type { ReactElement, ReactNode } from "react"
import { cn } from "../lib/utils"

export type Tone = "success" | "error" | "warning" | "processing" | "neutral"

/** A state's tint and its word's colour, by the state. */
const toneClasses: Record<Tone, string> = {
  success: "bg-teal-soft text-teal-text",
  error: "bg-red-soft text-red-text",
  warning: "bg-orange-soft text-orange-text",
  processing: "bg-blue-soft text-blue-text",
  neutral: "bg-secondary text-secondary-foreground",
}

/** The dot of a state that is still going: it breathes, where a state that has ended is still. */
const unsettledTones: ReadonlySet<Tone> = new Set(["processing", "warning"])

export interface StatusTagProps {
  readonly tone: Tone
  readonly className?: string
  readonly children: ReactNode
}

/** The state of a thing — a job, a user — in a word on the tint of its colour. */
export function StatusTag({ tone, className, children }: StatusTagProps): ReactElement {
  return (
    <span
      className={cn(
        "inline-flex max-w-full items-center gap-1.5 rounded-tag px-2 py-0.5 text-xs leading-5 font-medium whitespace-nowrap",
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

/** A word that sorts a thing, quieter than a state: white with a hairline, or on a chip's ground. */
export function Badge({ tone = "outline", className, children }: BadgeProps): ReactElement {
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-tag border px-2 py-0.5 text-xs leading-5 font-medium whitespace-nowrap",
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
