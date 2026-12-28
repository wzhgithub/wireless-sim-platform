/**
 * The canvas the Constellation View draws on: a WebGL renderer over {@link ConstellationScene},
 * the control a person turns and zooms the camera with, and the clock that carries the
 * simulation time forward while it is played.
 *
 * The canvas draws only when something changes: the time while it is played, a flight to a
 * named view, the camera while a person moves it, the data, the colours or the room when they
 * change. Nothing asks for a frame otherwise, so a view at rest costs nothing.
 *
 * The renderer and the control are the console's own build of Three.js; nothing is loaded for
 * them. The graphics context is opened for the canvas when it is first drawn on, and given up
 * with everything else when the canvas goes away. Where the browser gives no context, the view
 * says so and draws nothing.
 *
 * The clock that carries time forward is the browser's own. It only moves the view along the
 * span it was given, and no position is computed from it: every place a satellite is drawn at
 * is the gateway's, from the engine's mathematics of orbits.
 */

import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react"
import type { ReactElement, RefObject } from "react"
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js"
import { Color, WebGLRenderer } from "three"
import type { ConstellationColours } from "./colours"
import { BEAM_DETAIL_KM, ConstellationScene } from "./ConstellationScene"
import type { NamedView } from "./ConstellationScene"
import type { ConstellationViewJson } from "./types"

/** What a page asks of the canvas directly. */
export interface ConstellationCanvasHandle {
  /** Moves the view to ``seconds`` of the simulation, held to the span it was given. */
  seek(seconds: number): void
}

/** An order to fly to a named view; a new `serial` is a new order, even for the same view. */
export interface ViewOrder {
  readonly view: NamedView
  readonly shellId?: string
  readonly serial: number
}

export interface ConstellationCanvasProps {
  readonly data: ConstellationViewJson
  readonly colours: ConstellationColours
  /** Whether the simulation time is carried forward. */
  readonly playing: boolean
  /** Whether the reach of the beams is drawn on the ground; drawn unless told not to. */
  readonly beamsShown?: boolean
  /** How many seconds of the simulation pass per second of the clock: 1 is real time. */
  readonly speed: number
  readonly view: ViewOrder
  /** Told the simulation time the view stands at, whenever it changes. */
  readonly onTime: (seconds: number) => void
  /** Told whether the camera is near enough to the park to offer the way to its scene. */
  readonly onNearPark: (near: boolean) => void
  /** The browser would not let the scene be drawn here. */
  readonly onUnavailable: () => void
}

/** The sharpest the canvas is drawn, in device pixels to a CSS pixel. */
const MOST_PIXEL_RATIO = 2

/** The most a single frame carries the clock forward, in seconds: a tab that was asleep does not
 * jump the view ahead when it wakes. */
const LONGEST_FRAME_S = 0.1

/** The nearest the camera may come to what it looks at, in kilometres. */
const NEAREST_KM = 0.5

/** The room a view is drawn in until the page has been measured. */
const ASSUMED_ROOM = { width: 640, height: 420 }

/** How the page labels a place whose position is an assumption. */
export const ASSUMED_PLACE_SUFFIX = "（假设位置）"

/**
 * Draws one Constellation View on a canvas of its own with WebGL.
 */
