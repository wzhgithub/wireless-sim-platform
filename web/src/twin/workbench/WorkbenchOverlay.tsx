/**
 * The workbench's own layer over the plan (features 19, 20 and 72): the routes of the venue, the
 * handles by which a body, a corner of a route or a terminal is dragged, and — while a tool is
 * armed — the sheet that takes a click on the ground.
 *
 * It is drawn as children of the viewport, in the venue's own metres, and changes nothing there.
 * Everything it draws lets the pointer through except its handles, so that the plan is panned and
 * its nodes picked as on every twin page. A handle takes the pointer when it is pressed, follows
 * it until it is let go, and tells the page where — once, at the end, so that a drag is one edit
 * and not one for every point it passes through.
 *
 * What belongs to a Live Site has no handle: the gateway would refuse to move it all the same.
 */

import { useEffect, useRef, useState } from "react"
import type { PointerEvent as ReactPointerEvent, ReactElement } from "react"
import { useChartTheme } from "../../ui/chartTheme"
import type { Vec3 } from "../api/types"
import type { TwinScene } from "../shared/twinScene"
import { fitView, screenToVenue } from "../viewport2d/projection"
import type { PlanView } from "../viewport2d/projection"
import { isLockedNode, obstacleIsEditable } from "./liveEditModel"
import type { WorkbenchDraft } from "./liveEditModel"

/** A tool that is armed: the next click on the ground places something. */
export type PlanTool = "add-obstacle" | "add-waypoint"

/** A handle of the plan, and what it moves. */
export type PlanHandle =
  | { readonly kind: "obstacle"; readonly obstacleId: string; readonly height: number }
  | { readonly kind: "waypoint"; readonly routeId: string; readonly index: number; readonly height: number }
  | { readonly kind: "node"; readonly nodeId: string; readonly height: number }

/** Something let go at a place on the plan, in metres. */
export type PlanDrop = PlanHandle & { readonly position: Vec3 }

export interface WorkbenchOverlayProps {
  readonly scene: TwinScene
  /** How the plan is viewed; null until the viewport has said, when the whole place is assumed. */
  readonly view: PlanView | null
  readonly draft: WorkbenchDraft
  readonly tool: PlanTool | null
  /** Nothing may be changed now: no handle takes the pointer. */
  readonly disabled: boolean
  readonly selectedObstacleId: string | null
  readonly selectedRouteId: string | null
  /** A click on the ground while a tool is armed. */
  readonly onGroundClick: (point: readonly [number, number]) => void
  /** A handle let go at a place. */
  readonly onDrop: (drop: PlanDrop) => void
}

/** How far a pointer must move before its press is a drag and not a click, in pixels. */
const DRAG_THRESHOLD_PX = 3

/** The least pixels a metre takes, as the viewport never draws a place smaller than this. */
const LEAST_SCALE = 0.05

/** The point of the place a pointer event is over, read from the plan's own rectangle. */
function venuePointOf(clientX: number, clientY: number, svg: SVGSVGElement | null, scene: TwinScene, view: PlanView | null): readonly [number, number] {
  const rect = svg?.getBoundingClientRect()
  const width = rect?.width ?? 0
  const height = rect?.height ?? 0
  const seen = view ?? fitView(scene.bounds, width, height)
  return screenToVenue(seen, clientX - (rect?.left ?? 0), clientY - (rect?.top ?? 0), width, height)
}

/** A point kept inside the place. */
function inside(scene: TwinScene, point: readonly [number, number]): readonly [number, number] {
  const { minX, maxX, minY, maxY } = scene.bounds
  return [Math.min(maxX, Math.max(minX, point[0])), Math.min(maxY, Math.max(minY, point[1]))]
}

/** Whether a press and a release are the same click, or a drag. */
const isClick = (press: { readonly x: number; readonly y: number }, clientX: number, clientY: number): boolean =>
  Math.hypot(clientX - press.x, clientY - press.y) < DRAG_THRESHOLD_PX

/** What a handle is called, for a reader and for a test. */
const WORD_OF_KIND = { obstacle: "移动遮挡物", waypoint: "拖动航点", node: "移动终端" } as const

function handleName(handle: PlanHandle): string {
  if (handle.kind === "waypoint") {
    return `${WORD_OF_KIND.waypoint} ${handle.routeId} 第 ${handle.index + 1} 个`
  }
  return `${WORD_OF_KIND[handle.kind]} ${handle.kind === "node" ? handle.nodeId : handle.obstacleId}`
}

