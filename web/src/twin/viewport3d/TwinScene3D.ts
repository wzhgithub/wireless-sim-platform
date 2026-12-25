/**
 * The scene of a window of a run as Three.js holds it, and the camera that looks at it (features
 * 7–10 and 13–18, 21): the place's ground and bodies, its scenery, every node as a solid that
 * says what it is, the lines from each terminal to the station serving it with traffic running
 * along them, the ray a blocked terminal's way takes, and the ring of a handover.
 *
 * The class knows Three.js and nothing of the page: no renderer, no canvas, no pointer. That is
 * what lets it be asked questions where nothing is drawn — which node a ray from the camera hits,
 * which marks a body hides, where a flight has got to — and drawn by a canvas where something is.
 * A page moves the camera by posing it ({@link TwinScene3D.setPose}), flying it
 * ({@link TwinScene3D.flyTo}), or following a node ({@link TwinScene3D.follow}), and carries a
 * flight and the animations on by the time that passed ({@link TwinScene3D.advance}).
 *
 * Where the place has more than a handful of nodes, the terminals are drawn as instances of one
 * solid rather than as an object each, so that a thousand of them cost what a few do.
 */

import {
  BoxGeometry,
  BufferAttribute,
  BufferGeometry,
  CanvasTexture,
  Color,
  ConeGeometry,
  CylinderGeometry,
  DirectionalLight,
  DoubleSide,
  EdgesGeometry,
  ExtrudeGeometry,
  Group,
  HemisphereLight,
  IcosahedronGeometry,
  InstancedMesh,
  Line,
  LineBasicMaterial,
  LineDashedMaterial,
  LineSegments,
  Matrix4,
  Mesh,
  MeshBasicMaterial,
  MeshLambertMaterial,
  OctahedronGeometry,
  PerspectiveCamera,
  Plane,
  PlaneGeometry,
  Points,
  PointsMaterial,
  Raycaster,
  RingGeometry,
  Scene,
  Shape,
  SphereGeometry,
  Sprite,
  SpriteMaterial,
  SRGBColorSpace,
  TorusGeometry,
  Vector2,
  Vector3,
} from "three"
import type { Object3D } from "three"
import type { ChartTheme } from "../../ui/chartTheme"
import type { Vec3 } from "../api/types"
import type { CameraPresetId } from "../shared/cameraPresets"
import { glyphOf } from "../shared/nodeGlyphs"
import type { NodeGlyphShape } from "../shared/nodeGlyphs"
import type { SceneObstacle, TwinScene } from "../shared/twinScene"
import { FLIGHT_SECONDS, interpolatePose, poseForPreset } from "./cameraRig"
import type { CameraPose } from "./cameraRig"

/** The colours the scene is drawn with, as the chart theme names them for the scheme the page is in. */
export interface TwinSceneColours {
  readonly ground: string
  readonly grid: string
  readonly obstacle: string
  readonly highlight: string
  readonly outline: string
  readonly station: string
  readonly terminal: string
  readonly monitor: string
  readonly jammer: string
  readonly link: string
  readonly ray: string
  readonly pulse: string
  readonly label: string
}

/** Greys with no meaning of their own, for a scene built where no scheme is known. */
export const NEUTRAL_SCENE_COLOURS: TwinSceneColours = {
  ground: "#ffffff",
  grid: "#cccccc",
  obstacle: "#999999",
  highlight: "#555555",
  outline: "#333333",
  station: "#333333",
  terminal: "#777777",
  monitor: "#aaaaaa",
  jammer: "#555555",
  link: "#999999",
  ray: "#555555",
  pulse: "#777777",
  label: "#333333",
}

/** The scene's colours from the chart theme: a node wears its kind's colour, and a blocked way is drawn in the colour of what went wrong. */
export function sceneColoursOf(theme: ChartTheme): TwinSceneColours {
  return {
    ground: theme.surface,
    grid: theme.grid,
    obstacle: theme.text,
    highlight: theme.error,
    outline: theme.text,
    station: theme.palette[0],
    terminal: theme.palette[1],
    monitor: theme.palette[2],
    jammer: theme.palette[3],
    link: theme.primary,
    ray: theme.error,
    pulse: theme.palette[3],
    label: theme.text,
  }
}

/** A point of the venue in the scene's axes: the venue's x is the scene's x, its height is the scene's y, and its y — north — is the scene's −z, so that north runs away from a camera at the south. */
export function worldOf(point: Vec3): Vector3 {
  return new Vector3(point[0], point[2], -point[1])
}

/** A point of the scene's axes back in the venue's. */
function venueOf(point: Vector3): Vec3 {
  return [point.x, -point.z, point.y]
}

/** The solids a node's mark takes, other than a station's mast. */
type ShapeGlyph = Exclude<NodeGlyphShape, "mast">

