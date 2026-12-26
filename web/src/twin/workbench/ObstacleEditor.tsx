/**
 * The bodies of a place, and the way to change them (feature 19): which stand in the venue, what
 * each is and what it costs a radio wave, and the way to add one, move it, size it and take it
 * away.
 *
 * A body is added where the plan is clicked: the button arms a tool, the next click on the ground
 * places the body, and the tool gives itself up. A body is moved by its handle on the plan, and
 * sized here. What a body costs a wave and how high it stands are the experiment's two sliders.
 *
 * A body the venue's Live Site owns is listed with a lock and nothing else: it cannot be chosen,
 * moved, sized or taken away, here or on the plan.
 */

import type { ReactElement } from "react"
import { Button, Panel } from "../../ui/kit"
import type { Vec3 } from "../api/types"
import { useTerminology } from "../terminology/TerminologyProvider"
import { isLockedObstacle, obstacleIsEditable } from "./liveEditModel"
import type { WorkbenchDraft } from "./liveEditModel"
import { NumberField } from "./fields"
import { LockBadge } from "./LiveSiteGuard"

export interface ObstacleEditorProps {
  readonly draft: WorkbenchDraft
  readonly disabled: boolean
  readonly selectedId: string | null
  /** The tool that places a body on the plan is armed. */
  readonly placing: boolean
  readonly onSelect: (obstacleId: string) => void
  /** Arms the tool that places a body where the plan is clicked next. */
  readonly onPlace: () => void
  readonly onDelete: (obstacleId: string) => void
  /** Sets a body's extent on the three axes, in metres. */
  readonly onResize: (obstacleId: string, size: Vec3) => void
}

const SHAPE_WORD: Readonly<Record<string, string>> = { box: "长方体", polygon: "多边形", cylinder: "圆柱" }

/** The bodies of the place, with the way to add, choose, size and take one away. */
export function ObstacleEditor({ draft, disabled, selectedId, placing, onSelect, onPlace, onDelete, onResize }: ObstacleEditorProps): ReactElement {
  const { t } = useTerminology()
  const bodies = draft.venue.obstacles
  const chosen = bodies.find((obstacle) => obstacle.obstacle_id === selectedId && obstacleIsEditable(draft, obstacle.obstacle_id))
  return (
    <Panel label="遮挡物" description={`场所里会挡住电波的东西（${t("Venue Obstacle")}）。选一个后在平面图上拖动它；带锁的属于现场，不能改动。`}>
      <div className="flex min-w-0 flex-col gap-3">
        <ul aria-label="遮挡物" className="flex min-w-0 flex-col divide-y divide-border">
          {bodies.map((obstacle) => {
            const editable = obstacleIsEditable(draft, obstacle.obstacle_id)
            const [width, depth, height] = obstacle.size_m
            return (
              <li key={obstacle.obstacle_id} data-obstacle-row={obstacle.obstacle_id} className="flex flex-wrap items-center gap-2 py-2 text-sm">
                {editable ? (
                  <label className="flex min-w-0 cursor-pointer items-center gap-2 has-disabled:cursor-not-allowed">
                    <input
                      type="radio"
                      name="workbench-obstacle"
                      aria-label={`选择遮挡物 ${obstacle.obstacle_id}`}
                      checked={chosen?.obstacle_id === obstacle.obstacle_id}
                      disabled={disabled}
                      onChange={() => onSelect(obstacle.obstacle_id)}
                    />
                    <span className="truncate text-foreground">{obstacle.name === "" ? obstacle.obstacle_id : obstacle.name}</span>
                  </label>
                ) : (
                  <span className="min-w-0 truncate text-foreground">{obstacle.name === "" ? obstacle.obstacle_id : obstacle.name}</span>
                )}
                <span className="font-mono text-xs text-muted-foreground">{obstacle.obstacle_id}</span>
                <span className="text-xs text-muted-foreground">
                  {SHAPE_WORD[obstacle.shape] ?? obstacle.shape} · {width}×{depth}×{height} m · {obstacle.attenuation_db} dB
                </span>
                {isLockedObstacle(draft, obstacle.obstacle_id) && <LockBadge />}
                {!isLockedObstacle(draft, obstacle.obstacle_id) && !editable && (
                  <span className="text-xs text-muted-foreground">场所标为不可编辑</span>
                )}
              </li>
            )
          })}
        </ul>
        {chosen !== undefined && (
          <div className="flex min-w-0 flex-col gap-3 rounded-lg border border-border bg-muted/30 p-3">
            <p className="text-sm font-medium text-foreground">尺寸：{chosen.name === "" ? chosen.obstacle_id : chosen.name}</p>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <NumberField
                label="宽 (m)"
                value={chosen.size_m[0]}
                step={0.5}
                disabled={disabled}
                onCommit={(value) => onResize(chosen.obstacle_id, [value, chosen.size_m[1], chosen.size_m[2]])}
              />
              <NumberField
                label="深 (m)"
                value={chosen.size_m[1]}
                step={0.5}
                disabled={disabled}
                onCommit={(value) => onResize(chosen.obstacle_id, [chosen.size_m[0], value, chosen.size_m[2]])}
              />
              <NumberField
                label="高 (m)"
                value={chosen.size_m[2]}
                step={0.5}
                disabled={disabled}
                onCommit={(value) => onResize(chosen.obstacle_id, [chosen.size_m[0], chosen.size_m[1], value])}
              />
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="outline" size="sm" disabled={disabled} onClick={() => onDelete(chosen.obstacle_id)}>
                删除遮挡物 {chosen.obstacle_id}
              </Button>
            </div>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" size="sm" disabled={disabled} aria-pressed={placing} onClick={onPlace}>
            添加遮挡物
          </Button>
          <span className="text-xs leading-5 text-muted-foreground">
            {placing ? "已选好位置工具：在二维平面上点击要放置的位置。" : "点击后在二维平面上点击，即可在那里放一个长方体。"}
          </span>
        </div>
      </div>
    </Panel>
  )
}
