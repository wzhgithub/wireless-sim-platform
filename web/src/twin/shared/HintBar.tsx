/**
 * The bar that tells a person, in one line, what they can do where they are (feature 67): the
 * keys that work on the viewport, the way to pick an object, what a colour means here.
 */

import { Lightbulb } from "lucide-react"
import type { ReactElement, ReactNode } from "react"
import { cn } from "../../lib/utils"

export interface HintBarProps {
  readonly children: ReactNode
  /** The bar's name, for a reader who hears the page. */
  readonly label?: string
  readonly className?: string
}

/** One line of guidance for the part of the page it sits above. */
export function HintBar({ children, label, className }: HintBarProps): ReactElement {
  return (
    <p
      role="note"
      aria-label={label}
      className={cn(
        "flex items-start gap-2 rounded-lg border border-border bg-card px-3 py-2 text-xs leading-5 text-muted-foreground",
        className,
      )}
    >
      <Lightbulb aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-warning-text" />
      {children}
    </p>
  )
}
