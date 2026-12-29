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
 * The small view stands in the top right corner, as the reference page's own does, with a caption
 * over it that says what it shows: the terminal it follows, or the whole place. It follows the
 * terminal the person chose, then the one the page named ({@link Viewport3DProps.followNodeId}),
 * then the scene's own — its first pedestrian, or the first other terminal that moves. It is open
 * from the start where the scene is drawn in three dimensions and has such a terminal, and not on
 * the plan, unless the page says otherwise ({@link Viewport3DProps.pipDefaultOpen}). A press on
 * it swaps it with the main view, as on the reference page; the caption is the keyboard's way to
 * press it. The compass reads the main view alone.
 *
 * Three.js is the console's own build of it. Nothing here is loaded from another site.
 */

import { useEffect, useMemo, useRef, useState } from "react"
import type { ReactElement } from "react"
import { ArrowLeftRight } from "lucide-react"
import { useChartTheme } from "../../ui/chartTheme"
import { cn } from "../../lib/utils"
import { cameraPresetLabel } from "../shared/cameraPresets"
import type { CameraRequest } from "../shared/cameraPresets"
import { readoutText } from "../shared/sceneReadout"
import type { HoverReadout } from "../shared/sceneReadout"
import { coverageOriginWords } from "../shared/coverageSource"
import { pickDefaultFollowNodeId } from "../shared/scriptPreviewMotion"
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
  /**
   * Told the three-dimensional scene each time one is made for the view that fills the viewport —
   * and not the small one's — for a page that wants to ask it things while it is drawn.
   */
  readonly onScene?: (scene: TwinScene3D) => void
  /**
   * Whether the legend of the coverage field is drawn over the scene; a page that shows the legend
   * elsewhere on its screen — the workbench's dock, say — says so here. The legend is then the
   * page's to draw, from the same field.
   */
  readonly coverageLegend?: boolean
  /**
   * Whether the small view is shown before a person chooses. Where a page says nothing, it is
   * shown from the start where the scene is drawn in three dimensions and has a terminal that
   * moves — a pedestrian, a car, a drone — and not otherwise: not on the plan, where a second
   * plan would only repeat the first. A page's word is taken again each time it changes, over an
   * earlier choice.
   */
  readonly pipDefaultOpen?: boolean
  /**
   * The terminal the small view follows. Where it is not given — or names no terminal of the
   * scene — the small view follows the scene's own: its first pedestrian, or the first other
   * terminal that moves. A terminal the person chose in the view is followed before either.
   */
  readonly followNodeId?: string | null
  readonly className?: string
}

/** The scale of the legend a coverage field is drawn with, as the console's legends name them. */
const LEGEND_OF: Readonly<Record<CoverageOverlaySpec["scale"], LegendScale>> = { rsrp: "rsrp", throughput: "throughput", delta: "delta" }

