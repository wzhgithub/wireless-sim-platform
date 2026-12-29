/**
 * The scene of a window of a run as Three.js holds it, and the camera that looks at it (features
 * 7–10 and 13–18, 21): the place — its ground painted from the venue's own scenery, its
 * buildings solid with facades, its trees, the sky, the sun and the distance that fades into the
 * sky — and, over it, every node as a mark that says what it is at any distance, each station on
 * its roof with its panels and a tag that names it, the lines from the terminals to the stations
 * serving them with traffic running along them, the mark of a handover and the mark of a
 * blockage, and a coverage field laid over the ground when a page passes one.
 *
 * The class knows Three.js and nothing of the page: no renderer, no canvas, no pointer. That is
 * what lets it be asked questions where nothing is drawn — which node a pixel of the viewport
 * shows, which marks a body hides, where a flight has got to — and drawn by a canvas where
 * something is. A page moves the camera by posing it ({@link TwinScene3D.setPose}), flying it
 * ({@link TwinScene3D.flyTo}), or following a node ({@link TwinScene3D.follow}), and carries a
 * flight and the animations on by the time that passed ({@link TwinScene3D.advance}).
 *
 * Where the place has many of a thing, the thing is drawn as one: the walls of every building of
 * one look as one drawing, the roofs as one, the trees as two, and the marks of the nodes as a
 * dozen. So the park of the reference — 312 buildings, 1,474 trees and 200 terminals — costs
 * what a handful of objects do.
 */

import {
  BoxGeometry,
  CanvasTexture,
  Color,
  CylinderGeometry,
  DataTexture,
  DoubleSide,
  EdgesGeometry,
  Group,
  IcosahedronGeometry,
  InstancedMesh,
  Line,
  LineBasicMaterial,
  LineSegments,
  Matrix4,
  Mesh,
  MeshBasicMaterial,
  MeshLambertMaterial,
  NearestFilter,
  PerspectiveCamera,
  Plane,
  PlaneGeometry,
  Quaternion,
  Raycaster,
  RepeatWrapping,
  RingGeometry,
  SRGBColorSpace,
  Scene,
  Vector2,
  Vector3,
} from "three"
import type { Object3D, Texture ,
  BufferAttribute,
  BufferGeometry} from "three"
import { Line2 } from "three/examples/jsm/lines/Line2.js"
import { LineMaterial } from "three/examples/jsm/lines/LineMaterial.js"
import { LineSegments2 } from "three/examples/jsm/lines/LineSegments2.js"
import { LineSegmentsGeometry } from "three/examples/jsm/lines/LineSegmentsGeometry.js"
import { LineGeometry } from "three/examples/jsm/lines/LineGeometry.js"
import type { ChartTheme } from "../../ui/chartTheme"
import type { Vec3 } from "../api/types"
import type { CameraPresetId } from "../shared/cameraPresets"
import { glyphOf, nodeColour, stationOrderOf, trafficDotCount } from "../shared/nodeGlyphs"
import type { NodeGlyphShape } from "../shared/nodeGlyphs"
import type { SceneNode, SceneObstacle, TwinScene } from "../shared/twinScene"
import { venueOf, worldOf } from "./axes"
import { BodyLayer, bodyKindOf, DRONE_FLIGHT_M } from "./bodies"
import type { BodyEntry, BodyKind } from "./bodies"
import { bodyUnder, firstBoxHit } from "./buildingHit"
import { buildBuildings, placementOf, polygonBody } from "./buildings"
import type { BuiltBuildings } from "./buildings"
import { chaseStanceFor, clampTarget, FLIGHT_SECONDS, followPose, interpolatePose, landmarksOf, poseForView, reachOf, trailingPose, trailingStanceOf } from "./cameraRig"
import type { CameraPose, CameraView, SceneLandmarks, TrailingStance } from "./cameraRig"
import { coverageColourOf, coverageLegendOf, sharesOf } from "./coverageOverlay"
import type { CoverageOverlaySpec, LegendTick } from "./coverageOverlay"
import { facadeStyleOf, hashOf, paintFacade, paintRoof } from "./facades"
import type { FacadeStyle } from "./facades"
import { greenFeatureOf, groundRegionOf, groundTextureSize, paintGround } from "./groundTexture"
import { MARK_PX, MarkLayer, TAG_HEIGHT_PX, TagLayer, TrafficLayer, paintDot, paintMarkFill, paintMarkOutline, paintTag } from "./marks"
import type { TagRect } from "./marks"
import type { ShapeGlyph, TagEntry, TagLook } from "./marks"
import { PLACE_COLOURS } from "./placeColours"
import { SkyAndLight, sunDirectionWorld } from "./sky"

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
  /** The theme the colours come from, for whatever else the scene asks of it. */
  readonly theme: ChartTheme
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
  theme: {
    dark: false,
    surface: "#ffffff",
    text: "#333333",
    mutedText: "#777777",
    grid: "#cccccc",
    tooltipBackground: "#ffffff",
    tooltipBorder: "#333333",
    palette: ["#555555", "#777777", "#999999", "#aaaaaa", "#bbbbbb", "#cccccc"],
    primary: "#555555",
    error: "#555555",
    errorText: "#ffffff",
    success: "#777777",
    successText: "#ffffff",
    pending: "#999999",
  },
}

/** The scene's colours from the chart theme: a blocked way is drawn in the colour of what went wrong, and each station takes its colour from the palette. */
export function sceneColoursOf(theme: ChartTheme): TwinSceneColours {
  return {
    ground: theme.surface,
    grid: theme.grid,
    obstacle: theme.text,
    highlight: theme.error,
    outline: theme.text,
    station: theme.palette[0],
    terminal: theme.palette[1],
    monitor: theme.palette[5],
    jammer: theme.error,
    link: theme.primary,
    ray: theme.error,
    pulse: theme.palette[3],
    label: theme.text,
    theme,
  }
}

/** A mark that may be captioned, and where it stands, in the venue's metres. */
export interface SceneMarker {
  readonly id: string
  readonly position: Vec3
}

/** The parts a station is drawn with, as {@link TwinScene3D.stationParts} names them. */
export type StationPart = "mast" | "panels" | "tag"

/** What the scene draws for a terminal that handed over in the window being shown. */
export interface HandoverMark {
  readonly nodeId: string
  readonly fromId: string | null
  readonly toId: string
  /** The words its tag says. */
  readonly label: string
}

/** What the scene draws for a selected terminal whose way is blocked. */
export interface BlockageMark {
  readonly nodeId: string
  readonly blockingObstacleIds: readonly string[]
  /** The words its tag says. */
  readonly label: string
}

/** A line as the scene draws it. */
export interface DrawnAccessLine {
  readonly terminalId: string
  readonly stationId: string
  /** The station's colour, as the page writes it. */
  readonly colour: string
  /** The dots of traffic on it, and the way they run. */
  readonly dots: number
  readonly direction: "uplink" | "downlink"
  /** Whether the line is drawn bright: its station or its terminal is the one chosen on the page. */
  readonly emphasised: boolean
}

/** The legend of a coverage field as the scene hands it to a page. */
export interface CoverageLegend {
  readonly name: string
  readonly ticks: readonly LegendTick[]
  /** Who computed the field, as the page said; empty where it did not say. */
  readonly source: string
}

/** How long the ring of a handover takes to spread and fade, in seconds. */
export const HANDOVER_RING_SECONDS = 1.4

/** How near the point the camera looks at a node is drawn with a body under its mark, in metres. */
export const BODY_RANGE_M = 120

/**
 * How far a node must have moved for the move to say which way it is going, in metres. The move
 * is measured from where the node stood when it last showed which way it was going — and not
 * from where it stood in the window before — so that the short steps a walker is drawn in, sixty
 * or more to the second, add up to one move. A node that only trembles by less than this, this
 * way and that, never gets that far from that place: it keeps the way it last went, or faces
 * north, and a camera behind it is not sent swinging round.
 */
const HEADING_LEAST_M = 0.05

/**
 * How quickly the follow view swings in behind a node that has turned: the share of what is left
 * of the swing that is covered each second, so that most of a turn is made in half a second and
 * the camera is still within two. It is the same share of what remains each frame, so the swing
 * starts at once, slows as it comes to its place, and never goes past it.
 */
const SWING_PER_S = 4

/** A swing is over when the camera is this near its place behind the node: a twentieth of a degree round, and five millimetres. */
const SWING_SETTLED_DEG = 0.05
const SWING_SETTLED_M = 0.005

/** How much of the way from where a swing began must be covered before the camera is taken to have left it: all but a ten-thousandth. */
const SWING_BLENDED = 1 - 1e-4

/** The measures of a stance, changing as the camera swings from one to another. */
type SwingStance = { -readonly [Measure in keyof TrailingStance]: TrailingStance[Measure] }

/**
 * A swing of the camera in behind the node it follows. The camera sets off from exactly where it
 * stood when the swing began — which may be off the line through the node, where a flight landed
 * where the node was — and closes the same share of what separates it from its place each frame.
 */
interface CameraSwing {
  /** Where the camera stood, and what it looked at, when the swing began. */
  readonly from: CameraPose
  /** How the camera stands about the node as the swing goes on. */
  readonly stance: SwingStance
  /** How much of the way from where it began to that stance the camera has covered, from 0 up to 1. */
  blended: number
}

/** The shorter of the two ways round a circle from one bearing to another, in degrees: left in the range −180 to 180. */
const shortestTurn = (fromDeg: number, toDeg: number): number => ((toDeg - fromDeg + 540) % 360) - 180

/** Whether a camera on a swing has arrived at the stance it was swinging to: near enough that the last of the way is not to be seen. */
const swungTo = (swing: TrailingStance, goal: TrailingStance): boolean =>
  Math.abs(shortestTurn(swing.bearingDeg, goal.bearingDeg)) < SWING_SETTLED_DEG &&
  Math.abs(swing.behindM - goal.behindM) < SWING_SETTLED_M &&
  Math.abs(swing.overM - goal.overM) < SWING_SETTLED_M &&
  Math.abs(swing.aheadM - goal.aheadM) < SWING_SETTLED_M &&
  Math.abs(swing.liftM - goal.liftM) < SWING_SETTLED_M

/** How long a dot of traffic takes to run along a line, in seconds. */
const LINK_DOT_SECONDS = 1.6

/** How much the wash over a blocking building grows its box, about its centre, so that the wash lies outside the walls. */
const BLOCKAGE_WASH_GROWTH = 1.004

/** How high above a station its tag is anchored, in metres. */
const TAG_LIFT_M = 2.5

/** How many pixels outside its edge a tag still picks what it names: a click that misses the pill by a little. */
const TAG_MARGIN_PX = 4

/** The height a tag's picture is painted at, in pixels of the picture; it is drawn `TAG_HEIGHT_PX` high. */
const TAG_PICTURE_PX = 72