const SHAPE_GLYPHS: readonly ShapeGlyph[] = ["dot", "square", "diamond", "lens", "ring", "burst"]

function geometryOf(glyph: ShapeGlyph): BufferGeometry {
  switch (glyph) {
    case "square":
      return new BoxGeometry(0.85, 0.85, 0.85)
    case "diamond":
      return new OctahedronGeometry(0.65)
    case "ring":
      return new TorusGeometry(0.4, 0.14, 8, 16)
    case "burst":
      return new IcosahedronGeometry(0.6, 0)
    default:
      return new SphereGeometry(0.5, 12, 8)
  }
}

/** How long the ring of a handover takes to spread and fade, in seconds. */
export const HANDOVER_RING_SECONDS = 1.4

/** How long a pulse of traffic takes to run along a line, in seconds. */
const LINK_PULSE_SECONDS = 1.6

/** How high above a station its mark, and its caption, stand. */
const MARKER_HEIGHT_M = 3.2

/** The steps a grid on the ground may be drawn at, in metres. */
const GRID_STEPS: readonly number[] = [0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000]

/** Where one instance of an instanced solid is drawn, and which node it draws. */
interface InstanceSlot {
  readonly mesh: InstancedMesh
  readonly index: number
}

/** A handover's ring as it is drawn, and how old it is. */
interface DrawnPulse {
  readonly nodeId: string
  readonly mesh: Mesh
  age: number
}

/** What the field `twinId` of an object names: the node or the body the object draws. */
const idOf = (object: Object3D): string | undefined => {
  const id: unknown = object.userData["twinId"]
  return typeof id === "string" ? id : undefined
}

/** Disposes of what an object holds: its geometry and its materials, and the picture a caption was drawn into. */
function disposeOf(object: Object3D): void {
  if (object instanceof InstancedMesh) {
    // An instanced solid keeps buffers of its own for where and in what colour its instances stand.
    object.dispose()
  }
  if (object instanceof Mesh || object instanceof Line || object instanceof Points) {
    object.geometry.dispose()
    for (const material of Array.isArray(object.material) ? object.material : [object.material]) {
      material.dispose()
    }
  } else if (object instanceof Sprite) {
    object.material.map?.dispose()
    object.material.dispose()
  }
}

/**
 * What the scene draws of a place, in a string that changes when any of it does: its bounds,
 * what stands in it, what is drawn in it for the eye alone, and which nodes are in it. A run's
 * nodes are often known before the venue it was made in is read, and a venue may change: the
 * scene is drawn again whenever this changes, and only then.
 */
function placeSignature(twin: TwinScene): string {
  return JSON.stringify([
    twin.bounds,
    twin.obstacles.map((obstacle) => [obstacle.id, obstacle.shape, obstacle.position, obstacle.size, obstacle.yawDeg, obstacle.footprint, obstacle.siteLocked]),
    twin.scenery.map((item) => [item.id, item.kind, item.position, item.size, item.points]),
    twin.nodes.map((node) => node.id),
  ])
}

/** Lays a ring flat on the ground. */
function flat(mesh: Mesh): Mesh {
  mesh.rotation.x = -Math.PI / 2
  return mesh
}

/** The solid of a body of the place, as wide and deep as its footprint and as tall as it is. */
function obstacleGeometry(obstacle: SceneObstacle): BufferGeometry {
  const [width, depth, height] = obstacle.size
  if (obstacle.shape === "polygon") {
    const shape = new Shape()
    obstacle.footprint?.forEach(([x, y], index) => {
      if (index === 0) {
        shape.moveTo(x, y)
      } else {
        shape.lineTo(x, y)
      }
    })
    shape.closePath()
    const geometry = new ExtrudeGeometry(shape, { depth: height, bevelEnabled: false })
    geometry.rotateX(-Math.PI / 2)
    return geometry
  }
  if (obstacle.shape === "cylinder") {
    return new CylinderGeometry(width / 2, width / 2, height, 16)
  }
  return new BoxGeometry(width, height, depth)
}

/** A caption that always faces the camera, drawn once into a picture; none where no canvas can be drawn on. */
function labelSprite(text: string, colour: string): Sprite {
  const material = new SpriteMaterial({ transparent: true })
  try {
    const canvas = document.createElement("canvas")
    canvas.width = 256
    canvas.height = 64
    const drawing = canvas.getContext("2d")
    if (drawing !== null) {
      drawing.fillStyle = colour
      drawing.font = "28px sans-serif"
      drawing.textAlign = "center"
      drawing.textBaseline = "middle"
      drawing.fillText(text, 128, 32)
      const texture = new CanvasTexture(canvas)
      texture.colorSpace = SRGBColorSpace
      material.map = texture
    }
  } catch {
    // No canvas to draw a caption on: the mark stands without its caption.
  }
  const sprite = new Sprite(material)
  sprite.scale.set(6, 1.5, 1)
  return sprite
}

