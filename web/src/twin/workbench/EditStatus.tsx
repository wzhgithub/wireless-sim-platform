/**
 * The one line at the top of the workbench that says how far the numbers on screen may be
 * trusted right now (features 5, 36 and 68): an estimate that the engine is recomputing, a scene
 * that is being computed, a recomputation that ended without a run, or the engine's own result.
 *
 * The badge is the console's own `ConfidenceBadge`, so that an estimate reads the same here as on
 * every other twin page. Nothing here asks whether a person is sure of a change; the only button
 * is the one that asks for the exact result now.
 */

import type { ReactElement } from "react"
import { Spinner, StatusTag } from "../../ui/kit"
import { ConfidenceBadge } from "../shared/ConfidenceBadge"
import type { ConfidenceLevel } from "../api/types"
import type { PendingEdit, SceneEstimate } from "./useLiveEditSession"

export interface EditStatusProps {
  /** A session is being opened or a new scene computed: nothing may be changed. */
  readonly busy: boolean
  /** What is being computed for which no estimate is shown; null when nothing is. */
  readonly computing: string | null
  /** Why the scene could not be computed; null when it could. */
  readonly failure: string | null
  readonly pending: PendingEdit | null
  /** The estimate of a scene whose session was opened and whose exact result is not made yet; null when none is. */
  readonly sceneEstimate: SceneEstimate | null
  /** Asks for the session's scene to be computed exactly now. */
  readonly onRunNow: () => void
}

/** What says how far the numbers on screen may be trusted while an edit's exact result is awaited. */
export function PendingBadge({ pending }: { readonly pending: PendingEdit }): ReactElement {
  if (pending.phase === "failed" || pending.phase === "cancelled") {
    return (
      <span role="note" aria-label="数据来源与置信级别" className="inline-flex flex-wrap items-center gap-1.5">
        <StatusTag tone={pending.phase === "failed" ? "error" : "warning"}>
          {pending.phase === "failed" ? "精确重算失败" : "精确重算已取消"}
        </StatusTag>
      </span>
    )
  }
  // An estimate is a model's assumption, shown only until the engine's result replaces it.
  const level: ConfidenceLevel = "model_assumption"
  return <ConfidenceBadge level={level} source={pending.phase === "running" ? "recomputing" : "estimate"} />
}

/** How the scene's numbers stand: estimated, being computed, or the engine's own. */
export function EditStatus({
  busy,
  computing,
  failure,
  pending,
  sceneEstimate = null,
  onRunNow,
}: EditStatusProps): ReactElement {
  if (failure !== null) {
    return (
      <p role="alert" className="flex flex-wrap items-center gap-2 text-foreground">
        <span className="font-medium text-destructive">精确计算没有完成：</span>
        <span className="min-w-0 flex-1">{failure}</span>
        <RetryNowButton disabled={busy} onClick={onRunNow} />
      </p>
    )
  }
  // A scene being switched to is the newest thing going on: its estimate is shown while its exact
  // result is computed, before the estimate of any edit of the session on screen.
  if (sceneEstimate !== null) {
    return (
      <p role="status" aria-label="改动状态" className="flex flex-wrap items-center gap-2 text-foreground">
        <PendingBadge pending={{ seq: 0, label: sceneEstimate.label, phase: "running", estimate: sceneEstimate.estimate, message: "" }} />
        <span>「{sceneEstimate.label}」{sceneEstimate.estimate === null ? "正在估算" : "已按估算显示"}，引擎正在精确重算。</span>
      </p>
    )
  }
  if (pending !== null) {
    const ended = pending.phase === "failed" || pending.phase === "cancelled"
    return (
      <p role="status" aria-label="改动状态" className="flex flex-wrap items-center gap-2 text-foreground">
        <PendingBadge pending={pending} />
        <span>
          {ended
            ? `「${pending.label}」的精确重算${pending.phase === "failed" ? "没有完成" : "已取消"}；画面上的数字是改动之前那次运行的精确结果，不是这次改动的。`
            : `「${pending.label}」已按估算显示，引擎正在精确重算。`}
        </span>
        {ended && pending.message !== "" && <span className="text-muted-foreground">{pending.message}</span>}
        {ended && <RetryNowButton disabled={busy} onClick={onRunNow} />}
      </p>
    )
  }
  if (computing !== null) {
    return (
      <p role="status" aria-label="改动状态" className="flex flex-wrap items-center gap-2 text-foreground">
        <Spinner />
        <span>正在精确计算：{computing}…</span>
      </p>
    )
  }
  return (
    <p role="status" aria-label="改动状态" className="flex flex-wrap items-center gap-2 text-foreground">
      <StatusTag tone="neutral">引擎计算</StatusTag>
      <span className="text-muted-foreground">画面上的数字来自引擎的精确计算。</span>
      <RetryNowButton disabled={busy} onClick={onRunNow} />
    </p>
  )
}

/** The way to ask for the scene to be computed exactly from the beginning, as it stands (feature 39). */
export function RetryNowButton({ disabled, onClick }: { readonly disabled: boolean; readonly onClick: () => void }): ReactElement {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onClick}
      className="cursor-pointer rounded-md border border-border bg-card px-2.5 py-1 text-sm text-foreground transition-colors hover:bg-accent disabled:cursor-not-allowed disabled:opacity-50"
    >
      立即应用并重算
    </button>
  )
}