/** A handover's ring as it is drawn, and how old it is. */
interface DrawnPulse {
  readonly nodeId: string
  readonly mesh: Mesh
  age: number
}

/** A line that carries traffic, as its dots are run along it. */
interface ActiveLink {
  readonly from: Vector3
  readonly to: Vector3
  readonly dots: number
  /** The station's colour, as the dots are drawn in it. */
  readonly colour: Color
}

/** One dot of traffic: which line it runs along, and which of the line's dots it is. */
interface RunningDot {
  readonly link: ActiveLink
  readonly ordinal: number
}

/** What the field `twinId` of an object names: the node or the body the object draws. */
const idOf = (object: Object3D): string | undefined => {
  const id: unknown = object.userData["twinId"]
  return typeof id === "string" ? id : undefined
}

/**
 * A canvas to paint a picture on, of the size given, and the painting of it; null where the
 * browser offers no canvas to paint on, or no two-dimensional drawing to paint with.
 */
function paintPicture(width: number, height: number, paint: (drawing: CanvasRenderingContext2D, canvas: HTMLCanvasElement) => void): HTMLCanvasElement | null {
  try {
    const canvas = document.createElement("canvas")
    canvas.width = Math.max(1, Math.round(width))
    canvas.height = Math.max(1, Math.round(height))
    const drawing = canvas.getContext("2d")
    if (drawing === null) {
      return null
    }
    paint(drawing, canvas)
    return canvas
  } catch (error) {
    // No canvas to paint a picture on: the scene draws without it, and says why once.
    console.warn("A picture the scene draws from could not be painted; it is drawn without it.", error)
    return null
  }
}

/** A picture as a texture the scene reads in the page's own colours; repeated along what it is laid on where `repeat` is set. */
function textureOf(canvas: HTMLCanvasElement | null, repeat = true): CanvasTexture | null {
  if (canvas === null) {
    return null
  }
  const texture = new CanvasTexture(canvas)
  texture.colorSpace = SRGBColorSpace
  texture.anisotropy = 4
  if (repeat) {
    texture.wrapS = RepeatWrapping
    texture.wrapT = RepeatWrapping
  }
  return texture
}

/** Disposes of what an object holds: its geometry and its materials. */
function disposeOf(object: Object3D): void {
  if (object instanceof InstancedMesh) {
    // An instanced solid keeps buffers of its own for where and in what colour its instances stand.
    object.dispose()
  }
  if (object instanceof Mesh) {
    object.geometry.dispose()
    for (const material of Array.isArray(object.material) ? object.material : [object.material]) {
      material.map?.dispose()
      material.dispose()
    }
  } else if (object instanceof Line) {
    object.geometry.dispose()
    for (const material of Array.isArray(object.material) ? object.material : [object.material]) {
      material.dispose()
    }
  }
}

/**
 * The strings of the place's lists, kept by the lists themselves, so that a window that hands
 * the same lists back again is not read through a second time.
 */
const signatures = new WeakMap<object, string>()
function signatureOf(value: unknown): string {
  if (typeof value === "object" && value !== null) {
    const known = signatures.get(value)
    if (known !== undefined) {
      return known
    }
    const made = JSON.stringify(value)
    signatures.set(value, made)
    return made
  }
  return JSON.stringify(value)
}

/**
 * What the scene draws of a place, in a string that changes when any of it does: its bounds,
 * what stands in it, what is drawn in it for the eye alone, and which nodes are in it. A run's
 * nodes are often known before the venue it was made in is read, and a venue may change: the
 * scene is drawn again whenever this changes, and only then.
 */
function placeSignature(twin: TwinScene): string {
  return `${signatureOf(twin.bounds)}|${signatureOf(twin.obstacles)}|${signatureOf(twin.scenery)}|${signatureOf(twin.routes ?? [])}|${twin.nodes.map((node) => node.id).join(",")}`
}

/** Where a drawn ray starts and ends, in the venue's metres. */
function rayEnds(line: Line2): { readonly from: Vec3; readonly to: Vec3 } {
  const start = line.geometry.attributes["instanceStart"] as BufferAttribute
  const end = line.geometry.attributes["instanceEnd"] as BufferAttribute
  return {
    from: venueOf(new Vector3().fromBufferAttribute(start, 0)),
    to: venueOf(new Vector3().fromBufferAttribute(end, 0)),
  }
}

/** The place's bounds, as the camera's arithmetic keeps them. */
function boundsOfScene(bounds: TwinScene["bounds"]): { minX: number; maxX: number; minY: number; maxY: number; minZ: number; maxZ: number } {
  return { minX: bounds.minX, maxX: bounds.maxX, minY: bounds.minY, maxY: bounds.maxY, minZ: bounds.minZ, maxZ: bounds.maxZ }
}

/** Lays a ring flat on the ground. */
function flat(mesh: Mesh): Mesh {
  mesh.rotation.x = -Math.PI / 2
  return mesh
}

/** The kinds of thing the ground carries, in the order they are laid, whether it is painted into one picture or drawn as shapes. */
export function groundLayersOf(twin: TwinScene): string[] {
  const kinds = new Set<string>()
  for (const item of twin.scenery) {
    if (item.kind === "tree" || item.kind === "label") {
      continue
    }
    if (item.kind === "road" && item.size[0] > 0) {
      kinds.add("pavement")
    }
    if (item.kind === "green" && greenFeatureOf(item.name) !== "lawn") {
      kinds.add(greenFeatureOf(item.name))
    }
    kinds.add(item.kind)
  }
  if ((twin.routes ?? []).length > 0) {
    kinds.add("route")
  }
  return ["ground", ...kinds]
}

/**
 * The Three.js scene and camera of the twin's 3D viewport.
 */
export class TwinScene3D {
  readonly scene = new Scene()
  // The camera comes no nearer to what it looks at than a metre or two, and starting its depth
  // there keeps the ground and what lies under it apart to the far side of a park.
  readonly camera = new PerspectiveCamera(50, 16 / 9, 1, 60_000)

  readonly #colours: TwinSceneColours
  /** What stands in the place: its ground, its buildings and its trees. */
  readonly #place = new Group()
  /** What is drawn over the place: the marks, the tags, the lines and their traffic. */
  readonly #overlay = new Group()
  /** The rays drawn through what blocks a node's way, and the rings of handovers. */
  readonly #effects = new Group()
  /** The ring under the selected node. */
  readonly #selection = new Group()
  readonly #raycaster = new Raycaster()
  readonly #scratch = new Matrix4()
  readonly #shadowCentre = new Vector3()
  #overlayDirty = true
  #bodiesDirty = true
  #rayMaterialsDirty = true
  #lineMaterialsCache: LineMaterial[] = []
  #lastOverlayW = -1
  #lastOverlayH = -1
  #lastOverlayCamPos = new Vector3(NaN, NaN, NaN)
  #lastOverlayCamQuat = new Quaternion()
  #lastOverlayTarget = new Vector3(NaN, NaN, NaN)

  #target = new Vector3()
  #flight: { readonly from: CameraPose; readonly to: CameraPose; elapsed: number; readonly seconds: number } | null = null
  #followedId: string | null = null
  #followedAt: Vector3 | null = null
  #clock = 0
  #movedByScene = false
  #groundHeight = 0
  #bounds = { minX: 0, maxX: 1, minY: 0, maxY: 1, minZ: 0, maxZ: 1 }
  #landmarks: SceneLandmarks = { street: null, river: null }
  #trafficFlowing = true
  /** The view the camera was last asked for; "free" once a person has moved the camera by hand. */
  #view: CameraView | "free" = "overview"
  #followedPosition: Vec3 | null = null
  /**
   * Whether the camera is to swing in behind the node it follows in the follow view, because the
   * node has a way it is going and the camera is not behind it on that way; {@link TwinScene3D.advance}
   * carries the swing on a little each frame.
   */
  #swingWanted = false
  /** The swing the camera is making in behind the node it follows, while it makes one; null before it begins and after it ends. */
  #swing: CameraSwing | null = null

  #placeDrawn = ""
  /** The bodies a ray can be asked about that are not boxes: polygons, whose shape only their geometry knows. */
  #polygonBodies: Mesh[] = []
  #obstacles: readonly SceneObstacle[] = []
  #built: BuiltBuildings | null = null
  #groundTextured = false
  #groundLayers: readonly string[] = []
  #sky: SkyAndLight | null = null
  #shadowFocus = ""
  #shadowDirty = true
  #marks: MarkLayer | null = null
  #tags: TagLayer | null = null
  #bodies: BodyLayer | null = null
  /**
   * Where each node stood when it last showed which way it was going, or where it was first seen
   * if it has not moved since: the place its next move is measured from.
   */
  #headingFrom = new Map<string, Vec3>()
  #headings = new Map<string, number>()
  /** The bodies the nodes of the window would be given, drawn for those near where the camera stands. */
  #bodyEntries: readonly BodyEntry[] = []
  #traffic: TrafficLayer | null = null
  #nodeAt = new Map<string, Vector3>()
  #nodeColour = new Map<string, string>()
  #glyphs = new Map<string, NodeGlyphShape>()
  #stationOrder: readonly string[] = []
  #masts: Group[] = []
  /** The core gateways' cabinets, each named for the node it stands for. */
  #cores: Group[] = []
  #markers: SceneMarker[] = []
  #tagTexts = new Map<string, string>()
  #tagPictures = new Map<string, { readonly texture: Texture | null; readonly pixels: { readonly width: number; readonly height: number } }>()
  #stationOn = new Map<string, string | null>()
  #lines: DrawnAccessLine[] = []
  /** Every dot of traffic that runs on the lines, each with the line it runs along. */
  #dots: RunningDot[] = []
  #pulses: DrawnPulse[] = []
  #handoverMarks: HandoverMark[] = []
  /** The window whose handovers were last rung, as the time it ends at; null where it is not known. */
  #ringedWindow: number | null = null
  /** The terminals whose ring faded in the window being shown, and are not rung again in it. */
  #fadedRings = new Set<string>()
  #blockage: BlockageMark | null = null
  #rays = new Map<string, Line2>()
  #highlighted: readonly string[] = []
  #highlights: Object3D[] = []
  #selectionRing: Mesh | null = null
  #occlusionRing: Mesh | null = null
  #coverage: CoverageOverlaySpec | null = null
  #coverageMesh: Mesh | null = null
  #coverageLegend: CoverageLegend | null = null