/** The legend of the coverage field laid over the ground: its scale, and who computed it where the page said. */
function CoverageLegend({ coverage }: { readonly coverage: CoverageOverlaySpec }): ReactElement {
  return (
    <div aria-label="覆盖场图例" className="pointer-events-none absolute bottom-12 left-3 w-60 rounded-lg border border-border bg-card/90 p-2 shadow-card">
      <LegendColorbar scale={LEGEND_OF[coverage.scale]} maxMbps={coverage.mostMbps} />
      {coverage.source !== undefined && coverage.source !== "" && (
        <p className="mt-1 text-xs leading-5 text-muted-foreground">
          来源：{coverageOriginWords(coverage.source, coverage.method ?? coverage.source).computedBy}
        </p>
      )}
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

/** The second view, when it shows the whole place, always looks at the whole place until it is swapped with the main one. */
const SECONDARY_ORDER: CameraRequest = { preset: "overview", serial: 0 }

/** How far a press on the small view must move before it is a drag of the view, and not the press that swaps it. */
const PIP_PRESS_TOLERANCE_PX = 4

type ViewportSlot = "main" | "inset"

const SLOTS: readonly ViewportSlot[] = ["main", "inset"]

/** What one view was last asked to show, and by which number the viewport asked it. */
interface Handing {
  /** The preset, the node and the number of the request as it came to the viewport, which is all that tells one ask from another. */
  readonly asked: string
  /** The number the view was given the request by: its own count, which rises by one with each new ask. */
  readonly number: number
}

type Handings = Readonly<Record<ViewportSlot, Handing>>

const NOTHING_YET: Handing = { asked: "", number: 0 }

/** What a request asks for, as far as the viewport can tell one ask from another. */
const askOf = (request: CameraRequest): string => `${request.preset}:${request.nodeId ?? ""}:${request.serial}`

/**
 * The requests the two views are given this time, each numbered by its view's own count.
 *
 * A view answers a request once by its number. The plan ignores a number it has already answered,
 * and a canvas goes to a view only when what it is asked for changes. So the page's own number
 * cannot simply be passed on: the page's first request and the small view's first one are both
 * numbered one, and each time the two views change hands a view is given a request it may have
 * answered before. Each view is therefore asked by its own count instead, which rises by one each
 * time what the view is asked to show changes and at no other time, so that the same view asked
 * for again — as the page asks with a new number of its own — is a new ask too.
 *
 * Nothing is kept outside the result: the handings are kept as the viewport's state.
 */
function hand(previous: Handings, wanted: Readonly<Record<ViewportSlot, CameraRequest>>): { readonly handings: Handings; readonly handed: Readonly<Record<ViewportSlot, CameraRequest>> } {
  const handings = { ...previous }
  const handed = { main: wanted.main, inset: wanted.inset }
  for (const slot of SLOTS) {
    const request = wanted[slot]
    const asked = askOf(request)
    const last = previous[slot]
    if (last.asked === asked) {
      handed[slot] = { ...request, serial: last.number }
      continue
    }
    const number = last.number + 1
    handings[slot] = { asked, number }
    handed[slot] = { ...request, serial: number }
  }
  return { handings, handed }
}

/** What the caption over the small view calls what it shows: the terminal it follows, or the view it was swapped into it. */
function insetCaptionOf(order: CameraRequest, followedNodeId: string | null): string {
  if (order.preset === "follow" && followedNodeId !== null) {
    return `${followedNodeId} · 跟随`
  }
  if (order.preset === "focus") {
    return `定位 ${order.nodeId ?? ""}`
  }
  return cameraPresetLabel(order.preset)
}

/** The place in three dimensions, or as a plan; with the controls that work it. */
export function Viewport3D({
  scene,
  selectedNodeId,
  onSelect,
  camera,
  basemapUri = null,
  coverage = null,
  trafficFlowing = true,
  onScene,
  coverageLegend = true,
  pipDefaultOpen,
  followNodeId = null,
  className,
}: Viewport3DProps): ReactElement {
  const theme = useChartTheme()
  const colours = useMemo(() => sceneColoursOf(theme), [theme])
  // The scene is drawn in three dimensions wherever the browser knows WebGL, and the plan is
  // drawn instead where it does not, where it will not give a context, or where a person asks
  // for the plan. No graphics context is opened here: each canvas drawn on opens its own.
  const [webgl, setWebgl] = useState(knowsWebGL)
  const [swapped, setSwapped] = useState(false)
  // Whether the person has asked for the small view or put it away: null until they do, and then
  // the page's word decides — or, where the page says nothing, whether the scene is drawn in
  // three dimensions and has a terminal that moves.
  const [pipChoice, setPipChoice] = useState<boolean | null>(null)
  // The page's word is taken each time it changes, and a choice made before is not kept over it.
  const [pipWord, setPipWord] = useState(pipDefaultOpen)
  if (pipDefaultOpen !== pipWord) {
    setPipWord(pipDefaultOpen)
    setPipChoice(null)
  }
  const [viewOf, setViewOf] = useState<Record<ViewportSlot, PlanView | null>>({ main: null, inset: null })
  const [hover, setHover] = useState<HoverReadout | null>(null)
  const [fullscreen, setFullscreen] = useState(false)
  // Where the camera is looking; a plan keeps the place's north up, so it reads nothing until the scene is drawn.
  const [azimuthDeg, setAzimuthDeg] = useState(0)
  const host = useRef<HTMLDivElement | null>(null)
  const room = useElementSize(host)
  const canvasOf = useRef<Record<ViewportSlot, SceneCanvasHandle | null>>({ main: null, inset: null })
  // What each view was last asked to show, and by which number: the next ask of that view is numbered after it.
  const [handings, setHandings] = useState<Handings>({ main: NOTHING_YET, inset: NOTHING_YET })
  // Where a press on the small view began, to tell a press on it from a drag of it.
  const pressOnPip = useRef<{ readonly x: number; readonly y: number } | null>(null)

  // The terminal the small view follows: the one the person chose, then the one the page named,
  // then the scene's own. A name that is no terminal of the scene is as good as none.
  const defaultFollowId = useMemo(() => pickDefaultFollowNodeId(scene.nodes), [scene.nodes])
  const terminalId = (nodeId: string | null): string | null =>
    nodeId !== null && scene.nodes.some((node) => node.id === nodeId && node.kind === "terminal") ? nodeId : null
  const namedFollowId = terminalId(followNodeId)
  const sideFollowId = namedFollowId ?? defaultFollowId
  const followedByPip = terminalId(selectedNodeId) ?? sideFollowId

  // Whether the small view is shown. Until the person chooses, the page's word stands; where the
  // page says nothing, the small view is open from the start where the scene is drawn in three
  // dimensions and has a terminal to follow. On the plan — where three dimensions are not to be
  // had — it stays closed: a second plan beside the first shows the same thing again, and there
  // is no camera to follow anything with.
  const pipShown = pipChoice ?? pipWord ?? (webgl && sideFollowId !== null)

  // The two views change hands only while the small view is on screen. Put away — by a person, by
  // the plan taking the place of the scene, or by a scene with nothing left to follow — the view
  // that fills the viewport is the page's own again at once, and the handover is not kept for the
  // next scene with a terminal in it.
  const viewsSwapped = swapped && pipShown
  if (swapped && !pipShown) {
    setSwapped(false)
  }

  // What the two views are asked to show. The one that fills the viewport shows the page's view.
  // The small one follows a terminal from behind — or shows the whole place, where the page's view
  // is itself the follow view or where there is nothing to follow. Swapping them exchanges the
  // two. Each is asked by a number of its own, as {@link hand} gives them.
  const followed = camera.followedNodeId
  const sideFollowed = camera.order.preset === "follow" ? null : followedByPip
  const sideOrder: CameraRequest = sideFollowed === null ? SECONDARY_ORDER : { preset: "follow", serial: 0, nodeId: sideFollowed }
  const nextHanding = hand(handings, { main: viewsSwapped ? sideOrder : camera.order, inset: viewsSwapped ? camera.order : sideOrder })
  if (nextHanding.handings.main !== handings.main || nextHanding.handings.inset !== handings.inset) {
    setHandings(nextHanding.handings)
  }
  const mainOrder = nextHanding.handed.main
  const insetOrder = nextHanding.handed.inset
  const mainFollowed = viewsSwapped ? sideFollowed : followed
  const insetFollowed = viewsSwapped ? followed : sideFollowed
  const active: ViewportSlot = viewsSwapped ? "inset" : "main"
  const insetCaption = insetCaptionOf(insetOrder, insetFollowed)
  // A press anywhere on the small view swaps it with the main one, as on the reference page. A
  // press that moved while it was held turned or panned the view, and is left to the view.
  const pressPip = (x: number, y: number): void => {
    pressOnPip.current = { x, y }
  }
  const releasePip = (x: number, y: number): void => {
    const held = pressOnPip.current
    pressOnPip.current = null
    if (held === null || Math.hypot(x - held.x, y - held.y) <= PIP_PRESS_TOLERANCE_PX) {
      setSwapped((isSwapped) => !isSwapped)
    }
  }
  // Where lines carry traffic, a word under the scene says what the dots on them are.
  const dotsFlow = trafficFlowing && scene.accessLines.some((line) => line.active)

  useEffect(() => {
    const onFullscreenChange = (): void => setFullscreen(document.fullscreenElement !== null)
    document.addEventListener("fullscreenchange", onFullscreenChange)
    return () => document.removeEventListener("fullscreenchange", onFullscreenChange)
  }, [])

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

  // The compass reads the view that fills the viewport, and not the small one beside it; a page
  // is told in the same way of that view's scene alone, and not of the small one's.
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
      onAzimuth={slot === "main" ? setAzimuthDeg : undefined}
      trafficFlowing={trafficFlowing}
      coverage={coverage}
      onScene={slot === "main" ? onScene : undefined}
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
      <div data-viewport-role="main" data-view={mainOrder.preset} data-followed-node={mainFollowed ?? undefined} className="absolute inset-0">
        {slotContent("main")}
      </div>
      {pipShown && (
        <div
          data-viewport-role="inset"
          data-view={insetOrder.preset}
          data-followed-node={insetFollowed ?? undefined}
          onPointerDown={(event) => pressPip(event.clientX, event.clientY)}
          onClick={(event) => releasePip(event.clientX, event.clientY)}
          className="absolute right-4 top-4 z-10 aspect-[1.54] max-h-[38%] w-[29%] min-w-[173px] max-w-[328px] cursor-pointer overflow-hidden rounded-mark border-[3px] border-card/95 bg-card shadow-float transition-colors hover:border-input-hover"
        >
          {slotContent("inset")}
          {/* Over the small view, a caption says what it shows beside the mark of a swap. It is
              also the keyboard's way to swap the view: its own press is answered there and is not
              answered a second time by the small view under it. Its words are white over a shadow
              that fades down from the top, so that they read over any scene. */}
          <button
            type="button"
            aria-label={`交换主视角与小窗：${insetCaption}`}
            title="交换主视角与小窗"
            onClick={(event) => {
              event.stopPropagation()
              setSwapped((isSwapped) => !isSwapped)
            }}
            className="absolute inset-x-0 top-0 z-20 flex cursor-pointer items-center justify-between gap-2 bg-linear-to-b from-[#1329439c] to-transparent px-2.5 pb-4 pt-1.5 text-left text-xs leading-5 text-white [text-shadow:0_1px_3px_#0013315c]"
          >
            <span className="truncate font-medium">{insetCaption}</span>
            <ArrowLeftRight aria-hidden="true" className="size-4 shrink-0" />
          </button>
        </div>
      )}
      <ViewportHUD
        azimuthDeg={azimuthDeg}
        compat={!webgl}
        pipShown={pipShown}
        onPreset={camera.takePreset}
        onZoom={zoom}
        onReset={camera.reset}
        onTogglePip={() => setPipChoice(!pipShown)}
        onSwapPip={() => setSwapped((isSwapped) => !isSwapped)}
        onToggleCompat={(compat) => setWebgl(!compat)}
        fullscreen={fullscreen}
        onToggleFullscreen={toggleFullscreen}
      />
      <p
        role="status"
        aria-label="视图状态"
        className="pointer-events-none absolute bottom-2 left-3 max-w-[60%] rounded-md bg-card/85 px-2 py-1 text-xs leading-5 text-muted-foreground"
      >
        {webgl ? "拖动旋转视角，右键拖动平移，滚轮缩放；点击节点查看详情。" : "此环境没有 WebGL，已切换到二维兼容视图：拖动平移，滚轮缩放，点击节点查看详情。"}
      </p>
      {coverage !== null && coverageLegend && <CoverageLegend coverage={coverage} />}
      {webgl && dotsFlow && (
        <p
          role="status"
          aria-label="连线说明"
          className="pointer-events-none absolute right-3 bottom-2 max-w-[46%] rounded-md bg-card/85 px-2 py-1 text-xs leading-5 text-muted-foreground"
        >
          连线上的光点为业务示意：方向随上行或下行，数量随速率变化。
        </p>
      )}
      {webgl && (
        <p
          role="status"
          aria-label="悬停读数"
          className="pointer-events-none absolute left-[5.25rem] top-3 max-w-[calc(50%-5.5rem)] rounded-md bg-card/85 px-2 py-1 text-xs leading-5 text-foreground"
        >
          {readoutText(hover, scene)}
        </p>
      )}
    </section>
  )
}