export const ConstellationCanvas = forwardRef<ConstellationCanvasHandle, ConstellationCanvasProps>(
  function ConstellationCanvas(
    { data, colours, playing, beamsShown = true, speed, view, onTime, onNearPark, onUnavailable },
    ref,
  ): ReactElement {
    const host = useRef<HTMLDivElement | null>(null)
    const canvas = useRef<HTMLCanvasElement | null>(null)
    const labels = useRef<HTMLDivElement | null>(null)
    const scene = useRef<ConstellationScene | null>(null)
    const renderer = useRef<WebGLRenderer | null>(null)
    /** Asks the canvas's loop for one frame; null while nothing is drawn. */
    const requestDraw = useRef<(() => void) | null>(null)
    const clock = useRef({ time: data.times_s[0] ?? 0, playing, speed })

    // The loop reads the page's latest answers as it runs; its closures outlive a render.
    const latest = useRef({ onTime, onNearPark, onUnavailable })
    latest.current = { onTime, onNearPark, onUnavailable }

    const room = useElementSize(host)

    useImperativeHandle(ref, () => ({ seek: (seconds) => seek(seconds) }), [])

    /** Moves the view to ``seconds`` and draws the frame it stands at. */
    const seek = (seconds: number): void => {
      const drawn = scene.current
      clock.current.time = seconds
      if (drawn !== null) {
        drawn.setTime(seconds)
        latest.current.onTime(drawn.time())
        requestDraw.current?.()
      }
    }

    useEffect(() => {
      clock.current.playing = playing
      clock.current.speed = speed
      if (playing) {
        requestDraw.current?.()
      }
    }, [playing, speed])

    useEffect(() => {
      scene.current?.showBeams(beamsShown)
      requestDraw.current?.()
    }, [beamsShown, scene])

    const ordered = view.serial
    useEffect(() => {
      const drawn = scene.current
      if (drawn !== null) {
        drawn.showView(view.view, view.shellId)
        drawn.showShell(view.view === "shell" ? (view.shellId ?? null) : null)
        requestDraw.current?.()
      }
      // What follows a view is no concern of this effect: only a new order is.
    }, [ordered])

    useEffect(() => {
      const element = canvas.current
      if (element === null) {
        return
      }
      let context: WebGLRenderingContext | WebGL2RenderingContext | null
      try {
        const attributes: WebGLContextAttributes = { alpha: true, antialias: true }
        context = (element.getContext("webgl2", attributes) ??
          element.getContext("webgl", attributes)) as WebGLRenderingContext | WebGL2RenderingContext | null
      } catch {
        context = null
      }
      if (context === null) {
        latest.current.onUnavailable()
        return
      }
      let drawing: WebGLRenderer
      try {
        drawing = new WebGLRenderer({
          canvas: element,
          context,
          antialias: true,
          alpha: true,
          logarithmicDepthBuffer: true,
        })
      } catch {
        latest.current.onUnavailable()
        return
      }
      drawing.setPixelRatio(Math.min(window.devicePixelRatio || 1, MOST_PIXEL_RATIO))
      // Nothing is painted behind the scene: the page's own ground shows through.
      drawing.setClearColor(new Color(), 0)
      const drawn = new ConstellationScene(data, colours)
      drawn.setTime(clock.current.time)
      latest.current.onTime(drawn.time())
      // The scene is made with what the page asks for as it stands: the view it names, the shell
      // it stands out and whether the reach of the beams is drawn. The effects above act on a
      // change to one of them, and a change that came before the scene existed is otherwise lost,
      // as it is when the console changes its colour scheme while the page is open. The camera
      // stands at the view at once: the page named it before, and names it still.
      drawn.showView(view.view, view.shellId, false)
      drawn.showShell(view.view === "shell" ? (view.shellId ?? null) : null)
      drawn.showBeams(beamsShown)
      const parkPosition = drawn.parkPosition()
      const control = new OrbitControls(drawn.camera, element)
      control.enableDamping = true
      control.dampingFactor = 0.08
      control.minDistance = NEAREST_KM
      control.maxDistance = drawn.highestOrbitKm() * 8
      control.zoomSpeed = 1.2
      control.target.copy(drawn.poseOfCamera().target)
      scene.current = drawn
      renderer.current = drawing

      let frame = 0
      let previous = performance.now()
      let lastNear: boolean | null = null
      const labelNodes = new Map<string, { readonly element: HTMLElement; visible: boolean | null; transform: string }>()
      if (labels.current !== null) {
        for (const node of labels.current.querySelectorAll<HTMLElement>("[data-label-id]")) {
          const id = node.dataset["labelId"]
          if (id !== undefined) {
            labelNodes.set(id, { element: node, visible: null, transform: "" })
          }
        }
      }
      const placeLabels = (): void => {
        for (const anchor of drawn.labels()) {
          const cached = labelNodes.get(anchor.id)
          if (cached === undefined) {
            continue
          }
          if (cached.visible !== anchor.visible) {
            cached.visible = anchor.visible
            cached.element.hidden = !anchor.visible
          }
          if (anchor.visible) {
            const transform = `translate(${anchor.x.toFixed(1)}px, ${anchor.y.toFixed(1)}px)`
            if (cached.transform !== transform) {
              cached.transform = transform
              cached.element.style.transform = transform
            }
          }
        }
      }
      const tick = (now: number): void => {
        frame = 0
        const seconds = Math.min(LONGEST_FRAME_S, Math.max(0, (now - previous) / 1000))
        previous = now
        let again = false
        if (clock.current.playing) {
          const first = data.times_s[0] ?? 0
          const last = data.times_s[data.times_s.length - 1] ?? 0
          // The span is played round again from its start once it reaches its end.
          const next = clock.current.time + seconds * clock.current.speed
          clock.current.time = next >= last ? first : next
          drawn.setTime(clock.current.time)
          latest.current.onTime(drawn.time())
          again = true
        }
        if (drawn.flying()) {
          // The scene carries the camera: the control keeps to where the scene is looking.
          drawn.advance(seconds)
          control.target.copy(drawn.poseOfCamera().target)
          again = true
        } else if (control.update()) {
          // A person moved the camera: the scene takes up the view the control reached.
          drawn.adoptCamera(drawn.camera.position, control.target)
          again = true
        }
        drawn.setBeamDetail(
          drawn.camera.position.distanceTo(parkPosition) < BEAM_DETAIL_KM ? "beams" : "footprint",
        )
        placeLabels()
        const near = drawn.nearPark()
        if (near !== lastNear) {
          lastNear = near
          latest.current.onNearPark(near)
        }
        drawing.render(drawn.scene, drawn.camera)
        if (again) {
          frame = requestAnimationFrame(tick)
        }
      }
      const askForFrame = (): void => {
        if (frame === 0) {
          frame = requestAnimationFrame(tick)
        }
      }
      requestDraw.current = askForFrame
      control.addEventListener("change", askForFrame)
      const onContextLost = (event: Event): void => {
        event.preventDefault()
        latest.current.onUnavailable()
      }
      element.addEventListener("webglcontextlost", onContextLost)
      askForFrame()

      return () => {
        cancelAnimationFrame(frame)
        requestDraw.current = null
        control.removeEventListener("change", askForFrame)
        element.removeEventListener("webglcontextlost", onContextLost)
        control.dispose()
        drawn.dispose()
        drawing.dispose()
        drawing.forceContextLoss()
        scene.current = null
        renderer.current = null
      }
      // The renderer, the scene and the control are made once for a view's data, in the colours
      // of the scheme it is drawn in.
    }, [data, colours])

    const width = room.width
    const height = room.height
    useEffect(() => {
      renderer.current?.setSize(width, height, false)
      scene.current?.resize(width, height)
      requestDraw.current?.()
    }, [width, height, scene])

    return (
      <div ref={host} className="constellation-canvas" role="region" aria-label="星座视图场景">
        <canvas ref={canvas} className="constellation-canvas__drawing" />
        <div ref={labels} className="constellation-canvas__labels">
          {[...data.feeder_stations, data.park].map((place) => (
            <span
              key={place.place_id}
              data-label-id={place.place_id}
              data-kind={place.assumed ? "park" : "station"}
              className="constellation-label"
              hidden
            >
              {place.name}
              {place.assumed ? ASSUMED_PLACE_SUFFIX : ""}
            </span>
          ))}
        </div>
      </div>
    )
  },
)

/** The room the page gives an element, read when it is drawn and whenever the page changes it;
 * a room is assumed until the page can be measured, so a view always has a size to fit into. */
function useElementSize(ref: RefObject<HTMLElement | null>): { readonly width: number; readonly height: number } {
  const [size, setSize] = useState<{ width: number; height: number }>(ASSUMED_ROOM)

  useEffect(() => {
    const element = ref.current
    if (element === null) {
      return
    }
    const read = (): void => {
      const width = element.clientWidth
      const height = element.clientHeight
      if (width > 0 && height > 0) {
        setSize((known) => (known.width === width && known.height === height ? known : { width, height }))
      }
    }
    read()
    const observer = typeof ResizeObserver === "function" ? new ResizeObserver(read) : null
    observer?.observe(element)
    window.addEventListener("resize", read)
    return () => {
      observer?.disconnect()
      window.removeEventListener("resize", read)
    }
  }, [ref])

  return size
}