  constructor(twin: TwinScene, colours: TwinSceneColours = NEUTRAL_SCENE_COLOURS) {
    this.#colours = colours
    this.#overlay.name = "overlay"
    this.scene.add(this.#place, this.#effects, this.#selection, this.#overlay)
    this.#bounds = boundsOfScene(twin.bounds)
    this.#landmarks = landmarksOf(twin)
    // The opening view is the whole place, and stays the view asked for until another is.
    const opening = poseForView("overview", twin.bounds, null, this.#landmarks)
    this.#look(worldOf(opening.position), worldOf(opening.target))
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
    this.#view = "free"
    this.#endSwing()
    this.#look(worldOf(pose.position), worldOf(clampTarget(this.#bounds, pose.target)))
  }

  /** Starts a flight from the view the camera is in to another; {@link advance} carries it there. */
  flyTo(pose: CameraPose, seconds: number = FLIGHT_SECONDS): void {
    this.#view = "free"
    this.#endSwing()
    this.#flight = { from: this.pose(), to: { position: pose.position, target: clampTarget(this.#bounds, pose.target) }, elapsed: 0, seconds }
  }

  /** Flies to one of the named views of the place; the follow view keeps a node where the camera looks. */
  flyToPreset(preset: CameraPresetId, twin: TwinScene, followedId: string | null = null): void {
    const followed = twin.nodes.find((node) => node.id === followedId) ?? null
    this.#followedId = preset === "follow" ? followedId : null
    this.#followedAt = null
    this.#endSwing()
    this.#landmarks = landmarksOf(twin)
    this.#followedPosition = followed?.position ?? null
    // A node that has already shown which way it is going is followed from behind it on that way,
    // and not from the view that keeps the place's north away from the camera.
    const heading = followed === null ? undefined : this.#headings.get(followed.id)
    const pose =
      preset === "follow" && followed !== null && heading !== undefined ? followPose(followed.position, twin.bounds, heading) : poseForView(preset, twin.bounds, followed?.position ?? null, this.#landmarks)
    this.#flight = { from: this.pose(), to: { position: pose.position, target: clampTarget(this.#bounds, pose.target) }, elapsed: 0, seconds: FLIGHT_SECONDS }
    this.#view = preset
  }

  /** Flies to the close view of one node, to show a person where it is. */
  flyToFocus(node: Vec3, twin: TwinScene): void {
    this.#followedId = null
    this.#endSwing()
    this.#followedPosition = node
    const pose = poseForView("focus", twin.bounds, node, this.#landmarks)
    this.#flight = { from: this.pose(), to: { position: pose.position, target: clampTarget(this.#bounds, pose.target) }, elapsed: 0, seconds: FLIGHT_SECONDS }
    this.#view = "focus"
  }

  /** Keeps a node where the camera looks as it moves, from the view the camera is in; null follows none. */
  follow(nodeId: string | null, twin: TwinScene): void {
    const node = twin.nodes.find((candidate) => candidate.id === nodeId)
    const at = node === undefined ? null : worldOf(node.position)
    const same = nodeId === this.#followedId && node !== undefined
    this.#followedId = nodeId
    if (same && this.#view === "follow" && this.#followedAt !== null && at !== null) {
      // The follow view already has this node: the camera keeps how it stands about it — behind
      // it on the way it is going, where it is going anywhere — and moves only as the node does.
      const moved = at.clone().sub(this.#followedAt)
      if (moved.lengthSq() > 0) {
        this.#look(this.camera.position.clone().add(moved), this.#target.clone().add(moved))
      }
      this.#followedAt = at.clone()
      return
    }
    this.#followedAt = null
    if (!same) {
      this.#endSwing()
    }
    if (node !== undefined && at !== null) {
      // The camera keeps its distance and its height; only the point it looks at moves.
      const offset = this.camera.position.clone().sub(this.#target)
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
    } else {
      this.#carrySwing(seconds)
    }
    this.#spreadPulses(seconds)
    this.#runDotsAlongLinks()
    return this.#flight !== null
  }

  /**
   * Whether anything in the scene is moving of its own accord — a flight, the camera swinging in
   * behind a node it follows, the ring of a handover, the dots of traffic on the lines — so that
   * a canvas knows to draw the next frame. A scene where nothing moves is drawn once and then
   * left alone.
   */
  isAnimating(): boolean {
    return this.#flight !== null || this.#swingWanted || this.#pulses.length > 0 || (this.#trafficFlowing && this.#trafficDotCount() > 0)
  }

  /** Whether a flight, a swing of the follow view or a handover pulse requires full-rate frames (excluding steady traffic dots). */
  hasActiveMotion(): boolean {
    return this.#flight !== null || this.#swingWanted || this.#pulses.length > 0
  }

  /** Whether the dots of traffic run along the lines. A page may still them, as the reference page lets a person switch its lines off. */
  setTrafficFlowing(flowing: boolean): void {
    this.#trafficFlowing = flowing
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

  /** Takes up the view a control of the camera put it in, without moving the camera; the point looked at is kept inside the place. */
  adoptCamera(position: Vector3, target: Vector3): void {
    this.#flight = null
    this.#followedAt = null
    this.#view = "free"
    this.#endSwing()
    const kept = worldOf(clampTarget(this.#bounds, venueOf(target)))
    this.camera.position.copy(position)
    this.#target.copy(kept)
    this.camera.lookAt(kept)
    this.camera.updateMatrixWorld()
    this.#movedByScene = false
  }

  /** Brings the camera nearer to what it looks at, or further from it, without moving the point it looks at, and no nearer or further than its view allows. */
  zoomBy(factor: number): void {
    if (!(factor > 0)) {
      return
    }
    const offset = this.camera.position.clone().sub(this.#target)
    // A zoom is a person's own move: from then on the camera is free, within arm's reach of what
    // it looks at and no further than the whole place twice over.
    this.#view = "free"
    this.#endSwing()
    const reach = reachOf(this.#bounds)
    const distance = Math.min(reach * 3, Math.max(2, offset.length() / factor))
    this.#look(this.#target.clone().add(offset.setLength(distance)), this.#target)
  }

  /** The longer side of the place on the ground, in metres: the measure its views are worked out from. */
  reachMetres(): number {
    return reachOf(this.#bounds)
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

  /** Ends a swing of the camera towards the node it follows, where one is under way or wanted. */
  #endSwing(): void {
    this.#swingWanted = false
    this.#swing = null
  }

  /**
   * Asks for the camera to swing in behind the node it follows, where it does not stand behind
   * it already on the way the node is going. A swing already under way is left to go on, towards
   * the node's new way; where a flight has the camera, the swing waits for the flight to land.
   */
  #swingBehind(node: Vec3, headingDeg: number): void {
    if (this.#swing !== null) {
      return
    }
    if (this.#flight !== null) {
      this.#swingWanted = true
      return
    }
    const where = clampTarget(this.#bounds, node)
    if (!swungTo(trailingStanceOf(this.pose(), where), chaseStanceFor(where, this.#bounds, headingDeg))) {
      this.#swingWanted = true
    }
  }

  /**
   * Carries the swing on by the time that passed, and is still when it has arrived. The camera
   * closes the same share of what is left of the way each frame: of the turn round the node, and
   * of the way from where it stood when the swing began to the line behind the node. It is asked
   * of each frame while a swing is wanted and no flight has the camera; a view a person has taken
   * by hand ends the swing.
   */
  #carrySwing(seconds: number): void {
    const followed = this.#followedId
    const headingDeg = followed === null ? undefined : this.#headings.get(followed)
    const at = this.#followedAt
    if (!this.#swingWanted || this.#view !== "follow" || at === null || headingDeg === undefined) {
      this.#endSwing()
      return
    }
    const where = clampTarget(this.#bounds, venueOf(at))
    const goal = chaseStanceFor(where, this.#bounds, headingDeg)
    const soFar = this.#swing
    if (soFar !== null && soFar.blended >= SWING_BLENDED && swungTo(soFar.stance, goal)) {
      // Arrived: the camera is put exactly in its place, and from then on nothing in it moves.
      this.#endSwing()
      const arrived = trailingPose(where, this.#bounds, goal)
      this.#look(worldOf(arrived.position), worldOf(clampTarget(this.#bounds, arrived.target)))
      return
    }
    const share = 1 - Math.exp(-SWING_PER_S * seconds)
    const stance: SwingStance = soFar?.stance ?? { ...trailingStanceOf(this.pose(), where) }
    stance.bearingDeg += shortestTurn(stance.bearingDeg, goal.bearingDeg) * share
    stance.behindM += (goal.behindM - stance.behindM) * share
    stance.overM += (goal.overM - stance.overM) * share
    stance.aheadM += (goal.aheadM - stance.aheadM) * share
    stance.liftM += (goal.liftM - stance.liftM) * share
    const blended = soFar === null ? 0 : soFar.blended + (1 - soFar.blended) * share
    const from = soFar?.from ?? this.pose()
    const place = trailingPose(where, this.#bounds, stance)
    // The camera is still exactly where it began on the first frame of the swing, and leaves it
    // smoothly from there.
    const pose = blended >= SWING_BLENDED ? place : interpolatePose(from, place, blended)
    this.#swing = { from, stance, blended }
    this.#look(worldOf(pose.position), worldOf(clampTarget(this.#bounds, pose.target)))
  }

  // -- asking the scene ------------------------------------------------------------------

  /**
   * The node or body at one pixel of the viewport. A node is picked by its mark, which is drawn
   * over everything at a size in pixels, and a station by the tag that names it as well; a body
   * is picked by a ray from the camera through the pixel. Null where the pixel shows the sky.
   */
  pick(pixelX: number, pixelY: number, width: number, height: number): string | null {
    const near = this.#nodeNear(pixelX, pixelY, width, height)
    if (near !== null) {
      return near
    }
    this.#raycaster.setFromCamera(this.#through(pixelX, pixelY, width, height), this.camera)
    const hit = this.#raycaster.intersectObjects(this.#polygonBodies, false)[0]
    const far = hit?.distance ?? Infinity
    return firstBoxHit(this.#obstacles, this.camera.position, this.#raycaster.ray.direction, far) ?? (hit === undefined ? null : idOf(hit.object) ?? null)
  }

  /**
   * The node whose mark, or tag, lies at one pixel of the viewport or near it; null where none
   * does. A pixel inside a tag picks the node the tag names before anything else, for the tag
   * is drawn over whatever else is at that pixel; then the nearest mark, or a station's mast top;
   * then a tag a few pixels outside its edge, for a click that misses it by a little.
   */
  #nodeNear(pixelX: number, pixelY: number, width: number, height: number): string | null {
    const tagged = (marginPx: number): string | null => {
      const key = this.#tags?.keyAtPixel(pixelX, pixelY, width, height, marginPx) ?? null
      const id = key === null ? null : nodeIdOfTagKey(key)
      return id !== null && this.#nodeAt.has(id) ? id : null
    }
    const inside = tagged(0)
    if (inside !== null) {
      return inside
    }
    let best: { readonly id: string; readonly distance: number } | null = null
    for (const [id, at] of this.#nodeAt) {
      const [x, y] = this.#pixelOf(at, width, height)
      // A station is picked by the top of its mast, and by its tag, not by the body of the mast;
      // a core gateway is picked as widely, over its cabinet.
      const distance = Math.hypot(x - pixelX, y - pixelY)
      const reach = this.#stationOrder.includes(id) || this.#glyphs.get(id) === "cabinet" ? 16 : 11
      if (distance <= reach && (best === null || distance < best.distance)) {
        best = { id, distance }
      }
    }
    return best?.id ?? tagged(TAG_MARGIN_PX)
  }

  #pixelOf(at: Vector3, width: number, height: number): readonly [number, number] {
    const projected = at.clone().project(this.camera)
    return [((projected.x + 1) / 2) * width, ((1 - projected.y) / 2) * height]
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
      const byPolygon = this.#raycaster.intersectObjects(this.#polygonBodies, false).length > 0
      if (byPolygon || firstBoxHit(this.#obstacles, this.camera.position, this.#raycaster.ray.direction, distance - 0.05) !== null) {
        hidden.push(marker.id)
      }
    }
    return hidden
  }

  /** The ids of the place's bodies, in the venue's order. */
  obstacleIds(): string[] {
    return this.#obstacles.map((obstacle) => obstacle.id)
  }

  /** The ids of every node drawn. */
  nodeIds(): string[] {
    return [...this.#nodeAt.keys()]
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
      const [fromId = "", toId = ""] = key.split(">")
      return { fromId, toId, ...rayEnds(line) }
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

  // -- what the scene draws, for a page or a test to ask -----------------------------------

  /** The colour a node is drawn in, as the page writes it: its station's, for a terminal. */
  nodeColourHex(id: string): string | null {
    return this.#nodeColour.get(id) ?? null
  }

  /** How wide a node's mark is, in pixels of the page, whatever its distance from the camera; null for a station, which is drawn as a mast. */
  markDiameterPx(id: string): number | null {
    const glyph = this.#glyphs.get(id)
    return glyph === undefined || glyph === "mast" ? null : MARK_PX[glyph]
  }

  /** The look a building's walls were given, by the building's id; null where there is no such building. */
  facadeStyleOf(obstacleId: string): FacadeStyle | null {
    return this.#built?.styleOf.get(obstacleId) ?? null
  }

  /** How many drawings the walls of every building take: one for each look they were given. */
  facadeDrawCount(): number {
    return this.#built?.facades.length ?? 0
  }

  /** Whether every wall of every building is drawn solid: nothing shows through a building. */
  buildingsAreSolid(): boolean {
    return (this.#built?.facades ?? []).every((mesh) => {
      const material = mesh.material as MeshLambertMaterial
      return !material.transparent && material.opacity === 1
    })
  }

  /** What the ground of the place carries, in the order it was laid: the kinds of its scenery, and the pavement and the routes where there are any. The shadows of what stands on it are the sun's, cast at run time. */
  groundLayers(): readonly string[] {
    return [...this.#groundLayers]
  }

  /** Whether the ground is one picture painted from the venue's scenery; where no canvas could be painted on, the place is drawn as flat shapes instead, in the same colours. */
  hasGroundTexture(): boolean {
    return this.#groundTextured
  }

  /** The colour the distance fades into, as the page writes it. */
  fogColourHex(): string | null {
    return this.#sky?.horizonHex() ?? null
  }

  /** The colour of the sky straight overhead, as the page writes it. */
  skyZenithHex(): string | null {
    return this.#sky?.zenithHex() ?? null
  }

  /** Whether the sun casts shadows, and whether what stands in the place casts them onto the ground. */
  sunCastsShadows(): boolean {
    return this.#sky?.sun.castShadow ?? false
  }

  /** The body a station's mast stands on — the roof of the building under it — or null where it stands on the ground. */
  stationStandsOn(stationId: string): string | null {
    return this.#stationOn.get(stationId) ?? null
  }

  /** The parts a station is drawn with: its mast, the panels on it, and the tag that names it. */
  stationParts(stationId: string): readonly StationPart[] {
    const mast = this.#masts.find((group) => idOf(group) === stationId)
    if (mast === undefined) {
      return []
    }
    const parts: StationPart[] = ["mast"]
    if ((mast.getObjectByName("panels")?.children.length ?? 0) > 0) {
      parts.push("panels")
    }
    if (this.#tagTexts.has(`station:${stationId}`)) {
      parts.push("tag")
    }
    return parts
  }

  /** The words a station's tag names it by; null where no such station is drawn. */
  stationTagText(stationId: string): string | null {
    return this.#tagTexts.get(`station:${stationId}`) ?? null
  }

  /** The words of the tag drawn over one node — its own, or the mark of a handover — or null where it has none. */
  tagTextOf(nodeId: string): string | null {
    return this.#tagTexts.get(`node:${nodeId}`) ?? this.#tagTexts.get(`handover:${nodeId}`) ?? null
  }

  /** The rectangle of a viewport, in pixels of the page, where the tag over a node is drawn as the camera last saw it; null where the node has no tag in front of the camera. */
  tagRectOf(nodeId: string, width: number, height: number): TagRect | null {
    for (const key of tagKeysOf(nodeId)) {
      const rect = this.#tags?.rectOf(key, width, height) ?? null
      if (rect !== null) {
        return rect
      }
    }
    return null
  }

  /** The access lines as they are drawn: their colour, their dots and the way these run. */
  accessLines(): readonly DrawnAccessLine[] {
    return [...this.#lines]
  }

  /** How many dots of traffic run along the line of one terminal, and which way they run; null where it has no line. */
  trafficDotsOf(terminalId: string): { readonly dots: number; readonly direction: "uplink" | "downlink" } | null {
    const line = this.#lines.find((candidate) => candidate.terminalId === terminalId)
    return line === undefined ? null : { dots: line.dots, direction: line.direction }
  }

  /** The marks of handovers drawn now: a ring from the terminal, and a tag saying where it went. */
  handoverMarks(): readonly HandoverMark[] {
    return [...this.#handoverMarks]
  }

  /** The mark of a blockage: for the selected terminal whose way is blocked, the bodies that block it and the tag that says so; null where none is drawn. */
  blockageMarkOf(nodeId: string): BlockageMark | null {
    return this.#blockage?.nodeId === nodeId ? this.#blockage : null
  }

  /** Lays a coverage field over the ground, or takes it away when null. */
  setCoverage(coverage: CoverageOverlaySpec | null): void {
    this.#coverage = coverage
    this.#drawCoverage()
  }

  /** The legend of the coverage field laid over the ground: what it measures and its ticks; null where none is laid. */
  coverageLegend(): CoverageLegend | null {
    return this.#coverageLegend
  }

  /** Whether a coverage field is laid over the ground. */
  hasCoverage(): boolean {
    return this.#coverageMesh !== null
  }

  /** The colour one point of the ground is drawn in under the coverage field: that of the cell it lies in, as the plan paints it; null where no field is laid there. */
  coverageColourAt(x: number, y: number): string | null {
    const coverage = this.#coverage
    if (coverage === null) {
      return null
    }
    const [minX, , minY] = coverage.bounds
    // A cell runs from its point to the next one.
    const column = Math.floor((x - minX) / coverage.stepM)
    const row = Math.floor((y - minY) / coverage.stepM)
    const value = coverage.values[row]?.[column]
    return value === undefined ? null : coverageColourOf(coverage.scale, value, this.#colours.theme, coverage.mostMbps)
  }

  /**
   * Stands each tag over what it names at a size in pixels, for a viewport `heightPx` pixels
   * high, and keeps the sky and the fade about the camera. Called before each frame is drawn.
   * The marks and the dots need nothing from the screen: their size is in pixels of the page, and
   * the renderer scales it by the screen's device pixels to a pixel itself.
   */
  syncOverlay(widthPx: number, heightPx: number): void {
    const sizeChanged = widthPx !== this.#lastOverlayW || heightPx !== this.#lastOverlayH
    const camMoved =
      !this.camera.position.equals(this.#lastOverlayCamPos) ||
      !this.camera.quaternion.equals(this.#lastOverlayCamQuat)
    const targetMoved = !this.#target.equals(this.#lastOverlayTarget)
    if (this.#overlayDirty || camMoved || sizeChanged) {
      this.#tags?.layout(this.camera, heightPx)
    }
    // The camera may have come near nodes since the window was drawn: they get their bodies now.
    if (this.#bodiesDirty || camMoved) {
      this.#bodies?.set(this.#bodyEntries, this.camera.position, BODY_RANGE_M)
      this.#bodiesDirty = false
    }
    // The lines are so many pixels of the page wide, and need to know how many the view has.
    if (this.#rayMaterialsDirty) {
      const next: LineMaterial[] = []
      if (this.#linkMaterial !== null) {
        next.push(this.#linkMaterial)
      }
      if (this.#linkMaterialBright !== null) {
        next.push(this.#linkMaterialBright)
      }
      for (const line of this.#rays.values()) {
        next.push(line.material as LineMaterial)
      }
      this.#lineMaterialsCache = next
    }
    if (sizeChanged || this.#rayMaterialsDirty) {
      for (const material of this.#lineMaterialsCache) {
        material.resolution.set(widthPx, heightPx)
      }
      this.#rayMaterialsDirty = false
    }
    if (this.#overlayDirty || camMoved || targetMoved) {
      this.#sky?.follow(this.camera, this.#target, reachOf(this.#bounds))
    }
    this.#lastOverlayW = widthPx
    this.#lastOverlayH = heightPx
    this.#lastOverlayCamPos.copy(this.camera.position)
    this.#lastOverlayCamQuat.copy(this.camera.quaternion)
    this.#lastOverlayTarget.copy(this.#target)
    this.#overlayDirty = false
  }

  /**
   * Whether the sun's shadows should be drawn again since this was last asked: they are drawn
   * once for the place, and again only when the camera has come to look at another stretch of it.
   */
  takeShadowDirty(): boolean {
    const dirty = this.#shadowDirty
    this.#shadowDirty = false
    return dirty
  }

  /** Aims the sun's shadows at the stretch of the place the camera looks at, when it has come to look at a different stretch. */
  focusShadows(): void {
    if (this.#sky === null) {
      return
    }
    const reach = reachOf(this.#bounds)
    const distance = this.camera.position.distanceTo(this.#target)
    const radius = Math.min(reach * 0.8, Math.max(distance * 1.6, 60))
    const centre = this.#shadowCentre.copy(this.#target).setY(this.#bounds.minZ)
    const key = `${Math.round(centre.x / (radius * 0.5))}:${Math.round(centre.z / (radius * 0.5))}:${Math.round(radius / 20)}`
    if (key !== this.#shadowFocus) {
      this.#shadowFocus = key
      this.#sky.focus(centre, radius, sunDirectionWorld())
      this.#shadowDirty = true
    }
  }

  // -- keeping up with the window --------------------------------------------------------

  /** Draws the scene as a window of the run shows it, with the selected node ringed. */
  update(twin: TwinScene, selectedNodeId: string | null = null): void {
    if (this.#placeDrawn !== placeSignature(twin)) {
      const before = this.#bounds
      this.#clearPlace()
      this.#build(twin)
      // A run's nodes are often known before the venue it was made in is read. Where the place
      // the camera was posed for has turned out to be another — a room and not a point — the
      // view it was asked for is taken again for the place there is; a view a person moved by
      // hand is left where they put it.
      if (this.#view !== "free" && (before.minX !== this.#bounds.minX || before.maxX !== this.#bounds.maxX || before.minY !== this.#bounds.minY || before.maxY !== this.#bounds.maxY)) {
        // A flight still on its way to the view of the smaller place ends here, not there.
        this.#flight = null
        this.#followedAt = null
        this.#endSwing()
        const pose = poseForView(this.#view, twin.bounds, this.#followedPosition, this.#landmarks)
        this.#look(worldOf(pose.position), worldOf(clampTarget(this.#bounds, pose.target)))
      }
    }
    this.#obstacles = twin.obstacles
    this.#stationOrder = stationOrderOf(twin)
    this.#nodeAt.clear()
    this.#nodeColour.clear()
    for (const node of twin.nodes) {
      this.#nodeAt.set(node.id, worldOf(node.position))
      this.#nodeColour.set(node.id, nodeColour(node, this.#colours.theme, this.#stationOrder))
    }
    const drawnAt = this.#nodeAt
    this.#drawBodies(twin, drawnAt)
    this.#drawMasts(twin, drawnAt)
    this.#drawCores(twin, drawnAt)
    this.#beginPulses(twin, drawnAt)
    this.#drawMarks(twin, drawnAt, selectedNodeId)
    this.#drawLinks(twin, drawnAt, selectedNodeId)
    this.#drawRays(twin, drawnAt)
    this.#ringSelection(twin, drawnAt, selectedNodeId)
    this.#keepFollowing(drawnAt)
    this.#runDotsAlongLinks()
    // The scene is asked about before a renderer draws it: where everything stands is settled here.
    this.scene.updateMatrixWorld(true)
  }

  /** Disposes of everything the scene holds, so that nothing is left for a renderer to keep. */
  dispose(): void {
    // The layers let their own drawings go first, and take them out of the scene; the rest of
    // the scene is let go as it is found.
    this.#marks?.dispose()
    this.#tags?.dispose()
    this.#bodies?.dispose()
    this.#traffic?.dispose()
    this.scene.traverse(disposeOf)
    this.scene.clear()
    this.#sky?.dispose()
    this.#forgetThePlace()
  }

  // -- building the place ------------------------------------------------------------------

  #forgetThePlace(): void {
    this.#placeDrawn = ""
    this.#polygonBodies = []
    this.#obstacles = []
    this.#built = null
    this.#groundTextured = false
    this.#groundLayers = []
    this.#masts = []
    this.#cores = []
    this.#markers = []
    this.#tagTexts.clear()
    this.#tagPictures.clear()
    this.#stationOn.clear()
    this.#lines = []
    this.#dots = []
    // The two drawings of the lines were let go with the overlay that held them: they are made
    // again, and stand in the overlay again, the next time the lines are drawn.
    this.#links = null
    this.#linksBright = null
    this.#linkMaterial = null
    this.#linkMaterialBright = null
    this.#pulses = []
    this.#handoverMarks = []
    this.#blockage = null
    this.#rays.clear()
    this.#highlighted = []
    this.#highlights = []
    this.#selectionRing = null
    this.#occlusionRing = null
    this.#coverageMesh = null
    this.#coverageLegend = null
    this.#followedAt = null
    this.#marks = null
    this.#tags = null
    this.#bodies = null
    this.#traffic = null
    this.#headingFrom.clear()
    this.#headings.clear()
    this.#bodyEntries = []
    this.#overlayDirty = true
    this.#bodiesDirty = true
    this.#rayMaterialsDirty = true
    this.#lineMaterialsCache = []
    this.#lastOverlayW = -1
    this.#lastOverlayH = -1
    this.#lastOverlayCamPos.set(NaN, NaN, NaN)
    this.#nodeAt.clear()
    this.#nodeColour.clear()
    this.#glyphs.clear()
  }

  #clearPlace(): void {
    this.#marks?.dispose()
    this.#tags?.dispose()
    this.#bodies?.dispose()
    this.#traffic?.dispose()
    for (const group of [this.#place, this.#effects, this.#selection, this.#overlay]) {
      group.traverse(disposeOf)
      group.clear()
    }
    this.#sky?.dispose()
    this.#sky = null
    this.#forgetThePlace()
  }

  #build(twin: TwinScene): void {
    this.#placeDrawn = placeSignature(twin)
    const { minX, maxX, minY, maxY, minZ } = twin.bounds
    this.#bounds = boundsOfScene(twin.bounds)
    this.#groundHeight = minZ
    const reach = reachOf(twin.bounds)
    const centre = worldOf([(minX + maxX) / 2, (minY + maxY) / 2, minZ])
    const colours = PLACE_COLOURS

    // The sky, the sun and the distance that fades into the sky.
    this.#sky = new SkyAndLight(this.scene, colours, reach > 600 ? 4096 : 2048)
    this.#sky.focus(centre, reach * 0.75, sunDirectionWorld())
    this.#shadowFocus = ""
    this.#shadowDirty = true

    // The ground: one picture painted from the venue's own scenery, where a canvas can be painted
    // on. It covers the place and an apron of ground beyond it, so that the place does not end at
    // a line: a street or the water that runs the width of the place runs on to the edge of the
    // picture, and the land beyond is the paving's own colour.
    const region = groundRegionOf(twin.bounds)
    const size = groundTextureSize(twin.bounds)
    const picture = paintPicture(size.width, size.height, (drawing) => paintGround(drawing, twin, colours, size, region))
    const groundTexture = textureOf(picture, false)
    this.#groundTextured = groundTexture !== null
    const ground = new Mesh(new PlaneGeometry(region.maxX - region.minX, region.maxY - region.minY), new MeshLambertMaterial({ color: groundTexture === null ? colours.paving : "#ffffff", map: groundTexture }))
    ground.name = "ground"
    ground.rotation.x = -Math.PI / 2
    ground.position.copy(worldOf([(region.minX + region.maxX) / 2, (region.minY + region.maxY) / 2, minZ]))
    ground.receiveShadow = true
    this.#place.add(ground)
    this.#groundLayers = groundLayersOf(twin)
    if (!this.#groundTextured) {
      this.#place.add(this.#buildScenery(twin))
    }

    // The land beyond the place, which the distance fades into the sky. It lies a metre under
    // the place: far enough that, seen from above a park, the ground and it are told apart.
    const beyond = new Mesh(new PlaneGeometry(reach * 12, reach * 12), new MeshLambertMaterial({ color: colours.beyond }))
    beyond.name = "land-beyond"
    beyond.rotation.x = -Math.PI / 2
    beyond.position.copy(centre).setY(minZ - 1)
    this.#place.add(beyond)

    // The buildings: solid, with facades by their material, merged by look.
    const styles = new Set(twin.obstacles.filter((obstacle) => obstacle.shape !== "cylinder").map((obstacle) => facadeStyleOf(obstacle.material, obstacle.id)))
    const facades: Partial<Record<FacadeStyle, Texture>> = {}
    for (const style of styles) {
      facades[style] = textureOf(paintPicture(256, 256, (drawing) => paintFacade(drawing, style))) ?? undefined
    }
    const roof = textureOf(paintPicture(256, 256, (drawing) => paintRoof(drawing)))
    this.#built = buildBuildings(twin.obstacles, { facades, roof }, colours)
    for (const mesh of this.#built.facades) {
      this.#place.add(mesh)
    }
    for (const mesh of [this.#built.roofs, this.#built.roofFurniture, this.#built.solids]) {
      if (mesh !== null) {
        this.#place.add(mesh)
      }
    }
    // A polygon's shape only its geometry knows, so it keeps a body of its own for a ray to be asked about.
    for (const obstacle of twin.obstacles.filter((candidate) => candidate.shape === "polygon")) {
      const geometry = polygonBody(obstacle)
      if (geometry === null) {
        continue
      }
      const style = facadeStyleOf(obstacle.material, obstacle.id)
      const texture = facades[style]
      const mesh = new Mesh(geometry.applyMatrix4(placementOf(obstacle)), new MeshLambertMaterial({ color: texture === undefined ? "#d6d3cb" : "#ffffff", map: texture ?? null }))
      mesh.name = `walls-polygon-${obstacle.id}`
      mesh.userData["twinId"] = obstacle.id
      mesh.castShadow = true
      mesh.receiveShadow = true
      this.#place.add(mesh)
      this.#polygonBodies.push(mesh)
    }
    // What belongs to a Live Site is outlined: it is looked at and never changed.
    for (const obstacle of twin.obstacles.filter((candidate) => candidate.siteLocked)) {
      const outline = this.#outlineOf(obstacle)
      if (outline !== null) {
        this.#place.add(outline)
      }
    }

    this.#place.add(this.#buildTrees(twin))

    // The marks, the tags and the traffic, in a layer over the place.
    this.#marks = new MarkLayer(
      (glyph) => textureOf(paintPicture(64, 64, (drawing) => paintMarkOutline(drawing, glyph)), false),
      (glyph) => textureOf(paintPicture(64, 64, (drawing) => paintMarkFill(drawing, glyph)), false),
    )
    this.#tags = new TagLayer()
    this.#bodies = new BodyLayer()
    this.#traffic = new TrafficLayer(textureOf(paintPicture(32, 32, (drawing) => paintDot(drawing)), false))
    this.#overlay.add(this.#marks.group, this.#tags.group, this.#traffic.points)
    this.#place.add(this.#bodies.group)

    const ringGeometry = new RingGeometry(0.8, 1, 32)
    this.#selectionRing = flat(new Mesh(ringGeometry, new MeshBasicMaterial({ color: "#ffffff", transparent: true, opacity: 0.95, side: DoubleSide, depthTest: false })))
    this.#selectionRing.name = "selection-ring"
    this.#selectionRing.renderOrder = 18
    this.#occlusionRing = flat(new Mesh(ringGeometry.clone(), new MeshBasicMaterial({ color: this.#colours.highlight, transparent: true, opacity: 0.95, side: DoubleSide, depthTest: false })))
    this.#occlusionRing.name = "occlusion-ring"
    this.#occlusionRing.renderOrder = 18
    this.#selection.add(this.#selectionRing, this.#occlusionRing)
    this.#drawCoverage()
  }

  /** The outline of a body that belongs to a Live Site. */
  #outlineOf(obstacle: SceneObstacle): LineSegments | null {
    let geometry: BufferGeometry | null = null
    // A box or a cylinder is made centred where it is, and a body's place is its foot: it is lifted
    // to stand on the ground, as the walls are drawn.
    const height = obstacle.size[2]
    if (obstacle.shape === "box") {
      geometry = new BoxGeometry(obstacle.size[0], height, obstacle.size[1]).translate(0, height / 2, 0)
    } else if (obstacle.shape === "cylinder") {
      geometry = new CylinderGeometry(obstacle.size[0] / 2, obstacle.size[0] / 2, height, 16).translate(0, height / 2, 0)
    } else {
      const body = polygonBody(obstacle)
      if (body !== null) {
        geometry = new EdgesGeometry(body, 30)
        body.dispose()
        const edges = new LineSegments(geometry, new LineBasicMaterial({ color: this.#colours.outline }))
        edges.applyMatrix4(placementOf(obstacle))
        return edges
      }
    }
    if (geometry === null) {
      return null
    }
    const edges = new LineSegments(new EdgesGeometry(geometry), new LineBasicMaterial({ color: this.#colours.outline }))
    geometry.dispose()
    edges.applyMatrix4(placementOf(obstacle))
    edges.name = `live-site-${obstacle.id}`
    return edges
  }

  /** The trees of the place: two instanced drawings — a trunk and a canopy — for every tree there is. */
  #buildTrees(twin: TwinScene): Group {
    const trees = twin.scenery.filter((item) => item.kind === "tree")
    const group = new Group()
    group.name = "trees"
    if (trees.length === 0) {
      return group
    }
    const trunk = new InstancedMesh(new CylinderGeometry(0.14, 0.2, 1, 6), new MeshLambertMaterial({ color: "#8a6a4b" }), trees.length)
    const canopy = new InstancedMesh(new IcosahedronGeometry(1, 1), new MeshLambertMaterial({ color: "#ffffff" }), trees.length)
    trunk.name = "trunks"
    canopy.name = "canopies"
    trunk.castShadow = true
    canopy.castShadow = true
    const greens = ["#86ad6e", "#7ba263", "#93b77b"]
    trees.forEach((item, index) => {
      const height = Math.max(item.size[2], 1)
      const radius = Math.max(item.size[0] / 2, 0.6)
      const at = worldOf(item.position)
      this.#scratch.makeTranslation(at.x, at.y + height * 0.25, at.z).scale(new Vector3(1, height * 0.5, 1))
      trunk.setMatrixAt(index, this.#scratch)
      this.#scratch.makeTranslation(at.x, at.y + height * 0.68, at.z).scale(new Vector3(radius, height * 0.42, radius))
      canopy.setMatrixAt(index, this.#scratch)
      canopy.setColorAt(index, new Color(greens[hashOf(item.id) % greens.length]))
    })
    trunk.instanceMatrix.needsUpdate = true
    canopy.instanceMatrix.needsUpdate = true
    if (canopy.instanceColor !== null) {
      canopy.instanceColor.needsUpdate = true
    }
    trunk.computeBoundingSphere()
    canopy.computeBoundingSphere()
    group.add(trunk, canopy)
    return group
  }

  /** The place's scenery drawn as flat shapes, in the colours the picture of the ground would have painted them: for a browser that offers no canvas. */
  #buildScenery(twin: TwinScene): Group {
    const group = new Group()
    group.name = "scenery"
    const colours = PLACE_COLOURS
    const lift: Readonly<Record<string, number>> = { road: 0.02, green: 0.025, river: 0.03 }
    for (const item of twin.scenery) {
      if (item.kind !== "road" && item.kind !== "green" && item.kind !== "river") {
        continue
      }
      const colour = item.kind === "road" ? colours.asphalt : item.kind === "river" ? colours.water : colours.lawn
      const plane = new Mesh(new PlaneGeometry(Math.max(item.size[0], 0.1), Math.max(item.size[1], 0.1)), new MeshLambertMaterial({ color: colour }))
      plane.rotation.x = -Math.PI / 2
      plane.position.copy(worldOf(item.position)).setY(this.#groundHeight + (lift[item.kind] ?? 0.02))
      plane.receiveShadow = true
      plane.name = `${item.kind}-${item.id}`
      group.add(plane)
    }
    return group
  }

  /** The ids of the nodes drawn with a body, because the camera stands near them. */
  bodiesShown(): readonly string[] {
    return this.#bodies?.shownIds() ?? []
  }

  /** Which way a node's body faces, in degrees clockwise from the place's north: the way the node is moving. */
  bodyHeadingDeg(nodeId: string): number {
    return this.#headings.get(nodeId) ?? 0
  }

  /** Draws a body under the mark of each node near where the camera looks, facing the way the node is moving. */
  #drawBodies(twin: TwinScene, drawnAt: Map<string, Vector3>): void {
    if (this.#bodies === null) {
      return
    }
    const bodies: BodyEntry[] = []
    for (const node of twin.nodes) {
      const kind = bodyKindOf(node)
      const at = drawnAt.get(node.id)
      if (kind === null || at === undefined) {
        continue
      }
      // Which way a node faces is the way it went since it last showed which way it was going.
      // Its steps are counted from that place until they are a move of
      // {@link HEADING_LEAST_M} or more; then they say which way it is going, and the next move
      // is counted from here. A node that stands still, or only trembles, keeps the way it last
      // went, or faces north.
      const from = this.#headingFrom.get(node.id)
      if (from === undefined) {
        this.#headingFrom.set(node.id, node.position)
      } else {
        const across = node.position[0] - from[0]
        const onward = node.position[1] - from[1]
        if (Math.hypot(across, onward) >= HEADING_LEAST_M) {
          this.#headings.set(node.id, (Math.atan2(across, onward) * 180) / Math.PI)
          this.#headingFrom.set(node.id, node.position)
        }
      }
      bodies.push({ id: node.id, kind, at: this.#bodyOrigin(twin, kind, at), colour: this.#nodeColour.get(node.id) ?? "#888888", headingDeg: this.#headings.get(node.id) ?? 0 })
    }
    this.#bodyEntries = bodies
    this.#bodies.set(bodies, this.camera.position, BODY_RANGE_M)
    this.#bodiesDirty = false
  }

  /**
   * The point of the scene a node's figure is built from. A node is reported at the height of its
   * antenna — a walker's phone, a car's roof, a camera's head — while its figure stands on the
   * ground under it, or on the roof of the building it is fixed to. A drone's figure is built a
   * walker's height over its origin, so that its origin lies that far under the drone, which then
   * flies at the height it is reported at.
   */
  #bodyOrigin(twin: TwinScene, kind: BodyKind, at: Vector3): Vector3 {
    if (kind === "drone") {
      return at.clone().setY(Math.max(this.#groundHeight, at.y - DRONE_FLIGHT_M))
    }
    const under = bodyUnder(twin.obstacles, at)
    return at.clone().setY(under === null ? this.#groundHeight : under.position[2] + under.size[2])
  }

  /** The point of the place a node's body stands on — or, a drone's, flies from — in the venue's metres, as it is drawn now; null where the node has no body. */
  bodyStandsAt(nodeId: string): Vec3 | null {
    const origin = this.#bodies?.originOf(nodeId) ?? null
    return origin === null ? null : venueOf(origin)
  }

  // -- the stations ------------------------------------------------------------------------

  #drawMasts(twin: TwinScene, drawnAt: Map<string, Vector3>): void {
    const stations = twin.nodes.filter((node) => node.kind === "station")
    const wanted = new Set(stations.map((node) => node.id))
    for (const mast of this.#masts) {
      if (!wanted.has(idOf(mast) ?? "")) {
        this.#place.remove(mast)
        mast.traverse(disposeOf)
      }
    }
    this.#masts = this.#masts.filter((mast) => wanted.has(idOf(mast) ?? ""))
    for (const node of stations) {
      let mast = this.#masts.find((group) => idOf(group) === node.id)
      if (mast === undefined) {
        mast = this.#makeMast(node)
        this.#masts.push(mast)
        this.#place.add(mast)
      }
      const at = drawnAt.get(node.id)
      if (at === undefined) {
        continue
      }
      const colour = this.#nodeColour.get(node.id) ?? this.#colours.station
      // The mast stands on the roof under the station, or on the ground where there is none.
      const under = bodyUnder(twin.obstacles, at)
      this.#stationOn.set(node.id, under?.id ?? null)
      const base = under === null ? this.#bounds.minZ : under.position[2] + under.size[2]
      const height = Math.max(at.y - base, 0.5)
      mast.position.set(at.x, base, at.z)
      const pole = mast.getObjectByName("pole")
      if (pole instanceof Mesh) {
        pole.scale.y = height
        pole.position.y = height / 2
      }
      mast.getObjectByName("head")?.position.set(0, height, 0)
      const foot = mast.getObjectByName("foot")
      if (foot instanceof Mesh) {
        foot.visible = under !== null
      }
      mast.traverse((part) => {
        if (part instanceof Mesh && part.name !== "panel") {
          const material = part.material as MeshLambertMaterial
          material.color.set(colour)
          material.opacity = node.online ? 1 : 0.35
        } else if (part instanceof Mesh) {
          ;(part.material as MeshLambertMaterial).opacity = node.online ? 1 : 0.35
        }
      })
    }
    this.#markers = stations.map((node) => ({ id: node.id, position: [node.position[0], node.position[1], node.position[2] + TAG_LIFT_M] }))
  }

  /**
   * The core gateways: a station no terminal is linked to is drawn as the cabinet it is — a box
   * on the roof under it with a short mast for its backhauls — and not as a station, which is a
   * mast carrying antenna panels. Its mark and tag are drawn with the other marks (`#drawMarks`).
   */
  #drawCores(twin: TwinScene, drawnAt: Map<string, Vector3>): void {
    const cores = twin.nodes.filter((node) => node.kind === "core")
    const wanted = new Set(cores.map((node) => node.id))
    for (const core of this.#cores) {
      if (!wanted.has(idOf(core) ?? "")) {
        this.#place.remove(core)
        core.traverse(disposeOf)
      }
    }
    this.#cores = this.#cores.filter((core) => wanted.has(idOf(core) ?? ""))
    for (const node of cores) {
      let core = this.#cores.find((group) => idOf(group) === node.id)
      if (core === undefined) {
        core = this.#makeCore(node)
        this.#cores.push(core)
        this.#place.add(core)
      }
      const at = drawnAt.get(node.id)
      if (at === undefined) {
        continue
      }
      const colour = this.#nodeColour.get(node.id) ?? this.#colours.station
      // The cabinet stands on the roof under the core, or on the ground where there is none.
      const under = bodyUnder(twin.obstacles, at)
      const base = under === null ? this.#bounds.minZ : under.position[2] + under.size[2]
      core.position.set(at.x, base, at.z)
      core.traverse((part) => {
        if (part instanceof Mesh) {
          const material = part.material as MeshLambertMaterial
          material.color.set(part.name === "panel" ? "#eef1f3" : colour)
          material.opacity = node.online ? 1 : 0.35
        }
      })
    }
  }

  /** A core gateway's cabinet: a box as wide as two of a station's foot, a door in front of it, and a short mast with one panel for the backhauls. */
  #makeCore(node: SceneNode): Group {
    const core = new Group()
    core.name = `core-${node.id}`
    core.userData["twinId"] = node.id
    const material = new MeshLambertMaterial({ color: this.#colours.station, transparent: true })
    const cabinet = new Mesh(new BoxGeometry(2.4, 1.6, 1.6), material)
    cabinet.name = "cabinet"
    cabinet.position.y = 0.8
    const door = new Mesh(new BoxGeometry(0.9, 1.2, 0.06), material)
    door.name = "door"
    door.position.set(0, 0.75, 0.83)
    const pole = new Mesh(new CylinderGeometry(0.1, 0.14, 1.6, 8), material)
    pole.name = "pole"
    pole.position.set(-0.8, 1.6 + 0.8, -0.4)
    const panel = new Mesh(new BoxGeometry(0.6, 0.6, 0.1), new MeshLambertMaterial({ color: "#eef1f3", transparent: true }))
    panel.name = "panel"
    panel.position.set(-0.8, 1.6 + 1.6, -0.4)
    core.add(cabinet, door, pole, panel)
    core.traverse((part) => {
      part.userData["twinId"] = node.id
      part.castShadow = true
    })
    return core
  }

  /** A station's mast: a bolted foot, a pole, and a head of three antenna panels set a third of a turn apart. */
  #makeMast(node: SceneNode): Group {
    const mast = new Group()
    mast.name = `station-${node.id}`
    mast.userData["twinId"] = node.id
    const material = new MeshLambertMaterial({ color: this.#colours.station, transparent: true })
    const foot = new Mesh(new BoxGeometry(1.6, 0.3, 1.6), material)
    foot.name = "foot"
    foot.position.y = 0.15
    const pole = new Mesh(new CylinderGeometry(0.14, 0.2, 1, 8), material)
    pole.name = "pole"
    const head = new Group()
    head.name = "head"
    const panels = new Group()
    panels.name = "panels"
    const panelMaterial = new MeshLambertMaterial({ color: "#eef1f3", transparent: true })
    for (let index = 0; index < 3; index += 1) {
      const panel = new Mesh(new BoxGeometry(0.5, 1.5, 0.16), panelMaterial)
      panel.name = "panel"
      const angle = (index / 3) * Math.PI * 2
      panel.position.set(Math.sin(angle) * 0.45, 0.2, Math.cos(angle) * 0.45)
      panel.rotation.y = angle
      panel.rotation.x = -0.12
      panels.add(panel)
    }
    head.add(panels)
    mast.add(foot, pole, head)
    mast.traverse((part) => {
      part.userData["twinId"] = node.id
      part.castShadow = true
    })
    return mast
  }

  // -- the marks and the tags --------------------------------------------------------------

  #drawMarks(twin: TwinScene, drawnAt: Map<string, Vector3>, selectedNodeId: string | null): void {
    if (this.#marks === null || this.#tags === null) {
      return
    }
    this.#glyphs.clear()
    this.#tagTexts.clear()
    const marks: { glyph: ShapeGlyph; at: Vector3; colour: Color; shown: boolean }[] = []
    const tags: TagEntry[] = []
    const selected = twin.nodes.find((node) => node.id === selectedNodeId) ?? null
    for (const node of twin.nodes) {
      const glyph = glyphOf(node)
      this.#glyphs.set(node.id, glyph)
      const at = drawnAt.get(node.id)
      if (at === undefined) {
        continue
      }
      const colour = new Color(this.#nodeColour.get(node.id) ?? "#888888")
      if (glyph !== "mast") {
        // The mark floats a little over the node, so that it is not lost in the ground.
        marks.push({ glyph, at: at.clone().setY(at.y + 0.4), colour: node.online ? colour : new Color(this.#colours.grid), shown: true })
      }
      if (node.kind === "station" || node.kind === "core") {
        // A station is named by its own name; a core gateway as what it is, for it is no station
        // of the place's cells and has no terminals to be told from the others by.
        const text = node.kind === "core" ? "核心网关" : node.id
        this.#tagTexts.set(`station:${node.id}`, text)
        tags.push(this.#tag(`station:${node.id}`, at.clone().setY(at.y + TAG_LIFT_M), { text, colour: `#${colour.getHexString()}`, kind: "station", selected: node.id === selectedNodeId }))
        continue
      }
      if (node.id === selectedNodeId && selected !== null) {
        const text = selected.occluded ? `${node.id} · 遮挡` : node.id
        this.#tagTexts.set(`node:${node.id}`, text)
        tags.push(this.#tag(`node:${node.id}`, at.clone().setY(at.y + 1.2), { text, colour: `#${colour.getHexString()}`, kind: selected.occluded ? "event" : "terminal", selected: true }))
      }
    }
    for (const handover of this.#handoverMarks) {
      const at = drawnAt.get(handover.nodeId)
      const colour = this.#nodeColour.get(handover.toId) ?? this.#colours.pulse
      if (at !== undefined) {
        this.#tagTexts.set(`handover:${handover.nodeId}`, handover.label)
        tags.push(this.#tag(`handover:${handover.nodeId}`, at.clone().setY(at.y + 2.4), { text: handover.label, colour, kind: "event" }))
      }
    }
    this.#marks.set(marks)
    this.#tags.set(tags)
    this.#overlayDirty = true
  }

  /** A tag's picture is painted once for its words and kept while they are the same. */
  #tag(key: string, anchor: Vector3, look: TagLook): TagEntry {
    const pictureKey = `${look.kind}|${look.text}|${look.colour}|${look.selected === true}`
    const known = this.#tagPictures.get(pictureKey)
    if (known !== undefined) {
      return { key, anchor, texture: known.texture, pixels: known.pixels }
    }
    const canvas = paintPicture(1024, TAG_PICTURE_PX, (drawing, element) => {
      const size = paintTag(drawing, look, TAG_PICTURE_PX)
      // The picture is as wide as its words: painting it a second time at that width keeps the words.
      element.width = size.width
      paintTag(drawing, look, TAG_PICTURE_PX)
    })
    const texture = textureOf(canvas, false)
    const pixels = { width: ((canvas?.width ?? 200) / TAG_PICTURE_PX) * TAG_HEIGHT_PX, height: TAG_HEIGHT_PX }
    this.#tagPictures.set(pictureKey, { texture, pixels })
    return { key, anchor, texture, pixels }
  }

  // -- the lines and their traffic ---------------------------------------------------------

  #trafficDotCount(): number {
    return this.#dots.length
  }

  #drawLinks(twin: TwinScene, drawnAt: Map<string, Vector3>, selectedNodeId: string | null): void {
    const selected = twin.nodes.find((node) => node.id === selectedNodeId) ?? null
    const emphasisedStation = selected?.kind === "station" ? selected.id : null
    this.#lines = twin.accessLines.flatMap((line): DrawnAccessLine[] => {
      if (!drawnAt.has(line.terminalId) || !drawnAt.has(line.stationId)) {
        return []
      }
      return [
        {
          terminalId: line.terminalId,
          stationId: line.stationId,
          colour: this.#nodeColour.get(line.stationId) ?? this.#colours.link,
          dots: trafficDotCount(line),
          direction: line.direction,
          emphasised: line.stationId === emphasisedStation || line.terminalId === selectedNodeId,
        },
      ]
    })
    if (this.#links === null || this.#linksBright === null || this.#linkMaterial === null || this.#linkMaterialBright === null) {
      // The lines are drawn a pixel and a half wide — a line of the graphics card's own is one
      // pixel, and lost on a street — and the chosen station's nearly twice that.
      const make = (name: string, opacity: number, widthPx: number, renderOrder: number): [LineSegments2, LineMaterial] => {
        const material = new LineMaterial({ linewidth: widthPx, vertexColors: true, transparent: true, opacity, depthTest: false, fog: false })
        const lines = new LineSegments2(new LineSegmentsGeometry(), material)
        lines.name = name
        lines.frustumCulled = false
        lines.renderOrder = renderOrder
        return [lines, material]
      }
      ;[this.#links, this.#linkMaterial] = make("access-lines", 0.42, 1.3, 16)
      ;[this.#linksBright, this.#linkMaterialBright] = make("access-lines-selected", 1, 3, 17)
      this.#overlay.add(this.#links, this.#linksBright)
      this.#rayMaterialsDirty = true
    }
    const fill = (lines: LineSegments2, wanted: readonly DrawnAccessLine[]): void => {
      const positions: number[] = []
      const colours: number[] = []
      wanted.forEach((line) => {
        const from = drawnAt.get(line.terminalId)
        const to = drawnAt.get(line.stationId)
        if (from === undefined || to === undefined) {
          return
        }
        positions.push(from.x, from.y + 0.4, from.z, to.x, to.y, to.z)
        const colour = new Color(line.colour)
        colours.push(colour.r, colour.g, colour.b, colour.r, colour.g, colour.b)
      })
      lines.geometry.setPositions(positions.length > 0 ? positions : [0, 0, 0, 0, 0, 0])
      lines.geometry.setColors(colours.length > 0 ? colours : [1, 1, 1, 1, 1, 1])
    }
    fill(this.#links, this.#lines.filter((line) => !line.emphasised))
    fill(this.#linksBright, this.#lines.filter((line) => line.emphasised))
    const active: ActiveLink[] = []
    for (const line of this.#lines) {
      const terminal = drawnAt.get(line.terminalId)
      const station = drawnAt.get(line.stationId)
      if (line.dots === 0 || terminal === undefined || station === undefined) {
        continue
      }
      // Uplink runs from the terminal to the station, downlink the other way.
      active.push({
        from: line.direction === "uplink" ? terminal : station,
        to: line.direction === "uplink" ? station : terminal,
        dots: line.dots,
        colour: new Color(line.colour),
      })
    }
    // Every dot that runs, named once here: a frame then writes each of them where it has got to.
    this.#dots = active.flatMap((link) => Array.from({ length: link.dots }, (_, ordinal) => ({ link, ordinal })))
  }

  #links: LineSegments2 | null = null
  #linksBright: LineSegments2 | null = null
  #linkMaterial: LineMaterial | null = null
  #linkMaterialBright: LineMaterial | null = null

  #runDotsAlongLinks(): void {
    if (this.#traffic === null) {
      return
    }
    // Where the traffic is stilled, no dot is drawn; where it runs, each dot is written where it
    // has got to, into the buffers of the frame before.
    this.#traffic.write(this.#trafficFlowing ? this.#dots.length : 0, (index, at, colour) => {
      const dot = this.#dots[index]
      if (dot === undefined) {
        return
      }
      // Each dot sets off a moment after the one before it, and runs the line again and again.
      const along = (this.#clock / LINK_DOT_SECONDS + dot.ordinal / dot.link.dots + dot.link.from.x * 0.017) % 1
      at.copy(dot.link.from).lerp(dot.link.to, along)
      colour.copy(dot.link.colour)
    })
  }

  // -- what blocks a way, and what a handover leaves -------------------------------------------

  #drawRays(twin: TwinScene, drawnAt: Map<string, Vector3>): void {
    // A ray is told by the two nodes it joins. It is the same ray from one window to the next,
    // but its ends move as they do: each window sets them again, whatever joined before.
    const wanted = new Set(twin.propagationRays.map((ray) => `${ray.fromId}>${ray.toId}`))
    for (const [key, line] of this.#rays) {
      if (!wanted.has(key)) {
        this.#effects.remove(line)
        disposeOf(line)
        this.#rays.delete(key)
        this.#rayMaterialsDirty = true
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
        const geometry = new LineGeometry()
        geometry.setPositions([from.x, from.y, from.z, to.x, to.y, to.z])
        line = new Line2(geometry, new LineMaterial({ color: this.#colours.ray, linewidth: 2.5, dashed: true, dashSize: 2, gapSize: 1.4, depthTest: false, fog: false }))
        line.name = `ray-${key}`
        line.frustumCulled = false
        line.renderOrder = 17
        this.#effects.add(line)
        this.#rays.set(key, line)
        this.#rayMaterialsDirty = true
      } else {
        line.geometry.setPositions([from.x, from.y, from.z, to.x, to.y, to.z])
      }
      // The dashes are spaced along the ray, so they are laid out again for its new length.
      line.computeLineDistances()
    }
    // The bodies the ray passes through are outlined and tinted in the colour of what blocks
    // the way. This is read from the window every time: a terminal that moves is behind another
    // building. The bodies themselves are merged into few drawings, so the mark of a blockage
    // is a drawing of its own laid over each blocking body.
    this.#highlighted = twin.highlightedObstacleIds
    for (const highlight of this.#highlights) {
      this.#effects.remove(highlight)
      disposeOf(highlight)
    }
    this.#highlights = []
    for (const id of this.#highlighted) {
      const obstacle = twin.obstacles.find((candidate) => candidate.id === id)
      if (obstacle === undefined) {
        continue
      }
      const tint = this.#outlineOf(obstacle)
      if (tint !== null) {
        ;(tint.material as LineBasicMaterial).color.set(this.#colours.highlight)
        tint.userData["twinId"] = id
        tint.name = `blockage-${id}`
        this.#effects.add(tint)
        this.#highlights.push(tint)
      }
      if (obstacle.shape === "box") {
        // The wash is the building's own box, grown by a hair about its centre so that each of its
        // faces lies just outside the wall it covers and never in it, where it would flicker. The
        // box is centred where it is made, and a building's place is its foot: it is lifted to stand.
        const height = obstacle.size[2]
        const box = new BoxGeometry(obstacle.size[0], height, obstacle.size[1])
        box.scale(BLOCKAGE_WASH_GROWTH, BLOCKAGE_WASH_GROWTH, BLOCKAGE_WASH_GROWTH)
        box.translate(0, height / 2, 0)
        const wash = new Mesh(box, new MeshBasicMaterial({ color: this.#colours.highlight, transparent: true, opacity: 0.2, depthWrite: false }))
        wash.name = `blockage-wash-${id}`
        wash.applyMatrix4(placementOf(obstacle))
        wash.userData["twinId"] = id
        this.#effects.add(wash)
        this.#highlights.push(wash)
      }
    }
    const blocked = twin.propagationRays[0]
    this.#blockage = blocked === undefined ? null : { nodeId: blocked.fromId, blockingObstacleIds: twin.highlightedObstacleIds, label: "遮挡" }
  }

  #beginPulses(twin: TwinScene, drawnAt: Map<string, Vector3>): void {
    // A handover rings once in the window it happened in. The window is known by the time it ends
    // at; when that changes, the rings that faded in the window before are forgotten, and a
    // playback that comes back to a window rings its handovers again.
    const endsAt = twin.simTimeS ?? null
    if (endsAt !== this.#ringedWindow) {
      this.#ringedWindow = endsAt
      this.#fadedRings.clear()
    }
    this.#handoverMarks = twin.handoverPulses
      .filter((handover) => !this.#fadedRings.has(handover.nodeId))
      .map((handover) => ({
        nodeId: handover.nodeId,
        fromId: handover.fromId,
        toId: handover.toId,
        label: `切换 → ${handover.toId}`,
      }))
    for (const handover of twin.handoverPulses) {
      const at = drawnAt.get(handover.nodeId)
      if (at === undefined || this.#fadedRings.has(handover.nodeId) || this.#pulses.some((pulse) => pulse.nodeId === handover.nodeId)) {
        continue
      }
      const colour = this.#nodeColour.get(handover.toId) ?? this.#colours.pulse
      const mesh = flat(new Mesh(new RingGeometry(0.8, 1, 32), new MeshBasicMaterial({ color: colour, transparent: true, side: DoubleSide, depthTest: false })))
      mesh.name = `handover-${handover.nodeId}`
      mesh.renderOrder = 17
      mesh.position.copy(at).setY(this.#groundHeight + 0.08)
      this.#effects.add(mesh)
      this.#pulses.push({ nodeId: handover.nodeId, mesh, age: 0 })
    }
  }

  #spreadPulses(seconds: number): void {
    for (const pulse of this.#pulses) {
      pulse.age += seconds
      const along = pulse.age / HANDOVER_RING_SECONDS
      pulse.mesh.scale.setScalar(1 + along * 6)
      ;(pulse.mesh.material as MeshBasicMaterial).opacity = Math.max(0, 0.9 * (1 - along))
    }
    for (const pulse of this.#pulses.filter((candidate) => candidate.age >= HANDOVER_RING_SECONDS)) {
      this.#effects.remove(pulse.mesh)
      disposeOf(pulse.mesh)
      // Its ring has faded in this window: the same window does not ring it again.
      this.#fadedRings.add(pulse.nodeId)
    }
    this.#pulses = this.#pulses.filter((pulse) => pulse.age < HANDOVER_RING_SECONDS)
    if (this.#pulses.length === 0) {
      // The last ring has faded: the tags that said where each handover went go with it.
      this.#handoverMarks = []
      this.#tags?.without("handover:")
      this.#overlayDirty = true
      for (const key of [...this.#tagTexts.keys()]) {
        if (key.startsWith("handover:")) {
          this.#tagTexts.delete(key)
        }
      }
    }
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
        ring.position.set(at.x, this.#groundHeight + 0.06, at.z)
        ring.scale.setScalar(radius)
      }
    }
    place(this.#selectionRing, 1.3)
    place(this.#occlusionRing, 1.9)
    if (this.#selectionRing !== null && selected !== null) {
      ;(this.#selectionRing.material as MeshBasicMaterial).color.set(this.#nodeColour.get(selected.id) ?? "#ffffff")
    }
    if (this.#occlusionRing !== null) {
      // A node behind a building wears a second, wider ring in the colour of what went wrong.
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
      const headingDeg = this.#headings.get(this.#followedId)
      if (this.#view === "follow" && headingDeg !== undefined) {
        // In the follow view the node's way comes first: where it has turned, the camera swings
        // round to behind it on the way it now goes.
        this.#swingBehind(venueOf(now), headingDeg)
      }
    }
  }

  // -- a coverage field over the ground ------------------------------------------------------

  #drawCoverage(): void {
    if (this.#coverageMesh !== null) {
      this.#place.remove(this.#coverageMesh)
      disposeOf(this.#coverageMesh)
      this.#coverageMesh = null
    }
    this.#coverageLegend = null
    const coverage = this.#coverage
    if (coverage === null || coverage.values.length === 0) {
      return
    }
    const rows = coverage.values.length
    const columns = Math.max(...coverage.values.map((row) => row.length))
    if (!(columns > 0)) {
      return
    }
    // One pixel of the picture for each point of the grid, in the colour the plan gives that point.
    const data = new Uint8Array(rows * columns * 4)
    coverage.values.forEach((row, rowIndex) => {
      for (let column = 0; column < columns; column += 1) {
        const value = row[column]
        const [r, g, b] = value === undefined ? [0, 0, 0] : sharesOf(coverageColourOf(coverage.scale, value, this.#colours.theme, coverage.mostMbps))
        data.set([r, g, b, value === undefined ? 0 : 255], (rowIndex * columns + column) * 4)
      }
    })
    const texture = new DataTexture(data, columns, rows)
    texture.colorSpace = SRGBColorSpace
    texture.magFilter = NearestFilter
    texture.minFilter = NearestFilter
    texture.needsUpdate = true
    const [minX, , minY] = coverage.bounds
    // As the plan lays the field: one cell, of the grid's step, for each point of the grid, from
    // the grid's first point — so the same value lies over the same ground in both. The picture's
    // first row is the grid's southernmost, as the grid's values are; the plane's near edge is its
    // south, so nothing is turned.
    const width = columns * coverage.stepM
    const depth = rows * coverage.stepM
    const mesh = new Mesh(new PlaneGeometry(width, depth), new MeshLambertMaterial({ map: texture, transparent: true, opacity: 0.62, depthWrite: false }))
    mesh.name = "coverage"
    mesh.rotation.x = -Math.PI / 2
    mesh.position.set(minX + width / 2, this.#groundHeight + 0.25, -(minY + depth / 2))
    mesh.receiveShadow = true
    mesh.renderOrder = 5
    this.#place.add(mesh)
    this.#coverageMesh = mesh
    this.#coverageLegend = { ...coverageLegendOf(coverage), source: coverage.source ?? "" }
  }
}

/** The keys of the tags that name a node, in the order they stand over it: its station's tag, its own, and the mark of a handover. */
function tagKeysOf(nodeId: string): readonly string[] {
  return [`station:${nodeId}`, `node:${nodeId}`, `handover:${nodeId}`]
}

/** The node a tag's key names, by the prefix it was drawn under; null for a key of another kind. */
function nodeIdOfTagKey(key: string): string | null {
  for (const prefix of ["station:", "node:", "handover:"]) {
    if (key.startsWith(prefix)) {
      return key.slice(prefix.length)
    }
  }
  return null
}

export { worldOf, venueOf }
