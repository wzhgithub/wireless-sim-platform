/**
 * The viewport a twin page shows a place in (features 2 and 7–18): the 3D scene where the browser
 * can draw it, and the plan where it cannot — or where a person chooses the plan. Both are drawn
 * from the same scene, pick the same nodes and answer the same views, so that nothing a page does
 * depends on which of the two is on screen.
 *
 * Over the view sit its controls ({@link ViewportHUD}): the named views, the compass, zoom,
 * reset, full screen, a second small view and the way to swap it with the main one. The camera is
 * the page's ({@link CameraControls}): the page's keys and the controls on the viewport ask the
 * same thing of it. A page may lay a coverage field over the ground ({@link Viewport3DProps.coverage}),
 * which is drawn with its legend over the scene, or over the plan in the same colours when the
 * plan stands in for the scene. Where lines carry traffic, a word under the scene says that the
 * dots on them are an illustration.
 *
 * Three.js is the console's own build of it. Nothing here is loaded from another site.
 */

import { useEffect, useMemo, useRef, useState } from "react"
import type { ReactElement } from "react"
import { useChartTheme } from "../../ui/chartTheme"
import { cn } from "../../lib/utils"
import type { CameraRequest } from "../shared/cameraPresets"
import { readoutText } from "../shared/sceneReadout"
import type { HoverReadout } from "../shared/sceneReadout"
import { COVERAGE_SOURCE_WORD } from "../shared/coverageSource"
import { LegendColorbar } from "../shared/LegendColorbar"
import type { LegendScale } from "../shared/LegendColorbar"
import type { TwinScene } from "../shared/twinScene"
import { Viewport2D } from "../viewport2d/Viewport2D"
import { fitView, zoomAt } from "../viewport2d/projection"
import type { PlanView } from "../viewport2d/projection"
import { useElementSize } from "../viewport2d/useElementSize"
import type { CameraControls } from "./cameraControls"
import { coverageCellsOf, coverageColourOf } from "./coverageOverlay"
import type { CoverageOverlaySpec } from "./coverageOverlay"
import { SceneCanvas } from "./SceneCanvas"
import type { TwinScene3D } from "./TwinScene3D"
import type { SceneCanvasHandle } from "./SceneCanvas"
import { sceneColoursOf } from "./TwinScene3D"
import { WHOLE_ROOM } from "./TwinScene3D"
import type { RoomInsets } from "./TwinScene3D"
import { ViewportHUD } from "./ViewportHUD"
import { knowsWebGL } from "./webgl"

export interface Viewport3DProps {
  readonly scene: TwinScene
  readonly selectedNodeId: string | null
  /** A click on a node, or on the ground with none near it (which clears the choice). */
  readonly onSelect: (nodeId: string | null) => void
  /** The page's camera: which view was last asked for, and which node is followed. */
  readonly camera: CameraControls
  /** A picture drawn under the place in the plan, from the console's own origin. */
  readonly basemapUri?: string | null
  /**
   * A coverage field laid over the ground — the power a terminal would receive, the throughput
   * it would be given, or the difference against a baseline — with its legend. A page passes one
   * of the gateway's fields as {@link coverageOfField} or {@link coverageOfDelta} makes it.
   */
  readonly coverage?: CoverageOverlaySpec | null
  /** Whether the dots of traffic run along the access lines; they do unless a page stills them, as when its playback is paused. */
  readonly trafficFlowing?: boolean
  /** Told the three-dimensional scene each time one is made for the viewport, for a page that wants to ask it things while it is drawn. */
  readonly onScene?: (scene: TwinScene3D) => void
  /**
   * What the page's own controls cover of the viewport's room, in pixels from each of its edges —
   * a playback bar over its foot, a column of controls over its right. The scene keeps the point
   * it looks at inside the room that is left, and the legend and the notes the viewport lays at
   * the foot stand above what covers it.
   */
  readonly insets?: RoomInsets
  /**
   * Whether the legend of the coverage field is drawn over the scene; a page that shows the legend
   * elsewhere on its screen — the workbench's dock, say — says so here. The legend is then the
   * page's to draw, from the same field.
   */
  readonly coverageLegend?: boolean
  readonly className?: string
}

/** The scale of the legend a coverage field is drawn with, as the console's legends name them. */
const LEGEND_OF: Readonly<Record<CoverageOverlaySpec["scale"], LegendScale>> = { rsrp: "rsrp", throughput: "throughput", delta: "delta" }

/** The legend of the coverage field laid over the ground: its scale, and who computed it where the page said. */
function CoverageLegend({ coverage, bottomPx }: { readonly coverage: CoverageOverlaySpec; readonly bottomPx: number }): ReactElement {
  return (
    <div aria-label="覆盖场图例" style={{ bottom: bottomPx }} className="pointer-events-none absolute left-3 w-60 rounded-lg border border-border bg-card/90 p-2 shadow-card">
      <LegendColorbar scale={LEGEND_OF[coverage.scale]} maxMbps={coverage.mostMbps} />
      {coverage.source !== undefined && coverage.source !== "" && <p className="mt-1 text-xs leading-5 text-muted-foreground">来源：{COVERAGE_SOURCE_WORD[coverage.source] ?? coverage.source}</p>}
    </div>
  )
}

