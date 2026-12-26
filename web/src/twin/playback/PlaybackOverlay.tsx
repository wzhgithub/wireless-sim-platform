/**
 * What covers a view while there is nothing sound to show in it (feature 5): the windows it
 * waits for are still loading, or the numbers on it are an estimate while the engine computes
 * the exact ones. It says which of the two it is, so that nobody takes an estimate for a result
 * or a loading view for an empty one.
 */

import { Loader2 } from "lucide-react"
import type { ReactElement } from "react"
import { cn } from "../../lib/utils"
import type { PlaybackBarControls } from "./PlaybackBar"

export interface PlaybackOverlayProps {
  readonly controls: Pick<PlaybackBarControls, "status" | "buffering">
  /** The numbers on the view are an estimate, shown while the engine recomputes. */
  readonly estimating?: boolean
  readonly className?: string
}

/** What the view is waiting for, in a word; null when it is waiting for nothing. */
export function waitingFor(
  controls: Pick<PlaybackBarControls, "status" | "buffering">,
  estimating: boolean,
): "the engine's exact result" | "the windows of the run" | "the run's shape" | null {
  if (estimating) {
    return "the engine's exact result"
  }
  if (controls.buffering) {
    return "the windows of the run"
  }
  return controls.status === "loading" ? "the run's shape" : null
}

const SENTENCE_OF = {
  "the engine's exact result": "估算中 · 引擎精确重算中：画面上是即时估算，算完后自动替换为精确结果。",
  "the windows of the run": "窗口加载中：正在读取这一段的窗口…",
  "the run's shape": "加载中：正在读取这次运行…",
} as const

/** Covers a view while it waits, and says for what. */
export function PlaybackOverlay({ controls, estimating = false, className }: PlaybackOverlayProps): ReactElement {
  const waiting = waitingFor(controls, estimating)
  if (waiting === null) {
    return <></>
  }
  return (
    <div
      role="status"
      aria-label="加载状态"
      className={cn("absolute inset-0 z-20 flex items-center justify-center bg-background/70", className)}
    >
      <p className="flex items-center gap-2 rounded-lg border border-border bg-card px-4 py-3 text-sm leading-5 text-foreground shadow-card">
        <Loader2 aria-hidden="true" className="size-4 animate-spin text-muted-foreground" />
        {SENTENCE_OF[waiting]}
      </p>
    </div>
  )
}
