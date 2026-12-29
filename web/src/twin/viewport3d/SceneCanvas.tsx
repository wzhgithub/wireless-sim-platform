/**
 * The canvas the 3D viewport draws on: a WebGL renderer, the control a person turns, pans and
 * zooms the camera with, and the loop that carries a flight and the animations on frame by frame
 * (features 7, 8, 9, 13, 14 and 73).
 *
 * The scene and its camera are {@link TwinScene3D}'s; this component adds what needs a page: a
 * renderer for the canvas, an orbit control for the pointer, and the picking that turns a click
 * into a node and a hover into a readout. The scene and the control move one camera between
 * them: when the scene moves it — a flight, a followed node — the control keeps to where the
 * scene is looking, and when the person pans, the scene takes up the view the control reached.
 *
 * The renderer is set up deliberately: a tone mapping that keeps the sky and the shadows in
 * range, the page's own colour space at the output, shadows from the sun drawn once for the
 * place and again only when the camera comes to look at another stretch of it, and a pixel
 * ratio kept within bounds. The scene is drawn only when something in it changes — a window of
 * the run, a flight, the dots of traffic, the person turning the camera — and then for as long
 * as it goes on changing; a still scene is drawn once and left alone.
 *
 * The renderer and the control are the console's own build of Three.js. Nothing is loaded for
 * them. The canvas is this component's own, and the graphics context is opened for it only when
 * it is drawn on — never before, and never for a view that is not on screen. When the canvas
 * goes away, the scene, the renderer and that context are let go: a browser keeps a limited
 * number of contexts, and one held by a view nobody sees is one taken from the next.
 */

import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react"
import type { ReactElement } from "react"
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js"
import { ACESFilmicToneMapping, PCFShadowMap, SRGBColorSpace, TOUCH, Vector3, WebGLRenderer } from "three"
import type { CameraRequest } from "../shared/cameraPresets"
import type { CoverageOverlaySpec } from "./coverageOverlay"
import { reachOf } from "./cameraRig"
import type { HoverReadout } from "../shared/sceneReadout"
import type { TwinScene } from "../shared/twinScene"
import { useElementSize } from "../viewport2d/useElementSize"
import { azimuthOf } from "./cameraRig"
import { TwinScene3D } from "./TwinScene3D"
import type { TwinSceneColours } from "./TwinScene3D"

/** What a page asks of the canvas directly. */
export interface SceneCanvasHandle {
  /** Brings the camera nearer to what it looks at (a factor above 1) or further from it. */
  zoomBy(factor: number): void
}

export interface SceneCanvasProps {
  readonly scene: TwinScene
  readonly selectedNodeId: string | null
  readonly order: CameraRequest
  readonly followedNodeId: string | null
  readonly colours: TwinSceneColours
  readonly onSelect: (nodeId: string | null) => void
  /** What is under the pointer, or null when the pointer has left the canvas. */
  readonly onHover: (readout: HoverReadout | null) => void
  /** The browser would not let the scene be drawn here. */
  readonly onUnavailable: () => void
  /** Told which way the camera is looking, in degrees clockwise from the place's north, when that changes. */
  readonly onAzimuth?: (degrees: number) => void
  /** Whether the dots of traffic run along the access lines; they do unless a page stills them. */
  readonly trafficFlowing?: boolean
  /** A coverage field laid over the ground, or null for none. */
  readonly coverage?: CoverageOverlaySpec | null
  /** Told the scene each time one is made for the canvas, for a page that wants to ask it things while it is drawn. */
  readonly onScene?: (scene: TwinScene3D) => void
}

/** How far the pointer must move before a press is a turn of the camera and not a click. */
const CLICK_TOLERANCE_PX = 4

/** Two points less than a millimetre apart are the same point: the control's arithmetic leaves a rounding in it. */
const SAME_POINT_M2 = 1e-6

/** The sharpest the canvas is drawn, in device pixels to a CSS pixel. */
export const MOST_PIXEL_RATIO = 2

/** How many device pixels a pixel of the page is drawn on, for a screen of `devicePixelRatio` of them: the screen's own, and never more than {@link MOST_PIXEL_RATIO}. */
export function pixelRatioFor(devicePixelRatio: number): number {
  return Math.min(devicePixelRatio || 1, MOST_PIXEL_RATIO)
}

/**
 * The canvases whose graphics context was given up. A browser does not give a canvas that
 * context back, so such a canvas is never drawn on again: when the drawing resumes on one — as
 * it does when the console's strict mode mounts, unmounts and mounts a view in development — a
 * new canvas takes its place first.
 */
const spentCanvases = new WeakSet<HTMLCanvasElement>()

/**
 * Draws the scene on a canvas of its own with WebGL.
 */
