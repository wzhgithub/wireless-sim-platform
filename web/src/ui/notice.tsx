/**
 * What a page says and shows between its content: a request that was refused, a page that is
 * waiting, and a page that has nothing to list.
 */

import { AlertCircle, Inbox } from "lucide-react"
import type { ReactElement, ReactNode } from "react"
import { cn } from "../lib/utils"
import { Button } from "./button"

/** The ground of what went wrong: a card's edge turned to red. */
export const noticeFrameClasses =
  "flex items-start gap-2.5 rounded-lg border border-red-200 bg-red-50/60 p-3 dark:border-red-500/25 dark:bg-red-500/5"

/** The ground of a request that was refused: a card, with what says so in amber. */
export const politeNoticeClasses =
  "flex items-start gap-2.5 rounded-lg border border-border bg-card p-3 shadow-card"

const markOfTone = {
  error: "text-destructive",
  warning: "text-amber-600 dark:text-amber-400",
}

/**
 * The frame the console's refusals wear: the warning mark and the body that carries the page's
 * sentences, laid out as the row a notice draws. A refusal puts its own words in the body; the
 * alert form of the frame is AlertNotice, and the shared result views (src/results/RequestStates)
 * dress the same frame.
 */
export function NoticeFrame({
  children,
  tone = "error",
}: {
  readonly children: ReactNode
  readonly tone?: keyof typeof markOfTone
}): ReactElement {
  return (
    <>
      <span aria-hidden="true" className={cn("mt-0.5 flex shrink-0 [&_svg]:size-4", markOfTone[tone])}>
        <AlertCircle />
      </span>
      <div className="notice-body min-w-0 flex-1 text-sm leading-5">{children}</div>
    </>
  )
}

export interface AlertNoticeProps {
  /** The page's own sentence(s) about what was refused. */
  readonly children: ReactNode
  /** When given, a 重试 button that calls it, inside the alert. */
  readonly onRetry?: () => void
}

/**
 * A refused request, in one alert: the console's notice frame carrying the page's own sentence
 * and — when there is a way back — its 重试. A page whose reader must hear of the refusal through
 * the page itself keeps one of these; a notice that may wait politely is ErrorNotice's
 * (src/results/RequestStates).
 */
export function AlertNotice({ children, onRetry }: AlertNoticeProps): ReactElement {
  return (
    <div role="alert" className={cn(noticeFrameClasses, "w-full")}>
      <NoticeFrame>{children}</NoticeFrame>
      {onRetry !== undefined && (
        <Button variant="outline" size="sm" className="shrink-0 bg-card" onClick={onRetry}>
          重试
        </Button>
      )}
    </div>
  )
}

export interface EmptyStateProps {
  /** What is missing, as a heading. */
  readonly title: string
  /** What to do instead, when there is a next step. */
  readonly hint?: ReactNode
  /** A way to act on the hint, when there is one. */
  readonly action?: ReactNode
  /** An icon that stands for what is missing; an empty tray by default. */
  readonly icon?: ReactNode
  readonly className?: string
}

/** What a page shows when the gateway answered and there is nothing to list. */
export function EmptyState({ title, hint, action, icon, className }: EmptyStateProps): ReactElement {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center rounded-xl border border-dashed border-border px-6 py-12 text-center",
        className,
      )}
    >
      <span
        aria-hidden="true"
        className="flex size-12 items-center justify-center rounded-full bg-muted text-muted-foreground [&_svg]:size-6"
      >
        {icon ?? <Inbox />}
      </span>
      <h2 className="mt-4 text-sm leading-5 font-semibold text-foreground">{title}</h2>
      {hint !== undefined && (
        <p className="mt-1 max-w-md text-sm leading-6 text-muted-foreground">{hint}</p>
      )}
      {action !== undefined && <div className="mt-4">{action}</div>}
    </div>
  )
}
