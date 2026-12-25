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
 * The renderer and the control are the console's own build of Three.js. Nothing is loaded for
 * them, and where the browser cannot give a WebGL context the canvas says so and the viewport
 * draws the plan instead.
 */

import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react"
import type { ReactElement } from "react"
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js"
import { WebGLRenderer } from "three"
import type { CameraRequest } from "../shared/cameraPresets"
import type { HoverReadout } from "../shared/sceneReadout"
import type { TwinScene } from "../shared/twinScene"
import { useElementSize } from "../viewport2d/useElementSize"
import { azimuthOf, focusPose } from "./cameraRig"
import { TwinScene3D } from "./TwinScene3D"
import type { TwinSceneColours } from "./TwinScene3D"

/** What a page asks of the canvas directly. */
export interface SceneCanvasHandle {
  /** Brings the camera nearer to what it looks at (a factor above 1) or further from it. */
  zoomBy(factor: number): void
}

export interface SceneCanvasProps {
  /** The canvas to draw on; its WebGL context was opened by whoever made it. */
  readonly canvas: HTMLCanvasElement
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
}

/** How far the pointer must move before a press is a turn of the camera and not a click. */
const CLICK_TOLERANCE_PX = 4

/** The sharpest the canvas is drawn, in device pixels to a CSS pixel. */
const MOST_PIXEL_RATIO = 2

/**
 * Draws the scene on a canvas with WebGL.
 */
export const SceneCanvas = forwardRef<SceneCanvasHandle, SceneCanvasProps>(function SceneCanvas(
  { canvas, scene, selectedNodeId, order, followedNodeId, colours, onSelect, onHover, onUnavailable, onAzimuth },
  ref,
): ReactElement {
  const host = useRef<HTMLDivElement | null>(null)
  const renderer = useRef<WebGLRenderer | null>(null)
  const size = useElementSize(host)
  const [rig] = useState(() => new TwinScene3D(scene, colours))

  // The canvas's listeners outlive a render, and ask for the page's latest answers.
  const latest = useRef({ scene, onSelect, onHover, onAzimuth })
  latest.current = { scene, onSelect, onHover, onAzimuth }

  useImperativeHandle(ref, () => ({ zoomBy: (factor: number) => rig.zoomBy(factor) }), [rig])

  useEffect(() => {
    rig.update(scene, selectedNodeId)
  }, [rig, scene, selectedNodeId])

  const orderedSerial = order.serial
  useEffect(() => {
    if (order.preset === "focus") {
      const node = latest.current.scene.nodes.find((candidate) => candidate.id === order.nodeId)
      if (node !== undefined) {
        rig.flyTo(focusPose(node.position, latest.current.scene.bounds))
      }
      return
    }
    rig.flyToPreset(order.preset, latest.current.scene, followedNodeId)
    // A view is taken when it is asked for; what follows is no concern of this effect.
  }, [rig, orderedSerial])

  const followed = followedNodeId
  useEffect(() => {
    rig.follow(followed, latest.current.scene)
  }, [rig, followed])

  useEffect(() => {
    const element = host.current
    if (element === null) {
      return
    }
    let drawing: WebGLRenderer
    try {
      drawing = new WebGLRenderer({ canvas, antialias: true })
    } catch {
      // No context to draw with, or one the renderer cannot work with: the viewport draws the plan.
      onUnavailable()
      return
    }
    const drawingRef = drawing
    drawing.setPixelRatio(Math.min(window.devicePixelRatio || 1, MOST_PIXEL_RATIO))
    renderer.current = drawing
    element.appendChild(canvas)

    const control = new OrbitControls(rig.camera, canvas)
    control.enableDamping = true
    control.dampingFactor = 0.08
    // The camera does not go under the ground.
    control.maxPolarAngle = Math.PI / 2 - 0.02
    control.zoomSpeed = 1.1

    const onContextLost = (event: Event): void => {
      // The context is not restored by default: let the viewport know, and draw the plan instead.
      event.preventDefault()
      onUnavailable()
    }
    canvas.addEventListener("webglcontextlost", onContextLost)

    const pixelOf = (event: PointerEvent): readonly [number, number] => {
      const rect = canvas.getBoundingClientRect()
      return [event.clientX - rect.left, event.clientY - rect.top]
    }
    const readOut = (event: PointerEvent): void => {
      const [x, y] = pixelOf(event)
      const rect = canvas.getBoundingClientRect()
      const twin = latest.current.scene
      const hit = rig.pick(x, y, rect.width, rect.height)
      const ground = rig.groundPointAt(x, y, rect.width, rect.height)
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
      const rect = canvas.getBoundingClientRect()
      latest.current.onSelect(rig.pick(x, y, rect.width, rect.height))
    }
    const onPointerLeave = (): void => latest.current.onHover(null)
    canvas.addEventListener("pointerdown", onPointerDown)
    canvas.addEventListener("pointerup", onPointerUp)
    canvas.addEventListener("pointermove", readOut)
    canvas.addEventListener("pointerleave", onPointerLeave)

    let frame = 0
    let previous = performance.now()
    // The compass reads the whole degrees; it is told only when what it reads changes.
    let lastBearing = Number.NaN
    const tick = (now: number): void => {
      const seconds = Math.min(0.1, Math.max(0, (now - previous) / 1000))
      previous = now
      rig.advance(seconds)
      // The scene moved the camera: the control keeps to where the scene is looking.
      if (rig.takeCameraMoved()) {
        control.target.copy(rig.targetWorld())
      }
      control.update()
      if (!control.target.equals(rig.targetWorld())) {
        // The person panned: the scene takes up the view the control reached.
        rig.adoptCamera(rig.camera.position, control.target)
      }
      rig.syncMarkerVisibility()
      const bearing = Math.round(azimuthOf(rig.pose()))
      if (bearing !== lastBearing) {
        lastBearing = bearing
        latest.current.onAzimuth?.(bearing)
      }
      drawingRef.render(rig.scene, rig.camera)
      frame = requestAnimationFrame(tick)
    }
    frame = requestAnimationFrame(tick)

    return () => {
      cancelAnimationFrame(frame)
      canvas.removeEventListener("webglcontextlost", onContextLost)
      canvas.removeEventListener("pointerdown", onPointerDown)
      canvas.removeEventListener("pointerup", onPointerUp)
      canvas.removeEventListener("pointermove", readOut)
      canvas.removeEventListener("pointerleave", onPointerLeave)
      control.dispose()
      drawingRef.dispose()
      renderer.current = null
      canvas.remove()
    }
    // The renderer is made once for this canvas; what the page answers is read as it changes.
  }, [canvas, rig])

  const width = size.width
  const height = size.height
  useEffect(() => {
    renderer.current?.setSize(width, height, false)
    rig.resize(width, height)
  }, [rig, width, height])

  return <div ref={host} className="h-full w-full" />
})