/** A mark that may be captioned, and where it stands, in the venue's metres. */
export interface SceneMarker {
  readonly id: string
  readonly position: Vec3
}

/**
 * The Three.js scene and camera of the twin's 3D viewport.
 */
export class TwinScene3D {
  readonly scene = new Scene()
  readonly camera = new PerspectiveCamera(50, 16 / 9, 0.1, 60_000)

  readonly #colours: TwinSceneColours
  /** What stands in the place and what is drawn from one window to the next. */
  readonly #place = new Group()
  /** The rays drawn through what blocks a node's way, and the rings of handovers. */
  readonly #effects = new Group()
  /** The ring under the selected node. */
  readonly #selection = new Group()
  readonly #raycaster = new Raycaster()
  readonly #scratch = new Matrix4()

  #target = new Vector3()
  #flight: { readonly from: CameraPose; readonly to: CameraPose; elapsed: number; readonly seconds: number } | null = null
  #followedId: string | null = null
  #followedAt: Vector3 | null = null
  #clock = 0
  #movedByScene = false
  #groundHeight = 0

  #obstacles: Mesh[] = []
  #obstacleMaterials: MeshLambertMaterial[] = []
  /** The place as it was drawn: its bounds, what stands in it and its cast, in a string that changes when any of them does. */
  #placeDrawn = ""
  #pickables: Object3D[] = []
  #slots = new Map<string, InstanceSlot>()
  /** The nodes each instanced solid draws, in the order its instances hold them. */
  #nodesOfMesh = new Map<InstancedMesh, SceneNodeOfScene[]>()
  #masts: Group[] = []
  #markers: SceneMarker[] = []
  #labels: { readonly id: string; readonly sprite: Sprite }[] = []
  #links: LineSegments | null = null
  #linkDots: Points | null = null
  #activeLinks: { readonly from: Vector3; readonly to: Vector3 }[] = []
  #pulses: DrawnPulse[] = []
  /** The rays drawn, by the two nodes each joins. */
  #rays = new Map<string, Line>()
  #highlighted: readonly string[] = []
  #selectionRing: Mesh | null = null
  #occlusionRing: Mesh | null = null

