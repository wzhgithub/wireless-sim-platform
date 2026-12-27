/**
 * The plan of a place: the venue, its nodes and what is true of them in one window, drawn in two
 * dimensions (features 2, 7, 13–18 and 73). It is the floorplan a person reads an indoor layout
 * by, the view that stays fully workable where WebGL is not to be had, and the drawing a page
 * puts its own layers over.
 *
 * The plan is panned by dragging and zoomed by the wheel, about the point under the pointer; a
 * click picks the node nearest to it. The pointer's place in the venue is read out in metres,
 * with what stands there. What is drawn says what it is by its shape and line as well as its
 * colour, as `./shapes.tsx` describes.
 *
 * Layers are groups named by `data-layer`, all drawn inside the one group that carries the view
 * of the place, in the venue's own metres. A page adds a layer of its own as children (a coverage
 * field's colours, the drag handles of an editor) and is told where the pointer is on the
 * ground, without anything here needing to change for it.
 */

import { useEffect, useRef, useState } from "react"
import type { ReactElement, ReactNode } from "react"
import { useChartTheme } from "../../ui/chartTheme"
import { cn } from "../../lib/utils"
import type { CameraRequest } from "../shared/cameraPresets"
import { stationOrderOf } from "../shared/nodeGlyphs"
import { readoutText } from "../shared/sceneReadout"
import type { HoverReadout } from "../shared/sceneReadout"
import type { TwinScene } from "../shared/twinScene"
import { pickNodeAt, pickObstacleAt } from "./hitTest"
import { centredOn, fitView, panBy, screenToVenue, venueToScreen, zoomAt } from "./projection"
import type { PlanView } from "./projection"
import { AccessLineMark, HandoverRing, NodeGlyph, ObstacleShape, PropagationRayMark, SceneryShape } from "./shapes"
import { useElementSize } from "./useElementSize"

/** Where the pointer is on the ground, as a page that adds its own handles needs to know. */
export interface GroundPointer {
  readonly x: number
  readonly y: number
  readonly nodeId: string | null
  readonly obstacleId: string | null
}

export type { HoverReadout }

export interface Viewport2DProps {
  readonly scene: TwinScene
  readonly selectedNodeId: string | null
  /** A click on a node, or on the ground with none near it (which clears the choice). */
  readonly onSelect: (nodeId: string | null) => void
  /** The view of the place. A page that gives `view` keeps it itself and is told of each change. */
  readonly view?: PlanView
  readonly onViewChange?: (view: PlanView) => void
  /** A view to take — one of the named views, or a close view of one node; raise `serial` to ask again. */
  readonly cameraRequest?: CameraRequest
  /** The node the view keeps at its centre as it moves. */
  readonly followedNodeId?: string | null
  /** A picture drawn under the place, from the console's own origin; one from another site is not drawn. */
  readonly basemapUri?: string | null
  /** Whether the dots of traffic run along the access lines; they do unless a page stills them, as while a playback is paused. */
  readonly trafficFlowing?: boolean
  /** A page's own layer, drawn over the place in the venue's metres. */
  readonly children?: ReactNode
  /** Tells the page where the pointer is on the ground. */
  readonly onGroundPointer?: (pointer: GroundPointer) => void
  /** Tells the page what is under the pointer, for a readout of its own. */
  readonly onHover?: (readout: HoverReadout) => void
  readonly className?: string
}

/** The zoom brought by one notch of the wheel, 100 pixels of it. */
const ZOOM_PER_WHEEL_PIXEL = Math.log(1.25) / 100

/** How far the pointer must move before a press is a drag and not a click. */
const DRAG_THRESHOLD_PX = 3

/** How much closer than the whole place the follow view and the corner view look. */
const FOLLOW_ZOOM = 4
const CORNER_ZOOM = 2

/** A node is picked within this many pixels, or this many metres where the place is small. */
const PICK_PX = 10
const PICK_M = 0.6

/** The steps a grid may be drawn at, in metres. */
const GRID_STEPS: readonly number[] = [0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000]

