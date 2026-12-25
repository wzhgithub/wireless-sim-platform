/**
 * What of a place belongs to its Live Site, and the way back to an earlier scene (features 19,
 * 36 and 62).
 *
 * A venue's `site_boundary` says which stations and which bodies are the site's own. They are
 * shown here with a lock, named, and their boundary statement is written out — and every control
 * that could change one of them is disabled before any request could leave the page, since the
 * gateway would refuse it with 403 `SITE_BOUNDARY_LOCKED` all the same.
 *
 * Beside them are the three ways back: an edit undone or made again, every edit taken back at
 * once (恢复默认), and the site itself put as its factory default has it (恢复现场), which is the
 * gateway's own doing.
 */

import { Lock } from "lucide-react"
import type { ReactElement } from "react"
import { Button, Panel, StatusTag } from "../../ui/kit"
import { useTerminology } from "../terminology/TerminologyProvider"
import type { WorkbenchDraft } from "./liveEditModel"

/** The mark of what belongs to a Live Site: read, and never changed. */
export function LockBadge({ className }: { readonly className?: string }): ReactElement {
  return (
    <span
      role="note"
      aria-label="现场锁定"
      title="这个对象属于现场（Live Site）：只被读取，不被修改。网关也会拒绝改动它的请求。"
      className={`inline-flex items-center gap-1 rounded-md border border-border bg-muted px-1.5 py-0.5 text-xs leading-5 text-muted-foreground ${className ?? ""}`}
    >
      <Lock aria-hidden="true" className="size-3 shrink-0" />
      现场锁定 · 只读
    </span>
  )
}

export interface LiveSiteGuardProps {
  readonly draft: WorkbenchDraft | null
  readonly canUndo: boolean
  readonly canRedo: boolean
  /** No edit may be made now: no scene is open, or one is being computed. */
  readonly disabled: boolean
  readonly onUndo: () => void
  readonly onRedo: () => void
  readonly onRestoreDefaults: () => void
  readonly onRestoreSite: () => void
}

/** The venue's Live Site, and the way back to an earlier scene. */
export function LiveSiteGuard({
  draft,
  canUndo,
  canRedo,
  disabled,
  onUndo,
  onRedo,
  onRestoreDefaults,
  onRestoreSite,
}: LiveSiteGuardProps): ReactElement {
  const { t } = useTerminology()
  const boundary = draft?.venue.site_boundary
  const hasSite = boundary?.has_live_site === true
  const lockedStations = draft?.stationIds.filter((nodeId) => draft.lockedNodeIds.includes(nodeId)) ?? []
  const lockedBodies = draft?.venue.obstacles.filter((obstacle) => draft.lockedObstacleIds.includes(obstacle.obstacle_id)) ?? []
  return (
    <Panel
      label="现场边界与恢复"
      description="属于现场（Live Site）的对象只被读取；这里的按钮把场景恢复到更早的状态。"
    >
      <div className="flex min-w-0 flex-col gap-3">
        {draft === null ? (
          <p className="text-sm text-muted-foreground">打开一个场景后，这里列出它的现场边界。</p>
        ) : hasSite ? (
          <div className="flex min-w-0 flex-col gap-2">
            <p className="text-sm text-foreground">
              <span className="font-medium">现场边界：</span>
              {boundary?.boundary_statement === "" ? "现场设备只被读取，不被修改。" : boundary?.boundary_statement}
            </p>
            <ul aria-label="现场锁定的对象" className="flex min-w-0 flex-col gap-1.5 text-sm">
              {lockedStations.map((nodeId) => (
                <li key={nodeId} data-site-locked-id={nodeId} className="flex flex-wrap items-center gap-2">
                  <span className="font-mono">{nodeId}</span>
                  <span className="text-xs text-muted-foreground">{t("Base Station")}</span>
                  <LockBadge />
                </li>
              ))}
              {lockedBodies.map((obstacle) => (
                <li key={obstacle.obstacle_id} data-site-locked-id={obstacle.obstacle_id} className="flex flex-wrap items-center gap-2">
                  <span className="font-mono">{obstacle.obstacle_id}</span>
                  {obstacle.name !== "" && <span className="text-xs text-muted-foreground">{obstacle.name}</span>}
                  <LockBadge />
                </li>
              ))}
            </ul>
            <p className="text-xs leading-5 text-muted-foreground">
              {lockedStations.length} 个基站、{lockedBodies.length} 个遮挡物属于现场；网关对改动它们的请求回答 403。
            </p>
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">这个场所没有现场（Live Site）边界，场景里的对象都可以改动。</p>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" size="sm" disabled={disabled || !canUndo} onClick={onUndo}>
            撤销
          </Button>
          <Button variant="outline" size="sm" disabled={disabled || !canRedo} onClick={onRedo}>
            重做
          </Button>
          <Button variant="outline" size="sm" disabled={disabled || !canUndo} onClick={onRestoreDefaults}>
            恢复默认
          </Button>
          <Button variant="outline" size="sm" disabled={disabled || !hasSite} onClick={onRestoreSite}>
            恢复现场
          </Button>
          <StatusTag tone={disabled ? "warning" : "success"}>{disabled ? "计算中，暂不能编辑" : "可以编辑"}</StatusTag>
        </div>
      </div>
    </Panel>
  )
}