/** The coverage field as the plan lays it over the place: one cell for every point of its grid, in the colour the scene gives the same point. */
function CoverageOverPlan({ coverage }: { readonly coverage: CoverageOverlaySpec }): ReactElement {
  const theme = useChartTheme()
  return (
    <g data-layer="coverage" aria-label="覆盖场图层">
      {coverageCellsOf(coverage).map((cell) => (
        <rect
          key={`${cell.x}:${cell.y}`}
          data-coverage-cell={`${cell.x}:${cell.y}`}
          x={cell.x}
          y={cell.y}
          width={coverage.stepM}
          height={coverage.stepM}
          fill={coverageColourOf(coverage.scale, cell.value, theme, coverage.mostMbps) ?? undefined}
          fillOpacity={0.5}
        />
      ))}
    </g>
  )
}

/**
 * What the viewport's own controls cover of its room: the compass and the readout over its top
 * left, and the column of named views, zoom and views-in-views over its top right. The scene keeps
 * the point it looks at clear of these as of what a page's own controls cover.
 */
const OWN_INSETS: RoomInsets = { top: 72, right: 104, bottom: 0, left: 0 }

/** The room the scene has, from what the page says its controls cover and what the viewport's own do. */
function roomOf(page: RoomInsets): RoomInsets {
  return {
    top: Math.max(page.top, OWN_INSETS.top),
    right: Math.max(page.right, OWN_INSETS.right),
    bottom: Math.max(page.bottom, OWN_INSETS.bottom),
    left: Math.max(page.left, OWN_INSETS.left),
  }
}

/** The second view, when one is shown, always looks at the whole place until it is swapped with the main one. */
const SECONDARY_ORDER: CameraRequest = { preset: "overview", serial: 0 }

type ViewportSlot = "main" | "inset"