/** The step that puts between four and nine grid lines across the shorter side of a place. */
export function gridStepMetres(bounds: TwinScene["bounds"]): number {
  const shorter = Math.min(bounds.maxX - bounds.minX, bounds.maxY - bounds.minY)
  return GRID_STEPS.find((step) => shorter / step <= 9) ?? GRID_STEPS[GRID_STEPS.length - 1] ?? 1000
}

/** Whether a picture's address is the console's own: a path on this origin, and never another site. */
export function isOwnOriginPath(uri: string): boolean {
  return uri.startsWith("/") && !uri.startsWith("//") && !uri.includes(":")
}

/** The plan of a place. */
export function Viewport2D({
  scene,
  selectedNodeId,
  onSelect,
  view: givenView,
  onViewChange,
  cameraRequest,
  followedNodeId = null,
  basemapUri = null,
  trafficFlowing = true,
  children,
  onGroundPointer,
  onHover,
  className,
}: Viewport2DProps): ReactElement {
  const theme = useChartTheme()
  // A station's colour is its place among the stations; every shape that draws by it is told them.
  const stationOrder = stationOrderOf(scene)
  const host = useRef<HTMLDivElement | null>(null)
  const svg = useRef<SVGSVGElement | null>(null)
  const size = useElementSize(host)
  const [ownView, setOwnView] = useState<PlanView | null>(null)
  const [hover, setHover] = useState<HoverReadout | null>(null)

  // Until the person moves the view it shows the whole place, and keeps doing so as the place changes.
  const view = givenView ?? ownView ?? fitView(scene.bounds, size.width, size.height)
  const setView = (next: PlanView): void => {
    // A page that keeps the view is only told; otherwise the viewport keeps it, and a page may still watch.
    if (givenView === undefined) {
      setOwnView(next)
    }
    onViewChange?.(next)
  }
  const latestView = useRef(view)
  latestView.current = view

  const nodeOf = (id: string | null): (typeof scene.nodes)[number] | undefined =>
    id === null ? undefined : scene.nodes.find((node) => node.id === id)
  const pickTolerance = Math.max(PICK_M, PICK_PX / view.scale)

  // A node being followed stays at the centre of the view as it moves.
  const followed = nodeOf(followedNodeId)
  const followedX = followed?.position[0]
  const followedY = followed?.position[1]
  useEffect(() => {
    if (followedX !== undefined && followedY !== undefined) {
      setView(centredOn(latestView.current, followedX, followedY))
    }
    // Only the followed node's place brings this about: the view's own changes must not.
  }, [followedX, followedY, followedNodeId])

  // A view asked for by the page is taken for each time it is asked, again once the page has said
  // how much room the viewport has, and again when the place it shows changes — so that the
  // whole place stays the whole place when the venue of a run is read after its nodes were.
  const requestedSerial = cameraRequest?.serial
  const { minX, maxX, minY, maxY } = scene.bounds
  const place = `${minX} ${maxX} ${minY} ${maxY}`
  const answered = useRef<{ readonly serial: number; readonly room: boolean; readonly place: string } | null>(null)
  useEffect(() => {
    const already = answered.current
    if (cameraRequest === undefined || (already?.serial === cameraRequest.serial && already.room && already.place === place)) {
      return
    }
    answered.current = { serial: cameraRequest.serial, room: size.measured, place }
    const whole = fitView(scene.bounds, size.width, size.height)
    if (cameraRequest.preset === "follow" || cameraRequest.preset === "focus") {
      const target = nodeOf(cameraRequest.nodeId ?? null) ?? nodeOf(followedNodeId) ?? nodeOf(selectedNodeId)
      if (target !== undefined) {
        setView(centredOn(whole, target.position[0], target.position[1], whole.scale * FOLLOW_ZOOM))
      }
      return
    }
    // A plan is already looked straight down on, so the overview and the top-down view are the
    // whole place; the corner view looks at the place's origin from twice as near.
    if (cameraRequest.preset === "corner") {
      setView(centredOn(whole, scene.bounds.minX, scene.bounds.minY, whole.scale * CORNER_ZOOM))
      return
    }
    setView(whole)
    // What the view is after the request is answered is no concern of this effect.
  }, [requestedSerial, size.measured, place])

  // The wheel zooms the plan and must not scroll the page under it.
  useEffect(() => {
    const element = svg.current
    if (element === null) {
      return
    }
    const onWheel = (event: WheelEvent): void => {
      event.preventDefault()
      const rect = element.getBoundingClientRect()
      const factor = Math.exp(-event.deltaY * ZOOM_PER_WHEEL_PIXEL)
      setView(zoomAt(latestView.current, factor, event.clientX - rect.left, event.clientY - rect.top, rect.width, rect.height))
    }
    element.addEventListener("wheel", onWheel, { passive: false })
    return () => element.removeEventListener("wheel", onWheel)
  }, [])

  /** The place, in metres, that a pointer event is over. */
  const venuePointAt = (event: { readonly clientX: number; readonly clientY: number; readonly currentTarget: SVGSVGElement }): readonly [number, number] => {
    const rect = event.currentTarget.getBoundingClientRect()
    return screenToVenue(latestView.current, event.clientX - rect.left, event.clientY - rect.top, rect.width, rect.height)
  }

  const press = useRef<{ readonly startX: number; readonly startY: number; readonly origin: PlanView; moved: boolean } | null>(null)

  const readOut = (event: Parameters<typeof venuePointAt>[0]): void => {
    const [x, y] = venuePointAt(event)
    const tolerance = Math.max(PICK_M, PICK_PX / latestView.current.scale)
    const readout: HoverReadout = {
      x,
      y,
      nodeId: pickNodeAt(scene, [x, y], tolerance),
      obstacleId: pickObstacleAt(scene, [x, y]),
    }
    setHover(readout)
    onHover?.(readout)
    onGroundPointer?.({ x, y, nodeId: readout.nodeId, obstacleId: readout.obstacleId })
  }

  const transform = `translate(${size.width / 2} ${size.height / 2}) scale(${view.scale} ${-view.scale}) translate(${-view.centerX} ${-view.centerY})`
  const step = gridStepMetres(scene.bounds)
  const gridLines: ReactElement[] = []
  for (let x = Math.ceil(minX / step) * step; x <= maxX; x += step) {
    gridLines.push(<line key={`x${x}`} x1={x} y1={minY} x2={x} y2={maxY} />)
  }
  for (let y = Math.ceil(minY / step) * step; y <= maxY; y += step) {
    gridLines.push(<line key={`y${y}`} x1={minX} y1={y} x2={maxX} y2={y} />)
  }
  const highlighted = new Set(scene.highlightedObstacleIds)

  return (
    <div
      ref={host}
      className={cn("relative min-h-64 min-w-0 overflow-hidden rounded-xl border border-border bg-card", className)}
    >
      <svg
        ref={svg}
        role="application"
        aria-label="场所平面图"
        className="block h-full max-h-full w-full cursor-crosshair touch-none select-none"
        onPointerDown={(event) => {
          if (event.button !== 0) {
            return
          }
          press.current = { startX: event.clientX, startY: event.clientY, origin: latestView.current, moved: false }
          try {
            event.currentTarget.setPointerCapture(event.pointerId)
          } catch {
            // A pointer that cannot be held is followed while it stays over the plan.
          }
        }}
        onPointerMove={(event) => {
          const held = press.current
          if (held !== null) {
            const dx = event.clientX - held.startX
            const dy = event.clientY - held.startY
            if (held.moved || Math.hypot(dx, dy) > DRAG_THRESHOLD_PX) {
              held.moved = true
              setView(panBy(held.origin, dx, dy))
            }
            return
          }
          readOut(event)
        }}
        onPointerUp={(event) => {
          const held = press.current
          press.current = null
          if (held === null || held.moved) {
            return
          }
          onSelect(pickNodeAt(scene, venuePointAt(event), pickTolerance))
        }}
        onPointerLeave={() => setHover(null)}
      >
        <g data-layer="viewport" transform={transform}>
          {basemapUri !== null && isOwnOriginPath(basemapUri) && (
            <g data-layer="basemap">
              <image href={basemapUri} x={minX} y={minY} width={maxX - minX} height={maxY - minY} preserveAspectRatio="none" opacity={0.7} />
            </g>
          )}
          <g data-layer="grid" stroke={theme.grid} strokeWidth={1} vectorEffect="non-scaling-stroke">
            {gridLines}
          </g>
          <g data-layer="scenery">{scene.scenery.map((item) => <SceneryShape key={item.id} item={item} />)}</g>
          <g data-layer="obstacles">{scene.obstacles.map((obstacle) => <ObstacleShape key={obstacle.id} obstacle={obstacle} highlighted={highlighted.has(obstacle.id)} />)}</g>
          <g data-layer="rays">
            {scene.propagationRays.map((ray) => {
              const from = nodeOf(ray.fromId)
              const to = nodeOf(ray.toId)
              return from !== undefined && to !== undefined ? <PropagationRayMark key={`${ray.fromId}>${ray.toId}`} ray={ray} from={from} to={to} /> : null
            })}
          </g>
          <g data-layer="access-lines">
            {scene.accessLines.map((line) => {
              const from = nodeOf(line.terminalId)
              const to = nodeOf(line.stationId)
              return from !== undefined && to !== undefined ? (
                <AccessLineMark key={`${line.terminalId}>${line.stationId}`} line={line} from={from} to={to} stationOrder={stationOrder} trafficFlowing={trafficFlowing} />
              ) : null
            })}
          </g>
          <g data-layer="handover-pulses">
            {scene.handoverPulses.map((pulse) => {
              const at = nodeOf(pulse.nodeId)
              return at !== undefined ? <HandoverRing key={pulse.nodeId} pulse={pulse} at={at} scale={view.scale} stationOrder={stationOrder} /> : null
            })}
          </g>
          <g data-layer="nodes">
            {scene.nodes.map((node) => (
              <NodeGlyph key={node.id} node={node} selected={node.id === selectedNodeId} scale={view.scale} stationOrder={stationOrder} />
            ))}
          </g>
          <g data-layer="overlay">{children}</g>
        </g>
        {/* Text is written where the page writes it, in pixels, so that it is never turned upside down. */}
        <g data-layer="labels" fill={theme.mutedText} fontSize={11} fontFamily="var(--font-sans)" style={{ pointerEvents: "none" }}>
          {scene.nodes.filter((node) => node.kind === "station" || node.kind === "core").map((node) => {
            const [px, py] = venueToScreen(view, node.position[0], node.position[1], size.width, size.height)
            return (
              <text key={node.id} x={px} y={py - 12} textAnchor="middle" data-node-label={node.id}>
                {/* A core gateway is named as what it is; a station by its own name. */}
                {node.kind === "core" ? "核心网关" : node.id}
              </text>
            )
          })}
          {scene.scenery.filter((item) => item.kind === "label" && item.name !== "").map((item) => {
            const [px, py] = venueToScreen(view, item.position[0], item.position[1], size.width, size.height)
            return (
              <text key={item.id} x={px + 6} y={py + 4}>
                {item.name}
              </text>
            )
          })}
        </g>
      </svg>

      <span aria-hidden="true" className="pointer-events-none absolute top-2 right-3 rounded-md bg-card/85 px-1.5 py-0.5 text-xs leading-5 text-muted-foreground">
        北 ↑
      </span>
      <span aria-hidden="true" className="pointer-events-none absolute bottom-2 left-3 flex flex-col gap-0.5 text-xs leading-4 text-muted-foreground">
        <span className="block h-1 w-16 border-x border-b border-muted-foreground" />
        {step} m
      </span>
      <p
        role="status"
        aria-label="悬停读数"
        className="pointer-events-none absolute top-2 left-3 max-w-[70%] rounded-md bg-card/85 px-2 py-1 text-xs leading-5 text-foreground"
      >
        {readoutText(hover, scene)}
      </p>
    </div>
  )
}