/** A handle on the plan: pressed, it takes the pointer and follows it, and says where it was let go if it moved. */
function Handle({
  scene,
  view,
  disabled,
  x,
  y,
  radiusPx,
  handle,
  fill,
  testAttribute,
  onDrop,
}: {
  readonly scene: TwinScene
  readonly view: PlanView | null
  readonly disabled: boolean
  readonly x: number
  readonly y: number
  readonly radiusPx: number
  readonly handle: PlanHandle
  readonly fill: string
  /** The attribute a test finds the handle by, and its value. */
  readonly testAttribute: readonly [string, string]
  readonly onDrop: (drop: PlanDrop) => void
}): ReactElement {
  const theme = useChartTheme()
  const svg = useRef<SVGSVGElement | null>(null)
  const press = useRef<{ readonly x: number; readonly y: number } | null>(null)
  const [held, setHeld] = useState(false)
  const scale = Math.max(view?.scale ?? 0, LEAST_SCALE)
  const [attribute, value] = testAttribute

  useEffect(() => {
    if (!held) {
      return
    }
    // The pointer is followed on the window, so that it is let go wherever it has gone to.
    const release = (event: PointerEvent): void => {
      const start = press.current
      press.current = null
      setHeld(false)
      if (start === null || isClick(start, event.clientX, event.clientY)) {
        return
      }
      const point = inside(scene, venuePointOf(event.clientX, event.clientY, svg.current, scene, view))
      onDrop({ ...handle, position: [point[0], point[1], handle.height] })
    }
    window.addEventListener("pointerup", release)
    return () => window.removeEventListener("pointerup", release)
    // What a drag ends with is read when it ends: the handle it started as, and the plan as it is.
  }, [held])

  return (
    <circle
      ref={(element) => {
        svg.current = element?.ownerSVGElement ?? null
      }}
      {...{ [attribute]: value }}
      data-testid={`${attribute}-${value}`}
      role="button"
      tabIndex={disabled ? -1 : 0}
      aria-label={handleName(handle)}
      aria-disabled={disabled || undefined}
      cx={x}
      cy={y}
      r={radiusPx / scale}
      className="workbench-handle"
      fill={fill}
      fillOpacity={0.35}
      stroke={theme.primary}
      strokeWidth={held ? 2.5 : 1.5}
      vectorEffect="non-scaling-stroke"
      onPointerDown={(event: ReactPointerEvent<SVGCircleElement>) => {
        if (event.button !== 0 || disabled) {
          return
        }
        // The handle takes the pointer: the plan under it is not panned and picks nothing.
        event.stopPropagation()
        press.current = { x: event.clientX, y: event.clientY }
        setHeld(true)
        try {
          event.currentTarget.setPointerCapture(event.pointerId)
        } catch {
          // A pointer that cannot be held is followed while it stays over the window.
        }
      }}
    />
  )
}

/** The workbench's layer over the plan. */
export function WorkbenchOverlay({
  scene,
  view,
  draft,
  tool,
  disabled,
  selectedObstacleId,
  selectedRouteId,
  onGroundClick,
  onDrop,
}: WorkbenchOverlayProps): ReactElement {
  const theme = useChartTheme()
  const press = useRef<{ readonly x: number; readonly y: number } | null>(null)
  const scale = Math.max(view?.scale ?? 0, LEAST_SCALE)
  const { minX, maxX, minY, maxY } = scene.bounds
  const route = draft.venue.routes.find((item) => item.route_id === selectedRouteId) ?? null
  const obstacle = draft.venue.obstacles.find(
    (item) => item.obstacle_id === selectedObstacleId && obstacleIsEditable(draft, item.obstacle_id),
  )
  const common = { scene, view, disabled, onDrop } as const

  return (
    <g data-layer="workbench" className="workbench-layer">
      {route !== null && (
        <g data-route-edit={route.route_id}>
          <polyline
            aria-label={`路线 ${route.name === "" ? route.route_id : route.name}`}
            points={route.waypoints_m.map((corner) => `${corner[0]},${corner[1]}`).join(" ")}
            fill="none"
            stroke={theme.primary}
            strokeWidth={2 / scale}
            strokeLinejoin="round"
            strokeLinecap="round"
            strokeDasharray={route.closed_loop ? undefined : `${8 / scale} ${5 / scale}`}
          />
          {route.waypoints_m.map((corner, index) => (
            <Handle
              key={`${route.route_id}:${index}`}
              {...common}
              x={corner[0]}
              y={corner[1]}
              radiusPx={6}
              fill={theme.surface}
              handle={{ kind: "waypoint", routeId: route.route_id, index, height: corner[2] }}
              testAttribute={["data-waypoint", `${route.route_id}:${index}`]}
            />
          ))}
        </g>
      )}
      {obstacle !== undefined && (
        <Handle
          {...common}
          x={obstacle.position_m[0]}
          y={obstacle.position_m[1]}
          radiusPx={10}
          fill={theme.primary}
          handle={{ kind: "obstacle", obstacleId: obstacle.obstacle_id, height: obstacle.position_m[2] }}
          testAttribute={["data-drag-obstacle", obstacle.obstacle_id]}
        />
      )}
      {scene.nodes
        .filter((node) => node.kind === "terminal" && !isLockedNode(draft, node.id))
        .map((node) => (
          <Handle
            {...common}
            key={node.id}
            x={node.position[0]}
            y={node.position[1]}
            radiusPx={9}
            fill={theme.palette[1]}
            handle={{ kind: "node", nodeId: node.id, height: node.position[2] }}
            testAttribute={["data-drag-node", node.id]}
          />
        ))}
      {tool !== null && !disabled && (
        <rect
          className="workbench-catcher"
          data-tool={tool}
          aria-label={tool === "add-obstacle" ? "在平面上点击以放置遮挡物" : "在平面上点击以添加航点"}
          role="button"
          tabIndex={0}
          x={minX}
          y={minY}
          width={maxX - minX}
          height={maxY - minY}
          fill="transparent"
          onPointerDown={(event: ReactPointerEvent<SVGRectElement>) => {
            event.stopPropagation()
            press.current = { x: event.clientX, y: event.clientY }
          }}
          onPointerUp={(event: ReactPointerEvent<SVGRectElement>) => {
            event.stopPropagation()
            const start = press.current
            press.current = null
            if (start === null || !isClick(start, event.clientX, event.clientY)) {
              return
            }
            onGroundClick(inside(scene, venuePointOf(event.clientX, event.clientY, event.currentTarget.ownerSVGElement, scene, view)))
          }}
        />
      )}
    </g>
  )
}
