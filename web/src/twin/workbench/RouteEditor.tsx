/**
 * The routes of a place and their corners, and where a terminal that follows one stands (feature
 * 20).
 *
 * A route is a list of corners in the venue's metres. A corner is added where the plan is clicked
 * — the button arms a tool and the next click appends a corner — and an existing corner is moved by
 * its handle on the plan. Whether the route closes on itself and how fast it is walked are set
 * here; each change takes effect as it is made.
 *
 * A route is only a path until a node is told to follow it. That is a change to how the node moves,
 * which no live edit can carry: a session is opened on the scene as it then stands.
 */

import { useState } from "react"
import type { ReactElement } from "react"
import { Button, CheckField, LabeledField, Panel, SelectBox } from "../../ui/kit"
import { useTerminology } from "../terminology/TerminologyProvider"
import { isLockedNode, profileOf } from "./liveEditModel"
import type { WorkbenchDraft } from "./liveEditModel"
import { Slider } from "./fields"
import { routeLengths } from "./coverageMath"

export interface RouteEditorProps {
  readonly draft: WorkbenchDraft
  readonly disabled: boolean
  readonly selectedRouteId: string | null
  /** The tool that appends a corner where the plan is clicked next is armed. */
  readonly addingCorner: boolean
  readonly onSelectRoute: (routeId: string) => void
  /** Arms the tool that appends a corner where the plan is clicked next. */
  readonly onAddCorner: () => void
  /** Takes the last corner away; a route keeps at least two. */
  readonly onRemoveLastCorner: () => void
  readonly onDelete: (routeId: string) => void
  readonly onSet: (routeId: string, field: "closed_loop" | "default_speed_mps", value: boolean | number) => void
  /** Makes a terminal follow a route from its corners as they are now. */
  readonly onFollow: (nodeId: string, routeId: string) => void
}

/** The routes of the place, their corners, and the terminals that may follow them. */
export function RouteEditor({
  draft,
  disabled,
  selectedRouteId,
  addingCorner,
  onSelectRoute,
  onAddCorner,
  onRemoveLastCorner,
  onDelete,
  onSet,
  onFollow,
}: RouteEditorProps): ReactElement {
  const { t } = useTerminology()
  const [followerId, setFollowerId] = useState<string | null>(null)
  const routes = draft.venue.routes
  const route = routes.find((item) => item.route_id === selectedRouteId) ?? routes[0] ?? null
  const followers = draft.terminalIds.filter((nodeId) => !isLockedNode(draft, nodeId))
  const follower = followers.find((nodeId) => nodeId === followerId) ?? followers[0] ?? null
  const length = route === null ? null : routeLengths(route.waypoints_m, route.closed_loop).total

  return (
    <Panel label="路线与航点" description="航点是场所里的坐标（米）。点击平面即可为所选路线追加航点；拖动航点可移动它。">
      <div className="flex min-w-0 flex-col gap-3">
        {route === null ? (
          <p className="text-sm text-muted-foreground">这个场所没有路线。</p>
        ) : (
          <>
            <LabeledField label="路线">
              <SelectBox value={route.route_id} disabled={disabled} onChange={(event) => onSelectRoute(event.target.value)}>
                {routes.map((item) => (
                  <option key={item.route_id} value={item.route_id}>
                    {item.name === "" ? item.route_id : item.name}
                  </option>
                ))}
              </SelectBox>
            </LabeledField>
            <p className="text-sm text-muted-foreground">
              {route.waypoints_m.length} 个航点 · 全长 {length === null ? "—" : length.toFixed(1)} m · {route.closed_loop ? "闭环" : "不闭环"}
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="outline" size="sm" disabled={disabled} aria-pressed={addingCorner} onClick={onAddCorner}>
                添加航点
              </Button>
              <Button variant="outline" size="sm" disabled={disabled || route.waypoints_m.length <= 2} onClick={onRemoveLastCorner}>
                撤销末尾航点
              </Button>
              <Button variant="outline" size="sm" disabled={disabled} onClick={() => onDelete(route.route_id)}>
                删除路线
              </Button>
            </div>
            <CheckField
              label="闭环路线"
              checked={route.closed_loop}
              disabled={disabled}
              onChange={(closed) => onSet(route.route_id, "closed_loop", closed)}
            />
            <Slider
              label="路线速度 (m/s)"
              value={route.default_speed_mps}
              min={0.2}
              max={5}
              step={0.1}
              disabled={disabled}
              read={(value) => `${value.toFixed(1)} m/s`}
              onCommit={(value) => onSet(route.route_id, "default_speed_mps", value)}
            />
            {follower !== null && (
              <div className="flex min-w-0 flex-col gap-2 rounded-lg border border-border bg-muted/30 p-3">
                <LabeledField label={t("Terminal Node")}>
                  <SelectBox value={follower} disabled={disabled} onChange={(event) => setFollowerId(event.target.value)}>
                    {followers.map((nodeId) => (
                      <option key={nodeId} value={nodeId}>
                        {nodeId}
                      </option>
                    ))}
                  </SelectBox>
                </LabeledField>
                <div>
                  <Button variant="outline" size="sm" disabled={disabled} onClick={() => onFollow(follower, route.route_id)}>
                    让终端沿此路线行走
                  </Button>
                </div>
              </div>
            )}
          </>
        )}
        {follower !== null && (
          <p className="text-xs leading-5 text-muted-foreground">
            {follower} 的移动方式：{profileOf(draft, follower)?.mobility.type ?? "未知"}。
          </p>
        )}
      </div>
    </Panel>
  )
}