  constructor(twin: TwinScene, colours: TwinSceneColours = NEUTRAL_SCENE_COLOURS) {
    this.#colours = colours
    this.scene.background = new Color(colours.ground)
    const sun = new DirectionalLight(0xffffff, 1.4)
    sun.position.set(1, 2, 1)
    this.scene.add(new HemisphereLight(0xffffff, 0x737373, 1.6), sun)
    this.scene.add(this.#place, this.#effects, this.#selection)
    this.setPose(poseForPreset("overview", twin.bounds))
    this.#build(twin)
    this.update(twin, null)
  }

  // -- the camera ------------------------------------------------------------------------

  /** Where the camera stands and what it looks at. */
  pose(): CameraPose {
    return { position: venueOf(this.camera.position), target: venueOf(this.#target) }
  }

  /** Puts the camera at a view at once. */
  setPose(pose: CameraPose): void {
    this.#flight = null
    this.#followedAt = null
    this.#look(worldOf(pose.position), worldOf(pose.target))
  }

  /** Starts a flight from the view the camera is in to another; {@link advance} carries it there. */
  flyTo(pose: CameraPose, seconds: number = FLIGHT_SECONDS): void {
    this.#flight = { from: this.pose(), to: pose, elapsed: 0, seconds }
  }

  /** Flies to one of the named views of the place; the follow view keeps a node where the camera looks. */
  flyToPreset(preset: CameraPresetId, twin: TwinScene, followedId: string | null = null): void {
    const followed = twin.nodes.find((node) => node.id === followedId) ?? null
    this.#followedId = preset === "follow" ? followedId : null
    this.#followedAt = null
    this.flyTo(poseForPreset(preset, twin.bounds, followed?.position ?? null))
  }

  /** Keeps a node where the camera looks as it moves, from the view the camera is in; null follows none. */
  follow(nodeId: string | null, twin: TwinScene): void {
    this.#followedId = nodeId
    this.#followedAt = null
    const node = twin.nodes.find((candidate) => candidate.id === nodeId)
    if (node !== undefined) {
      // The camera keeps its distance and its height; only the point it looks at moves.
      const offset = this.camera.position.clone().sub(this.#target)
      const at = worldOf(node.position)
      this.#look(at.clone().add(offset), at)
      this.#followedAt = at.clone()
    }
  }

  /** The node the camera follows, or null. */
  followedNodeId(): string | null {
    return this.#followedId
  }

  /** Carries a flight and the animations on by the time that passed; says whether a flight is still going. */
  advance(seconds: number): boolean {
    this.#clock += seconds
    const flight = this.#flight
    if (flight !== null) {
      flight.elapsed += seconds
      const pose = interpolatePose(flight.from, flight.to, flight.elapsed / flight.seconds)
      this.#look(worldOf(pose.position), worldOf(pose.target))
      if (flight.elapsed >= flight.seconds) {
        this.#flight = null
      }
    }
    this.#spreadPulses(seconds)
    this.#runDotsAlongLinks()
    return this.#flight !== null
  }

  /**
   * Whether the scene moved the camera itself since this was last asked — a flight, a followed
   * node, a view it was put in. A control a person uses to move the camera keeps to the scene
   * when it has, and is kept to when it has not.
   */
  takeCameraMoved(): boolean {
    const moved = this.#movedByScene
    this.#movedByScene = false
    return moved
  }

  /** The point the camera looks at, in the scene's own axes. */
  targetWorld(): Vector3 {
    return this.#target.clone()
  }

  /** Takes up the view a control of the camera put it in, without moving the camera. */
  adoptCamera(position: Vector3, target: Vector3): void {
    this.#flight = null
    this.#followedAt = null
    this.camera.position.copy(position)
    this.#target.copy(target)
    this.camera.lookAt(target)
    this.camera.updateMatrixWorld()
    this.#movedByScene = false
  }

  /** Brings the camera nearer to what it looks at, or further from it, without moving the point it looks at. */
  zoomBy(factor: number): void {
    if (!(factor > 0)) {
      return
    }
    const offset = this.camera.position.clone().sub(this.#target).divideScalar(factor)
    this.#look(this.#target.clone().add(offset), this.#target)
  }

  /** The point of the ground a pixel of the viewport shows, in the venue's metres; null where the pixel shows only the sky. */
  groundPointAt(pixelX: number, pixelY: number, width: number, height: number): Vec3 | null {
    this.#raycaster.setFromCamera(this.#through(pixelX, pixelY, width, height), this.camera)
    const hit = this.#raycaster.ray.intersectPlane(new Plane(new Vector3(0, 1, 0), -this.#groundHeight), new Vector3())
    return hit === null ? null : venueOf(hit)
  }

  /** Fits the camera to the room the viewport has: its field of view keeps its height and follows the room's width. */
  resize(width: number, height: number): void {
    this.camera.aspect = width > 0 && height > 0 ? width / height : 16 / 9
    this.camera.updateProjectionMatrix()
  }

  #look(from: Vector3, target: Vector3): void {
    this.camera.position.copy(from)
    this.#target.copy(target)
    this.camera.lookAt(target)
    this.camera.updateMatrixWorld()
    this.#movedByScene = true
  }

  // -- asking the scene ------------------------------------------------------------------

  /** The node or body at one pixel of the viewport, by a ray cast from the camera through it; null where there is none. */
  pick(pixelX: number, pixelY: number, width: number, height: number): string | null {
    this.#raycaster.setFromCamera(this.#through(pixelX, pixelY, width, height), this.camera)
    this.#raycaster.far = Infinity
    const hit = this.#raycaster.intersectObjects(this.#pickables, false)[0]
    if (hit === undefined) {
      return null
    }
    // An instanced solid is picked as one of its instances: which one is the hit's own answer.
    if (hit.object instanceof InstancedMesh) {
      return this.#nodesOfMesh.get(hit.object)?.[hit.instanceId ?? -1]?.id ?? null
    }
    return idOf(hit.object) ?? null
  }

  /** The direction from the camera through one pixel of the viewport, as a renderer's own picking takes it. */
  #through(pixelX: number, pixelY: number, width: number, height: number): Vector2 {
    return new Vector2((pixelX / width) * 2 - 1, -(pixelY / height) * 2 + 1)
  }

  /** The marks a body of the place hides from the camera: a ray from the camera to the mark meets the body first. */
  hiddenMarkerIds(markers: readonly SceneMarker[]): string[] {
    const hidden: string[] = []
    for (const marker of markers) {
      const towards = worldOf(marker.position).sub(this.camera.position)
      const distance = towards.length()
      if (distance === 0) {
        continue
      }
      this.#raycaster.set(this.camera.position, towards.normalize())
      this.#raycaster.far = distance - 0.05
      if (this.#raycaster.intersectObjects(this.#obstacles, false).length > 0) {
        hidden.push(marker.id)
      }
    }
    return hidden
  }

  /** The ids of the place's bodies, in the venue's order. */
  obstacleIds(): string[] {
    return this.#obstacles.map(idOf).filter((id): id is string => id !== undefined)
  }

  /** The ids of every node drawn: the terminals in the order their solids hold them, then the stations. */
  nodeIds(): string[] {
    return [
      ...[...this.#nodesOfMesh.values()].flat().map((node) => node.id),
      ...this.#masts.map(idOf).filter((id): id is string => id !== undefined),
    ]
  }

  /** The bodies a drawn ray passes through, which the scene highlights. */
  highlightedObstacleIds(): readonly string[] {
    return this.#highlighted
  }

  /** How many rays are drawn. */
  rayCount(): number {
    return this.#rays.size
  }

  /** The rays drawn, with where each starts and ends in the venue's metres. */
  propagationRays(): { readonly fromId: string; readonly toId: string; readonly from: Vec3; readonly to: Vec3 }[] {
    return [...this.#rays].map(([key, line]) => {
      const ends = line.geometry.attributes["position"] as BufferAttribute
      const [fromId = "", toId = ""] = key.split(">")
      return {
        fromId,
        toId,
        from: venueOf(new Vector3().fromBufferAttribute(ends, 0)),
        to: venueOf(new Vector3().fromBufferAttribute(ends, 1)),
      }
    })
  }

  /** The terminals that handed over in this window, each with a ring spreading from it. */
  handoverPulseIds(): string[] {
    return this.#pulses.map((pulse) => pulse.nodeId)
  }

  /** The marks that may be captioned — the stations — and where they stand. */
  markers(): readonly SceneMarker[] {
    return this.#markers
  }

  /** The marks a body hides, as the camera stands now. */
  hiddenMarkerIdsNow(): string[] {
    return this.hiddenMarkerIds(this.#markers)
  }

  // -- keeping up with the window --------------------------------------------------------

  /** Draws the scene as a window of the run shows it, with the selected node ringed. */
  update(twin: TwinScene, selectedNodeId: string | null = null): void {
    if (this.#placeDrawn !== placeSignature(twin)) {
      this.#clearPlace()
      this.#build(twin)
    }
    const drawnAt = new Map<string, Vector3>()
    for (const node of twin.nodes) {
      drawnAt.set(node.id, worldOf(node.position))
    }
    for (const node of twin.nodes) {
      const at = drawnAt.get(node.id)
      if (at === undefined) {
        continue
      }
      const slot = this.#slots.get(node.id)
      if (slot !== undefined) {
        this.#scratch.identity().setPosition(at)
        slot.mesh.setMatrixAt(slot.index, this.#scratch)
        // A node that is off is drawn in the colour of the ground's grid: pale, and still there.
        slot.mesh.setColorAt(slot.index, new Color(node.online ? this.#colourOf(node) : this.#colours.grid))
      }
      const mast = this.#masts.find((group) => idOf(group) === node.id)
      if (mast !== undefined) {
        mast.position.copy(at)
        mast.traverse((part) => {
          if (part instanceof Mesh) {
            ;(part.material as MeshLambertMaterial).opacity = node.online ? 1 : 0.35
          }
        })
      }
    }
    for (const mesh of this.#instancedMeshes()) {
      mesh.instanceMatrix.needsUpdate = true
      if (mesh.instanceColor !== null) {
        mesh.instanceColor.needsUpdate = true
      }
      mesh.computeBoundingSphere()
    }
    this.#markers = twin.nodes
      .filter((node) => node.kind === "station")
      .map((node) => ({ id: node.id, position: [node.position[0], node.position[1], node.position[2] + MARKER_HEIGHT_M] }))
    for (const label of this.#labels) {
      const marker = this.#markers.find((candidate) => candidate.id === label.id)
      label.sprite.visible = marker !== undefined
      if (marker !== undefined) {
        label.sprite.position.copy(worldOf(marker.position))
      }
    }
    this.#drawLinks(twin, drawnAt)
    this.#drawRays(twin, drawnAt)
    this.#beginPulses(twin, drawnAt)
    this.#ringSelection(twin, drawnAt, selectedNodeId)
    this.#keepFollowing(drawnAt)
    // The scene is asked about before a renderer draws it: where everything stands is settled here.
    this.scene.updateMatrixWorld(true)
  }

  /** Hides the captions of the marks that a body stands in front of, and shows the rest. */
  syncMarkerVisibility(): void {
    const hidden = new Set(this.hiddenMarkerIds(this.#markers))
    for (const label of this.#labels) {
      label.sprite.visible = !hidden.has(label.id)
    }
  }

  /** Disposes of everything the scene holds, so that nothing is left for a renderer to keep. */
  dispose(): void {
    this.scene.traverse(disposeOf)
    this.scene.clear()
    this.#forgetThePlace()
  }

  // -- building the place ------------------------------------------------------------------

  #colourOf(node: SceneNodeOfScene): string {
    const byKind: Readonly<Record<SceneNodeOfScene["kind"], string>> = {
      station: this.#colours.station,
      terminal: this.#colours.terminal,
      monitor: this.#colours.monitor,
      jammer: this.#colours.jammer,
    }
    return byKind[node.kind]
  }

  #instancedMeshes(): InstancedMesh[] {
    return [...new Set([...this.#slots.values()].map((slot) => slot.mesh))]
  }

  #forgetThePlace(): void {
    this.#obstacles = []
    this.#obstacleMaterials = []
    this.#placeDrawn = ""
    this.#pickables = []
    this.#slots.clear()
    this.#nodesOfMesh.clear()
    this.#masts = []
    this.#markers = []
    this.#labels = []
    this.#links = null
    this.#linkDots = null
    this.#activeLinks = []
    this.#pulses = []
    this.#rays.clear()
    this.#highlighted = []
    this.#selectionRing = null
    this.#occlusionRing = null
    this.#followedAt = null
  }

  #clearPlace(): void {
    for (const group of [this.#place, this.#effects, this.#selection]) {
      group.traverse(disposeOf)
      group.clear()
    }
    this.#forgetThePlace()
  }

  #build(twin: TwinScene): void {
    this.#placeDrawn = placeSignature(twin)
    this.#groundHeight = twin.bounds.minZ
    const { minX, maxX, minY, maxY } = twin.bounds
    const width = Math.max(maxX - minX, 1)
    const depth = Math.max(maxY - minY, 1)
    const centre = worldOf([(minX + maxX) / 2, (minY + maxY) / 2, 0])

    const ground = new Mesh(new PlaneGeometry(width, depth), new MeshLambertMaterial({ color: this.#colours.ground }))
    ground.rotation.x = -Math.PI / 2
    ground.position.copy(centre)
    this.#place.add(ground)

    // A grid on the ground, so that the place is measured here as the plan measures it.
    const step = GRID_STEPS.find((candidate) => Math.min(width, depth) / candidate <= 9) ?? 5000
    const grid: Vector3[] = []
    for (let x = Math.ceil(minX / step) * step; x <= maxX; x += step) {
      grid.push(worldOf([x, minY, 0.01]), worldOf([x, maxY, 0.01]))
    }
    for (let y = Math.ceil(minY / step) * step; y <= maxY; y += step) {
      grid.push(worldOf([minX, y, 0.01]), worldOf([maxX, y, 0.01]))
    }
    this.#place.add(new LineSegments(new BufferGeometry().setFromPoints(grid), new LineBasicMaterial({ color: this.#colours.grid })))

    this.#place.add(this.#buildScenery(twin))

    for (const obstacle of twin.obstacles) {
      const geometry = obstacleGeometry(obstacle)
      // A body is drawn translucent: what stands behind it can still be made out.
      const material = new MeshLambertMaterial({ color: this.#colours.obstacle, transparent: true, opacity: 0.5 })
      const mesh = new Mesh(geometry, material)
      mesh.userData["twinId"] = obstacle.id
      mesh.position.copy(worldOf(obstacle.position))
      if (obstacle.shape !== "polygon") {
        mesh.rotation.y = (obstacle.yawDeg * Math.PI) / 180
      }
      if (obstacle.siteLocked) {
        mesh.add(new LineSegments(new EdgesGeometry(geometry), new LineBasicMaterial({ color: this.#colours.outline })))
      }
      this.#place.add(mesh)
      this.#obstacles.push(mesh)
      this.#obstacleMaterials.push(material)
      this.#pickables.push(mesh)
    }

    // The nodes: terminals as instances of one solid per shape, stations as a mast each.
    const byShape = new Map<ShapeGlyph, SceneNodeOfScene[]>()
    for (const node of twin.nodes) {
      if (node.kind !== "station") {
        const glyph = glyphOf(node) as ShapeGlyph
        byShape.set(glyph, [...(byShape.get(glyph) ?? []), node])
      }
    }
    for (const glyph of SHAPE_GLYPHS) {
      const nodes = byShape.get(glyph) ?? []
      const mesh = new InstancedMesh(geometryOf(glyph), new MeshLambertMaterial({ color: "#ffffff" }), nodes.length)
      this.#nodesOfMesh.set(mesh, nodes)
      nodes.forEach((node, index) => {
        this.#slots.set(node.id, { mesh, index })
        this.#scratch.identity().setPosition(worldOf(node.position))
        mesh.setMatrixAt(index, this.#scratch)
        mesh.setColorAt(index, new Color(this.#colourOf(node)))
      })
      mesh.instanceMatrix.needsUpdate = true
      this.#place.add(mesh)
      this.#pickables.push(mesh)
    }
    for (const node of twin.nodes.filter((candidate) => candidate.kind === "station")) {
      const mast = new Group()
      const material = new MeshLambertMaterial({ color: this.#colours.station, transparent: true })
      const pole = new Mesh(new CylinderGeometry(0.12, 0.16, 2.4, 8), material)
      pole.position.y = 1.2
      const head = new Mesh(new ConeGeometry(0.5, 0.6, 6), material)
      head.position.y = 2.7
      mast.add(pole, head)
      mast.traverse((part) => {
        part.userData["twinId"] = node.id
      })
      this.#place.add(mast)
      this.#masts.push(mast)
      this.#pickables.push(...mast.children)
      const sprite = labelSprite(node.id, this.#colours.label)
      this.#place.add(sprite)
      this.#labels.push({ id: node.id, sprite })
    }

    const ringGeometry = new RingGeometry(0.8, 1, 32)
    this.#selectionRing = flat(new Mesh(ringGeometry, new MeshBasicMaterial({ color: this.#colours.outline, transparent: true, opacity: 0.9, side: DoubleSide })))
    this.#occlusionRing = flat(new Mesh(ringGeometry, new MeshBasicMaterial({ color: this.#colours.highlight, transparent: true, opacity: 0.9, side: DoubleSide })))
    this.#selection.add(this.#selectionRing, this.#occlusionRing)
  }

  #buildScenery(twin: TwinScene): Group {
    const group = new Group()
    for (const item of twin.scenery) {
      if (item.kind === "tree") {
        const canopyRadius = Math.max(item.size[0] / 2, 0.5)
        const trunk = new Mesh(new CylinderGeometry(0.1, 0.14, 1, 6), new MeshLambertMaterial({ color: this.#colours.obstacle }))
        trunk.position.copy(worldOf(item.position)).setY(0.5)
        const canopy = new Mesh(new SphereGeometry(canopyRadius, 10, 8), new MeshLambertMaterial({ color: this.#colours.terminal }))
        canopy.position.copy(worldOf(item.position)).setY(canopyRadius + 1)
        group.add(trunk, canopy)
      } else if (item.kind === "green") {
        const lawn = new Mesh(
          new PlaneGeometry(Math.max(item.size[0], 0.1), Math.max(item.size[1], 0.1)),
          new MeshLambertMaterial({ color: this.#colours.terminal, transparent: true, opacity: 0.25 }),
        )
        lawn.rotation.x = -Math.PI / 2
        lawn.position.copy(worldOf(item.position)).setY(0.02)
        group.add(lawn)
      } else if (item.points.length >= 2) {
        const points = item.points.map(([x, y]) => worldOf([x, y, 0.03]))
        group.add(new Line(new BufferGeometry().setFromPoints(points), new LineBasicMaterial({ color: this.#colours.link })))
      }
    }
    return group
  }

  #drawLinks(twin: TwinScene, drawnAt: Map<string, Vector3>): void {
    const lineCount = twin.accessLines.length
    if (this.#links === null || this.#linkDots === null) {
      const lines = new LineSegments(new BufferGeometry(), new LineBasicMaterial({ color: this.#colours.link, transparent: true, opacity: 0.45 }))
      const dots = new Points(new BufferGeometry(), new PointsMaterial({ color: this.#colours.link, size: 5, sizeAttenuation: false }))
      lines.frustumCulled = false
      dots.frustumCulled = false
      this.#place.add(lines, dots)
      this.#links = lines
      this.#linkDots = dots
    }
    this.#links.geometry.setAttribute("position", new BufferAttribute(new Float32Array(Math.max(lineCount, 1) * 6), 3))
    const positions = this.#links.geometry.attributes["position"] as BufferAttribute
    this.#activeLinks = []
    twin.accessLines.forEach((line, index) => {
      const from = drawnAt.get(line.terminalId)
      const to = drawnAt.get(line.stationId)
      if (from === undefined || to === undefined) {
        return
      }
      positions.setXYZ(index * 2, from.x, from.y, from.z)
      positions.setXYZ(index * 2 + 1, to.x, to.y, to.z)
      if (line.active) {
        this.#activeLinks.push({ from, to })
      }
    })
    positions.needsUpdate = true
    this.#links.geometry.setDrawRange(0, lineCount * 2)
    this.#linkDots.geometry.setAttribute("position", new BufferAttribute(new Float32Array(Math.max(this.#activeLinks.length, 1) * 3), 3))
  }

  #runDotsAlongLinks(): void {
    const positions = this.#linkDots?.geometry.attributes["position"] as BufferAttribute | undefined
    if (positions === undefined) {
      return
    }
    this.#activeLinks.forEach((link, index) => {
      // Each pulse sets off a moment after the one before it, and runs the line again and again.
      const along = (this.#clock / LINK_PULSE_SECONDS + index * 0.37) % 1
      const at = link.from.clone().lerp(link.to, along)
      positions.setXYZ(index, at.x, at.y, at.z)
    })
    positions.needsUpdate = true
    this.#linkDots?.geometry.setDrawRange(0, this.#activeLinks.length)
  }

  #drawRays(twin: TwinScene, drawnAt: Map<string, Vector3>): void {
    // A ray is told by the two nodes it joins. It is the same ray from one window to the next,
    // but its ends move as they do: each window sets them again, whatever joined before.
    const wanted = new Set(twin.propagationRays.map((ray) => `${ray.fromId}>${ray.toId}`))
    for (const [key, line] of this.#rays) {
      if (!wanted.has(key)) {
        this.#effects.remove(line)
        disposeOf(line)
        this.#rays.delete(key)
      }
    }
    for (const ray of twin.propagationRays) {
      const from = drawnAt.get(ray.fromId)
      const to = drawnAt.get(ray.toId)
      if (from === undefined || to === undefined) {
        continue
      }
      const key = `${ray.fromId}>${ray.toId}`
      let line = this.#rays.get(key)
      if (line === undefined) {
        line = new Line(
          new BufferGeometry().setFromPoints([from, to]),
          new LineDashedMaterial({ color: this.#colours.ray, dashSize: 1, gapSize: 0.6 }),
        )
        this.#effects.add(line)
        this.#rays.set(key, line)
      } else {
        const ends = line.geometry.attributes["position"] as BufferAttribute
        ends.setXYZ(0, from.x, from.y, from.z)
        ends.setXYZ(1, to.x, to.y, to.z)
        ends.needsUpdate = true
        line.geometry.computeBoundingSphere()
      }
      // The dashes are spaced along the ray, so they are laid out again for its new length.
      line.computeLineDistances()
    }
    // The bodies the ray passes through are drawn in the colour of what blocks the way. This is
    // read from the window every time: a terminal that moves is behind another building.
    this.#highlighted = twin.highlightedObstacleIds
    this.#obstacles.forEach((mesh, index) => {
      const material = this.#obstacleMaterials[index]
      if (material === undefined) {
        return
      }
      const highlighted = this.#highlighted.includes(idOf(mesh) ?? "")
      material.color.set(highlighted ? this.#colours.highlight : this.#colours.obstacle)
      material.opacity = highlighted ? 0.85 : 0.5
    })
  }

  #beginPulses(twin: TwinScene, drawnAt: Map<string, Vector3>): void {
    for (const handover of twin.handoverPulses) {
      const at = drawnAt.get(handover.nodeId)
      if (at === undefined || this.#pulses.some((pulse) => pulse.nodeId === handover.nodeId)) {
        continue
      }
      const mesh = flat(
        new Mesh(new RingGeometry(0.8, 1, 32), new MeshBasicMaterial({ color: this.#colours.pulse, transparent: true, side: DoubleSide })),
      )
      mesh.position.copy(at).setY(0.08)
      this.#effects.add(mesh)
      this.#pulses.push({ nodeId: handover.nodeId, mesh, age: 0 })
    }
  }

  #spreadPulses(seconds: number): void {
    for (const pulse of this.#pulses) {
      pulse.age += seconds
      const along = pulse.age / HANDOVER_RING_SECONDS
      pulse.mesh.scale.setScalar(1 + along * 5)
      ;(pulse.mesh.material as MeshBasicMaterial).opacity = Math.max(0, 0.9 * (1 - along))
    }
    for (const pulse of this.#pulses.filter((candidate) => candidate.age >= HANDOVER_RING_SECONDS)) {
      this.#effects.remove(pulse.mesh)
      disposeOf(pulse.mesh)
    }
    this.#pulses = this.#pulses.filter((pulse) => pulse.age < HANDOVER_RING_SECONDS)
  }

  #ringSelection(twin: TwinScene, drawnAt: Map<string, Vector3>, selectedNodeId: string | null): void {
    const selected = twin.nodes.find((node) => node.id === selectedNodeId) ?? null
    const at = selected === null ? undefined : drawnAt.get(selected.id)
    const place = (ring: Mesh | null, radius: number): void => {
      if (ring === null) {
        return
      }
      ring.visible = at !== undefined
      if (at !== undefined) {
        ring.position.copy(at).setY(0.06)
        ring.scale.setScalar(radius)
      }
    }
    place(this.#selectionRing, 1.8)
    place(this.#occlusionRing, 2.6)
    if (this.#occlusionRing !== null) {
      // A dashed look is kept for the plan; here a node behind a building wears a second, wider ring.
      this.#occlusionRing.visible = at !== undefined && selected?.occluded === true
    }
  }

  #keepFollowing(drawnAt: Map<string, Vector3>): void {
    if (this.#followedId === null) {
      return
    }
    const now = drawnAt.get(this.#followedId)
    if (now === undefined) {
      return
    }
    if (this.#followedAt === null) {
      // The node's place was not known from the window before: it is known from this one on.
      this.#followedAt = now.clone()
      return
    }
    const moved = now.clone().sub(this.#followedAt)
    if (moved.lengthSq() > 0) {
      // The camera moves as the node does, so that it keeps its distance and its angle on the node.
      this.#followedAt = now.clone()
      this.#look(this.camera.position.add(moved), this.#target.add(moved))
    }
  }
}

/** A node as the scene being drawn lists it. */
type SceneNodeOfScene = TwinScene["nodes"][number]