/** The place in three dimensions, or as a plan; with the controls that work it. */
export function Viewport3D({ scene, selectedNodeId, onSelect, camera, basemapUri = null, coverage = null, trafficFlowing = true, onScene, insets = WHOLE_ROOM, coverageLegend = true, className }: Viewport3DProps): ReactElement {
  const theme = useChartTheme()
  const colours = useMemo(() => sceneColoursOf(theme), [theme])
  // The scene is drawn in three dimensions wherever the browser knows WebGL, and the plan is
  // drawn instead where it does not, where it will not give a context, or where a person asks
  // for the plan. No graphics context is opened here: each canvas drawn on opens its own.
  const [webgl, setWebgl] = useState(knowsWebGL)
  const [pipShown, setPipShown] = useState(false)
  const [swapped, setSwapped] = useState(false)
  const [viewOf, setViewOf] = useState<Record<ViewportSlot, PlanView | null>>({ main: null, inset: null })
  const [hover, setHover] = useState<HoverReadout | null>(null)
  const [fullscreen, setFullscreen] = useState(false)
  // Where the camera is looking; a plan keeps the place's north up, so it reads nothing until the scene is drawn.
  const [azimuthDeg, setAzimuthDeg] = useState(0)
  const host = useRef<HTMLDivElement | null>(null)
  const room = useElementSize(host)
  const canvasOf = useRef<Record<ViewportSlot, SceneCanvasHandle | null>>({ main: null, inset: null })

  // Which view each slot shows: the one the page asked for, and the whole place.
  const mainOrder = swapped ? SECONDARY_ORDER : camera.order
  const insetOrder = swapped ? camera.order : SECONDARY_ORDER
  const followed = camera.followedNodeId
  const mainFollowed = swapped ? null : followed
  const insetFollowed = swapped ? followed : null
  const active: ViewportSlot = swapped ? "inset" : "main"
  // Where lines carry traffic, a word under the scene says what the dots on them are.
  const dotsFlow = trafficFlowing && scene.accessLines.some((line) => line.active)

  useEffect(() => {
    const onFullscreenChange = (): void => setFullscreen(document.fullscreenElement !== null)
    document.addEventListener("fullscreenchange", onFullscreenChange)
    return () => document.removeEventListener("fullscreenchange", onFullscreenChange)
  }, [])

  // What the viewport lays at the foot of the scene stands above whatever the page floats there.
  const foot = Math.max(8, insets.bottom + 8)
  // The scene is drawn for the room that is left; the same room again draws nothing new.
  const top = insets.top
  const right = insets.right
  const bottom = insets.bottom
  const left = insets.left
  const freeRoom = useMemo(() => roomOf({ top, right, bottom, left }), [top, right, bottom, left])
  const legendFoot = Math.max(foot, insets.bottom > 0 ? insets.bottom + 8 : 48)
  const whole = fitView(scene.bounds, room.width, room.height)
  const zoom = (factor: number): void => {
    if (webgl) {
      canvasOf.current[active]?.zoomBy(factor)
      return
    }
    // The buttons zoom the view about its middle: there is no pointer to zoom about.
    const current = viewOf[active] ?? whole
    const zoomed = zoomAt(current, factor, room.width / 2, room.height / 2, room.width, room.height)
    setViewOf((views) => ({ ...views, [active]: zoomed }))
  }

  const toggleFullscreen = (): void => {
    const element = host.current
    if (element === null) {
      return
    }
    if (document.fullscreenElement === undefined) {
      return
    }
    if (document.fullscreenElement === null) {
      void element.requestFullscreen?.().catch(() => setFullscreen(false))
    } else {
      void document.exitFullscreen().catch(() => setFullscreen(true))
    }
  }

  const drawWebgl = (slot: ViewportSlot, order: CameraRequest, followedNodeId: string | null): ReactElement => (
    <SceneCanvas
      ref={(handle) => {
        canvasOf.current[slot] = handle
      }}
      scene={scene}
      selectedNodeId={selectedNodeId}
      order={order}
      followedNodeId={followedNodeId}
      colours={colours}
      onSelect={onSelect}
      onHover={setHover}
      onUnavailable={() => setWebgl(false)}
      onAzimuth={setAzimuthDeg}
      trafficFlowing={trafficFlowing}
      coverage={coverage}
      onScene={onScene}
      insets={freeRoom}
    />
  )

  const drawPlan = (slot: ViewportSlot, order: CameraRequest, followedNodeId: string | null): ReactElement => (
    <Viewport2D
      scene={scene}
      selectedNodeId={selectedNodeId}
      onSelect={onSelect}
      view={viewOf[slot] ?? undefined}
      onViewChange={(view) => setViewOf((views) => ({ ...views, [slot]: view }))}
      cameraRequest={order}
      followedNodeId={followedNodeId}
      basemapUri={basemapUri}
      trafficFlowing={trafficFlowing}
      onHover={setHover}
      className="h-full w-full border-0"
    >
      {coverage !== null && <CoverageOverPlan coverage={coverage} />}
    </Viewport2D>
  )

  const slotContent = (role: ViewportSlot): ReactElement =>
    role === "main"
      ? webgl
        ? drawWebgl("main", mainOrder, mainFollowed)
        : drawPlan("main", mainOrder, mainFollowed)
      : webgl
        ? drawWebgl("inset", insetOrder, insetFollowed)
        : drawPlan("inset", insetOrder, insetFollowed)

  return (
    <section
      ref={host}
      aria-label="三维场景视图"
      data-mode={webgl ? "webgl" : "compat"}
      className={cn("relative min-h-96 min-w-0 overflow-hidden", fullscreen && "h-screen", className)}
    >
      <div data-viewport-role="main" className="absolute inset-0">
        {slotContent("main")}
      </div>
      {pipShown && (
        <div
          data-viewport-role="inset"
          className="absolute right-3 bottom-12 z-10 h-40 w-60 overflow-hidden rounded-lg border border-border bg-card shadow-card"
        >
          {slotContent("inset")}
        </div>
      )}
      <ViewportHUD
        azimuthDeg={azimuthDeg}
        compat={!webgl}
        pipShown={pipShown}
        onPreset={camera.takePreset}
        onZoom={zoom}
        onReset={camera.reset}
        onTogglePip={() => setPipShown((shown) => !shown)}
        onSwapPip={() => setSwapped((isSwapped) => !isSwapped)}
        onToggleCompat={(compat) => setWebgl(!compat)}
        fullscreen={fullscreen}
        onToggleFullscreen={toggleFullscreen}
      />
      <p
        role="status"
        aria-label="视图状态"
        style={{ bottom: foot }}
        className="pointer-events-none absolute left-3 max-w-[60%] rounded-md bg-card/85 px-2 py-1 text-xs leading-5 text-muted-foreground"
      >
        {webgl ? "拖动旋转视角，右键拖动平移，滚轮缩放；点击节点查看详情。" : "此环境没有 WebGL，已切换到二维兼容视图：拖动平移，滚轮缩放，点击节点查看详情。"}
      </p>
      {coverage !== null && coverageLegend && <CoverageLegend coverage={coverage} bottomPx={legendFoot} />}
      {webgl && dotsFlow && (
        <p
          role="status"
          aria-label="连线说明"
          style={{ bottom: foot }}
          className="pointer-events-none absolute right-3 max-w-[46%] rounded-md bg-card/85 px-2 py-1 text-xs leading-5 text-muted-foreground"
        >
          连线上的光点为业务示意：方向随上行或下行，数量随速率变化。
        </p>
      )}
      {webgl && (
        <p
          role="status"
          aria-label="悬停读数"
          className="pointer-events-none absolute top-2 left-3 mt-7 max-w-[50%] rounded-md bg-card/85 px-2 py-1 text-xs leading-5 text-foreground"
        >
          {readoutText(hover, scene)}
        </p>
      )}
    </section>
  )
}