export const SceneCanvas = forwardRef<SceneCanvasHandle, SceneCanvasProps>(function SceneCanvas(
  { scene, selectedNodeId, order, followedNodeId, colours, onSelect, onHover, onUnavailable, onAzimuth, trafficFlowing = true, coverage = null, onScene },
  ref,
): ReactElement {
  const host = useRef<HTMLDivElement | null>(null)
  const canvas = useRef<HTMLCanvasElement | null>(null)
  const renderer = useRef<WebGLRenderer | null>(null)
  // The scene is made when the canvas is first drawn on and let go when it stops being, with the
  // renderer it was drawn by: the two live and end together.
  const [rig, setRig] = useState<TwinScene3D | null>(null)
  const rigRef = useRef<TwinScene3D | null>(null)
  rigRef.current = rig
  const size = useElementSize(host)
  // Asks for the next frame to be drawn; the drawing loop sets it, and the rest of the component asks through it.
  const frameRequest = useRef<() => void>(() => undefined)

  // The canvas's listeners outlive a render, and ask for the page's latest answers.
  const latest = useRef({ scene, selectedNodeId, onSelect, onHover, onAzimuth, onUnavailable })
  latest.current = { scene, selectedNodeId, onSelect, onHover, onAzimuth, onUnavailable }

  useImperativeHandle(
    ref,
    () => ({
      zoomBy: (factor: number) => {
        rigRef.current?.zoomBy(factor)
        // A zoom is the person's own move, and draws a frame as one.
        frameRequest.current()
      },
    }),
    [],
  )

  useEffect(() => {
    if (rig !== null) {
      rig.update(scene, selectedNodeId)
      frameRequest.current()
    }
  }, [rig, scene, selectedNodeId])

  // A view is taken each time it is asked for, and again whenever what it names changes — its
  // preset, the node it comes close to or follows, or its number — and not by the number alone.
  // A canvas is handed the other view's request when the two views change hands, and that request
  // may carry a number this canvas has already answered.
  const orderedPreset = order.preset
  const orderedNode = order.nodeId
  const orderedSerial = order.serial
  useEffect(() => {
    if (rig === null) {
      return
    }
    if (order.preset === "focus") {
      const node = scene.nodes.find((candidate) => candidate.id === order.nodeId)
      if (node !== undefined) {
        rig.flyToFocus(node.position, scene)
      }
    } else {
      rig.flyToPreset(order.preset, scene, followedNodeId)
    }
    // A view is taken when it is asked for; what follows is no concern of this effect.
    frameRequest.current()
  }, [rig, orderedPreset, orderedNode, orderedSerial])

  const followed = followedNodeId
  useEffect(() => {
    rig?.follow(followed, scene)
    frameRequest.current()
  }, [rig, followed, scene])

  useEffect(() => {
    rig?.setTrafficFlowing(trafficFlowing)
    frameRequest.current()
  }, [rig, trafficFlowing])

  useEffect(() => {
    rig?.setCoverage(coverage)
    frameRequest.current()
  }, [rig, coverage])

  useEffect(() => {
    let element = canvas.current
    if (element === null) {
      return
    }
    if (spentCanvases.has(element)) {
      const fresh = element.cloneNode(false) as HTMLCanvasElement
      element.replaceWith(fresh)
      canvas.current = fresh
      element = fresh
    }
    // Ask this canvas for a WebGL context before constructing Three's renderer: on a browser that
    // exposes WebGL globals without a usable GPU context (such as headless --disable-gpu),
    // `new WebGLRenderer` logs multiple console errors before throwing. Checking here keeps the
    // exact same one-context-per-canvas lifecycle while falling back to the 2D plan silently.
    const contextAttrs: WebGLContextAttributes = { alpha: false, antialias: true }
    let context: WebGLRenderingContext | WebGL2RenderingContext | null
    try {
      context = (element.getContext("webgl2", contextAttrs) ??
        element.getContext("webgl", contextAttrs)) as WebGLRenderingContext | WebGL2RenderingContext | null
    } catch {
      context = null
    }
    if (context === null) {
      latest.current.onUnavailable()
      return
    }
    let drawing: WebGLRenderer
    try {
      drawing = new WebGLRenderer({ canvas: element, context, antialias: true })
    } catch {
      // No context to draw with, or one the renderer cannot work with: the viewport draws the plan.
      latest.current.onUnavailable()
      return
    }
    const drawingRef = drawing
    // The renderer is set up once, for the scene it will draw: the page's colours at the output,
    // a tone mapping that keeps a bright sky and a shadowed street both in range, the sun's
    // shadows drawn once for the place, and no more device pixels to a pixel than a screen shows.
    drawing.outputColorSpace = SRGBColorSpace
    drawing.toneMapping = ACESFilmicToneMapping
    drawing.toneMappingExposure = 1.0
    drawing.shadowMap.enabled = true
    drawing.shadowMap.type = PCFShadowMap
    drawing.shadowMap.autoUpdate = false
    drawing.shadowMap.needsUpdate = true
    drawing.setPixelRatio(pixelRatioFor(window.devicePixelRatio))
    const drawn = new TwinScene3D(latest.current.scene, colours)
    drawn.update(latest.current.scene, latest.current.selectedNodeId)
    drawn.setTrafficFlowing(trafficFlowing)
    renderer.current = drawing
    setRig(drawn)
    onScene?.(drawn)

    const control = new OrbitControls(drawn.camera, element)
    control.enableDamping = true
    control.dampingFactor = 0.08
    // The camera does not go under the ground, and no further from what it looks at than the
    // whole place three times over; the limit is set again on every frame, for the place the
    // scene has come to know by then.
    control.maxPolarAngle = Math.PI / 2 - 0.02
    control.minDistance = 2
    control.maxDistance = reachOf(latest.current.scene.bounds) * 3
    control.zoomSpeed = 1.1
    // One finger turns the camera and two fingers pan and zoom it, as on a phone.
    control.touches.ONE = TOUCH.ROTATE
    control.touches.TWO = TOUCH.DOLLY_PAN

    const onContextLost = (event: Event): void => {
      // The context is not restored by default: let the viewport know, and draw the plan instead.
      event.preventDefault()
      latest.current.onUnavailable()
    }
    element.addEventListener("webglcontextlost", onContextLost)

    const pixelOf = (event: PointerEvent): readonly [number, number] => {
      const rect = element.getBoundingClientRect()
      return [event.clientX - rect.left, event.clientY - rect.top]
    }
    const readOut = (event: PointerEvent): void => {
      const [x, y] = pixelOf(event)
      const rect = element.getBoundingClientRect()
      const twin = latest.current.scene
      const hit = drawn.pick(x, y, rect.width, rect.height)
      const ground = drawn.groundPointAt(x, y, rect.width, rect.height)
      if (ground === null) {
        latest.current.onHover(null)
        return
      }
      latest.current.onHover({
        x: ground[0],
        y: ground[1],
        nodeId: hit !== null && twin.nodes.some((node) => node.id === hit) ? hit : null,
        obstacleId: hit !== null && twin.obstacles.some((obstacle) => obstacle.id === hit) ? hit : null,
      })
    }
    let press: { readonly x: number; readonly y: number } | null = null
    const onPointerDown = (event: PointerEvent): void => {
      if (event.button === 0) {
        press = { x: event.clientX, y: event.clientY }
      }
    }
    const onPointerUp = (event: PointerEvent): void => {
      const held = press
      press = null
      if (held === null || Math.hypot(event.clientX - held.x, event.clientY - held.y) > CLICK_TOLERANCE_PX) {
        return
      }
      const [x, y] = pixelOf(event)
      const rect = element.getBoundingClientRect()
      latest.current.onSelect(drawn.pick(x, y, rect.width, rect.height))
    }
    const onPointerLeave = (): void => latest.current.onHover(null)
    element.addEventListener("pointerdown", onPointerDown)
    element.addEventListener("pointerup", onPointerUp)
    element.addEventListener("pointermove", readOut)
    element.addEventListener("pointerleave", onPointerLeave)

    // How many frames have been drawn, told to the page through the host, so that it can be seen
    // that a still scene is left alone.
    const TRAFFIC_FRAME_INTERVAL_MS = 50
    let frames = 0
    let running = false
    let requested = 0
    let trafficTimer: ReturnType<typeof setTimeout> | null = null
    // The time of the frame before, as the browser's own clock gave it; null before the first
    // frame of a run, which then stands still.
    let previous: number | null = null
    // True while the loop itself asks the control to settle, so that the control's own
    // announcement of that change is not taken for a person's.
    let settling = false
    // Where the scene itself last put the camera. The camera found anywhere else was taken
    // there by the control, for a person.
    const whereScenePutIt = new Vector3()
    // Whether the control moved the camera on its own since the frame before. The control applies
    // what a person does to it at once — a drag, a pan, a notch of the wheel — and announces it;
    // this is that announcement, kept for the frame that follows. It is not read from the
    // camera's place alone: the scene may have moved the camera as well in the same gap.
    let movedByControl = false
    // The compass reads the whole degrees; it is told only when what it reads changes.
    let lastBearing = Number.NaN
    const tick = (now: number): void => {
      running = false
      const seconds = previous === null ? 0 : Math.min(0.1, Math.max(0, (now - previous) / 1000))
      previous = now
      // The person has had hold of the camera since the frame before. The scene is told first,
      // before it moves the camera on: otherwise a flight still on its way, or a camera that
      // follows a node from behind, would take the camera back from the person in this very
      // frame. A turn or a zoom moves the camera and not the point it looks at, so that point is
      // still the scene's own — which may have moved on since the control was last told of it.
      if (movedByControl) {
        movedByControl = false
        if (drawn.takeCameraMoved()) {
          control.target.copy(drawn.targetWorld())
        }
        drawn.adoptCamera(drawn.camera.position, control.target)
        whereScenePutIt.copy(drawn.camera.position)
      }
      drawn.advance(seconds)
      // The scene moved the camera: the control keeps to where the scene is looking, and where it
      // now stands is taken as the scene's own place for it.
      if (drawn.takeCameraMoved()) {
        control.target.copy(drawn.targetWorld())
        whereScenePutIt.copy(drawn.camera.position)
      }
      control.maxDistance = drawn.reachMetres() * 3
      settling = true
      const moving = control.update()
      settling = false
      if (drawn.camera.position.distanceToSquared(whereScenePutIt) > SAME_POINT_M2 || control.target.distanceToSquared(drawn.targetWorld()) > SAME_POINT_M2) {
        // The rest of a turn the person began is applied by the control inside this frame, where
        // its announcement is the loop's own. The scene takes up the view the control reached,
        // keeps what it looks at inside the place, and lets go of its own view: a flight still on
        // its way, or a camera that follows a node from behind, does not take the camera back
        // from the person on the next frame.
        drawn.adoptCamera(drawn.camera.position, control.target)
        whereScenePutIt.copy(drawn.camera.position)
      }
      drawn.focusShadows()
      if (drawn.takeShadowDirty()) {
        drawingRef.shadowMap.needsUpdate = true
      }
      drawn.syncOverlay(element.clientWidth, element.clientHeight)
      const bearing = Math.round(azimuthOf(drawn.pose()))
      if (bearing !== lastBearing) {
        lastBearing = bearing
        latest.current.onAzimuth?.(bearing)
      }
      drawingRef.render(drawn.scene, drawn.camera)
      frames += 1
      if (host.current !== null) {
        host.current.dataset["frames"] = String(frames)
      }
      // Full-rate frames run while the camera moves, a flight plays, or a handover rings;
      // steady traffic dots alone step at ~20 fps to avoid 60 fps full-scene redraws at rest.
      if (drawn.hasActiveMotion() || moving) {
        requestFrame()
      } else if (drawn.isAnimating()) {
        if (trafficTimer === null) {
          trafficTimer = setTimeout(() => {
            trafficTimer = null
            requestFrame()
          }, TRAFFIC_FRAME_INTERVAL_MS)
        }
      } else {
        previous = null
      }
    }
    const requestFrame = (): void => {
      if (trafficTimer !== null) {
        clearTimeout(trafficTimer)
        trafficTimer = null
      }
      if (!running) {
        running = true
        requested = requestAnimationFrame(tick)
      }
    }
    frameRequest.current = requestFrame
    // The control announces each change made to it. One announced outside the loop's own settling
    // is the control's own doing, between frames: a person's drag, pan or notch of the wheel. It
    // draws a frame, in which the scene is told that the camera is no longer where it put it.
    const onChanged = (): void => {
      if (!settling) {
        movedByControl = true
        requestFrame()
      }
    }
    control.addEventListener("change", onChanged)
    requestFrame()

    return () => {
      if (trafficTimer !== null) {
        clearTimeout(trafficTimer)
        trafficTimer = null
      }
      if (running) {
        cancelAnimationFrame(requested)
      }
      element.removeEventListener("webglcontextlost", onContextLost)
      element.removeEventListener("pointerdown", onPointerDown)
      element.removeEventListener("pointerup", onPointerUp)
      element.removeEventListener("pointermove", readOut)
      element.removeEventListener("pointerleave", onPointerLeave)
      control.removeEventListener("change", onChanged)
      control.dispose()
      // Everything the canvas held is let go: the scene, the renderer, and the graphics context
      // the renderer opened for the canvas, which the browser may then give to another.
      drawn.dispose()
      drawingRef.dispose()
      drawingRef.forceContextLoss()
      renderer.current = null
      spentCanvases.add(element)
    }
    // The renderer, the scene and the control are made once for the canvas, in the colours of the
    // scheme it is drawn in; what the page answers is read as it changes.
  }, [colours])

  const width = size.width
  const height = size.height
  useEffect(() => {
    renderer.current?.setSize(width, height, false)
    rig?.resize(width, height)
    frameRequest.current()
  }, [rig, width, height])

  return (
    <div ref={host} className="h-full w-full" data-frames="0">
      <canvas ref={canvas} className="block h-full w-full touch-none" />
    </div>
  )
})
