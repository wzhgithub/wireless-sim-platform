/**
 * The Constellation View's scene in Three.js: the Earth, the orbits, the satellites, the Feeder
 * Stations and the park, and the reach of the beams on the ground — everything the gateway's
 * data says, drawn in the scene's frame (`frame.ts`), and nothing it does not.
 *
 * The scene draws no pixel itself. It holds what is drawn and where the camera stands, moves the
 * satellites along the data as time moves, and answers where a place falls on the viewport; the
 * canvas (`ConstellationCanvas.tsx`) renders it, and only when something has changed.
 *
 * The Earth is a sphere of the radius the gateway names (6,371 km, as in TR 38.811) with the
 * texture `earthTexture.ts` paints. Every orbit is a line of positions at the first instant of
 * the span, turned about the Earth's axis as time moves by the angle the gateway gives: a plane
 * turns with the Earth's turning in the frame fixed to the Earth, and by nothing else. A
 * satellite is a point of a fixed size in pixels of the page (`marks.ts` says how that survives a
 * screen of several device pixels to one), so it is as visible from beyond the highest orbit as
 * from the region of the park. A beam's reach is the line where its cone meets the ground, drawn
 * for the satellites the park can see above the pattern's least elevation: one outline to each
 * far from the park, and near it every beam of the nearest of them only (`MOST_BEAM_CIRCLES_OVER_PARK`).
 */

import {
  AmbientLight,
  BackSide,
  BufferAttribute,
  BufferGeometry,
  Color,
  DirectionalLight,
  Group,
  LineBasicMaterial,
  LineLoop,
  LineSegments,
  Mesh,
  MeshBasicMaterial,
  MeshLambertMaterial,
  PerspectiveCamera,
  Points,
  PointsMaterial,
  Scene,
  SphereGeometry,
  Vector3,
} from "three"
import type { Object3D, Texture } from "three"
import type { ConstellationColours } from "./colours"
import { earthTexture } from "./earthTexture"
import { writeScene } from "./frame"
import { MARK_SHAPES, MARK_SIZES_PX, markTexture } from "./marks"
import type { MarkKind } from "./marks"
import type {
  BeamPatternJson,
  ConstellationViewJson,
  GroundPlaceJson,
  SatelliteTrackJson,
} from "./types"

/** The size of a satellite's mark, in pixels of the page, at every distance. */
export const SATELLITE_MARK_PX = MARK_SIZES_PX.satellite
/** The size of a Feeder Station's mark, in pixels of the page. */
export const STATION_MARK_PX = MARK_SIZES_PX.station
/** The size of the park's mark, in pixels of the page. */
export const PARK_MARK_PX = MARK_SIZES_PX.park

/** How close to the park, in kilometres, the camera must stand for the view to offer the way to
 * the park's scene: near enough that the park's region fills the view. */
export const NEAR_PARK_KM = 1500

/** How many points draw the reach of one beam on the ground. */
export const BEAM_CIRCLE_POINTS = 32

/** How close to the park, in kilometres, the camera must stand for every beam of a satellite to
 * be drawn on the ground; beyond it each satellite's reach is drawn as one outline, since from
 * there the nineteen beams of each of a hundred satellites cannot be told apart. */
export const BEAM_DETAIL_KM = 2500

/** The most circles of beams drawn over the park at once while the view is near it. Every beam is
 * drawn for the satellites whose point on the ground below them lies nearest to the park — as
 * many as draw no more circles than this, eight satellites of nineteen beams — and the rest draw
 * nothing there: from so near their lines, one outline to a satellite or nineteen, cover the
 * ground they are drawn on. A satellite's beams are drawn whole or not at all, so the nearest
 * satellite is drawn however many it has. Far from the park every satellite the park sees keeps
 * its one outline. */
export const MOST_BEAM_CIRCLES_OVER_PARK = 152

/** How the reach of the beams is drawn: near the park every beam of the satellites nearest to it
 * ({@link MOST_BEAM_CIRCLES_OVER_PARK}), or far from it one outline to each satellite it sees. */
export type BeamDetail = "beams" | "footprint"

/** How far the camera stands from the Earth's centre to see one shell, in radii of that shell's
 * orbit: far enough that the whole orbit lies in the view, and no further. */
export const SHELL_VIEW_DISTANCES = 3.1

/** How far the camera stands from the Earth's centre to see the whole constellation, in radii
 * of its highest orbit. */
export const WHOLE_VIEW_DISTANCES = 3.4

/** How long a flight from one view to another takes, in seconds. */
export const FLIGHT_S = 1.1

/** How high above the park the camera of the park's region looks from, and how far to the south
 * of it, in kilometres: the park fills the lower part of the view and the sky above it the rest. */
const PARK_VIEW_HEIGHT_KM = 400
const PARK_VIEW_SOUTH_KM = 700

/** What the camera of the park's region looks at: a little above the park, so that the
 * satellites above it are in view too. */
const PARK_VIEW_TARGET_HEIGHT_KM = 60

/** The lowest a camera may stand above the ground, in kilometres. */
const LEAST_HEIGHT_KM = 0.5

/** The opacity of a shell's lines among the others, of the shell named alone, and of a shell
 * that is not the one named. */
const AMONG_OTHERS_OPACITY = 0.5
const NAMED_OPACITY = 0.9
const DIMMED_OPACITY = 0.12

/** The opacity of the lines of the beams' reach: faint, so that where many satellites cover the
 * ground the lines deepen without hiding it. */
const BEAM_REACH_OPACITY = 0.45

/** A view the console names, which puts the camera somewhere in particular. */
export type NamedView = "whole" | "shell" | "park"

/** Where the camera stands and what it looks at, in the scene's frame. */
export interface CameraPose {
  readonly position: Vector3
  readonly target: Vector3
}

/** Where a labelled place falls on the viewport, in pixels of the page. */
export interface LabelAnchor {
  readonly id: string
  readonly text: string
  readonly x: number
  readonly y: number
  /** False when the Earth is between the camera and the place, or the place is behind the camera. */
  readonly visible: boolean
}

/** One orbital shell's drawing: its lines, its satellites' marks, and what places them. */
interface ShellDrawing {
  readonly shellId: string
  readonly colour: Color
  readonly lines: Group
  readonly lineMaterial: LineBasicMaterial
  readonly points: Points
  readonly pointsMaterial: PointsMaterial
  readonly buffer: Float32Array
  readonly ids: readonly string[]
  readonly tracks: readonly SatelliteTrackJson[]
  readonly pattern: BeamPatternJson | undefined
  /** The reach of the beams of the shell's satellites, as it is drawn now. */
  readonly beams: LineSegments
  /** Its vertices, with room for what is drawn now; grown by `ensureBeamRoom` as more is seen. */
  beamBuffer: Float32Array
}

/** A mark on the ground with a label: a Feeder Station, or the park. */
interface GroundMark {
  readonly place: GroundPlaceJson
  readonly kind: MarkKind
  readonly points: Points
  readonly position: Vector3
}

/** One instant's place of a satellite, and how fast it moves, in the scene's frame. */
interface Sample {
  readonly position: Vector3
  readonly velocity: Vector3
}

/** A satellite the park sees at or above the least elevation of its shell's pattern, and where it
 * is now. */
interface SeenSatellite {
  readonly track: SatelliteTrackJson
  readonly sample: Sample
}

const AXIS_Y = new Vector3(0, 1, 0)

/**
 * The scene of one Constellation View.
 */
export class ConstellationScene {
  readonly scene = new Scene()
  readonly camera: PerspectiveCamera
  readonly earthRadiusKm: number

  private readonly data: ConstellationViewJson
  private readonly colours: ConstellationColours
  private readonly shells: ShellDrawing[] = []
  private readonly groundMarks: GroundMark[] = []
  private readonly parkPoint: Vector3
  private readonly drawn: Object3D[] = []
  private readonly textures: Texture[] = []

  private width = 1
  private height = 1
  private now = 0
  private pose: CameraPose
  private flight: { from: CameraPose; to: CameraPose; elapsed: number } | null = null
  private beamsDrawnFor = NaN
  private beamDetailNow: BeamDetail = "footprint"

  constructor(data: ConstellationViewJson, colours: ConstellationColours) {
    this.data = data
    this.colours = colours
    this.earthRadiusKm = data.earth_radius_m / 1000
    this.camera = new PerspectiveCamera(45, 1, 0.1, 2_000_000)
    this.scene.add(this.camera)
    this.drawEarth()
    for (const [index, summary] of shellSummaries(data).entries()) {
      this.shells.push(this.drawShell(summary.shellId, colours.shells[index % colours.shells.length] ?? new Color()))
    }
    this.parkPoint = writeGround(data.park.position_m)
    for (const station of data.feeder_stations) {
      this.groundMarks.push(this.drawGroundMark(station, "station", colours.station))
    }
    this.groundMarks.push(this.drawGroundMark(data.park, "park", colours.park))
    this.now = data.times_s[0] ?? 0
    this.pose = this.wholeView()
    this.applyPose()
    this.setTime(this.now)
  }

  // -- what the view is asked for --------------------------------------------------------

  /** Moves the satellites to where they are at ``seconds`` of the simulation, held to the span
   * the view was given. */
  setTime(seconds: number): void {
    const times = this.data.times_s
    const first = times[0] ?? 0
    const last = times[times.length - 1] ?? 0
    this.now = Math.min(Math.max(seconds, first), last)
    const { index, fraction } = this.sampleAt(this.now)
    for (const shell of this.shells) {
      const positions = shell.points.geometry.getAttribute("position") as BufferAttribute
      for (const [satellite, track] of shell.tracks.entries()) {
        const place = this.sampleOf(track, index, fraction).position
        shell.buffer[satellite * 3] = place.x
        shell.buffer[satellite * 3 + 1] = place.y
        shell.buffer[satellite * 3 + 2] = place.z
      }
      positions.needsUpdate = true
      // The planes of the shell turn with the Earth, from the first instant of the span to now.
      shell.lines.rotation.y = -(this.earthTurnAt(this.now) - this.earthTurnAt(first))
    }
    this.beamsDrawnFor = NaN
    this.refreshBeams()
    this.refreshGround()
  }

  /** The instant the scene stands at. */
  time(): number {
    return this.now
  }

  /** The ids of the satellites drawn, each once. */
  satelliteIds(): readonly string[] {
    return this.shells.flatMap((shell) => [...shell.ids])
  }

  /** Where the satellite ``id`` is drawn now, in the scene's frame; null when there is no such
   * satellite. */
  satellitePosition(id: string): Vector3 | null {
    for (const shell of this.shells) {
      const index = shell.ids.indexOf(id)
      if (index >= 0) {
        return new Vector3(shell.buffer[index * 3]!, shell.buffer[index * 3 + 1]!, shell.buffer[index * 3 + 2]!)
      }
    }
    return null
  }

  /** The satellites whose beams are drawn on the ground now, each once: the ones the park sees at
   * or above the least elevation of their shell's pattern and, near the park, only the nearest of
   * them ({@link MOST_BEAM_CIRCLES_OVER_PARK}). */
  satellitesWithBeams(): readonly string[] {
    const { index, fraction } = this.sampleAt(this.now)
    return this.beamsDrawnAt(index, fraction).flatMap((satellites) => satellites.map((seen) => seen.track.satellite_id))
  }

  /** How many vertices the reach of the beams is drawn with now, over every shell. */
  beamReachVertexCount(): number {
    return this.shells.reduce((sum, shell) => sum + shell.beams.geometry.drawRange.count, 0)
  }

  /** One vertex of the reach of the beams, counted over every shell, in the scene's frame. */
  beamReachPoint(vertex: number): Vector3 {
    let remaining = vertex
    for (const shell of this.shells) {
      const count = shell.beams.geometry.drawRange.count
      if (remaining < count) {
        return new Vector3(
          shell.beamBuffer[remaining * 3]!,
          shell.beamBuffer[remaining * 3 + 1]!,
          shell.beamBuffer[remaining * 3 + 2]!,
        )
      }
      remaining -= count
    }
    throw new RangeError(`the reach of the beams holds no vertex ${vertex}`)
  }

  /** Draws the reach of every beam of the satellites nearest to the park (``"beams"``), or of each
   * satellite the park sees as one outline (``"footprint"``). */
  showBeams(shown: boolean): void {
    for (const shell of this.shells) {
      shell.beams.visible = shown
    }
  }

  /** How the reach of the beams is drawn now. */
  beamDetail(): BeamDetail {
    return this.beamDetailNow
  }

  /** Chooses how the reach of the beams is drawn: every beam of the satellites nearest to the
   * park, or one outline to each satellite the park sees. */
  setBeamDetail(detail: BeamDetail): void {
    if (detail !== this.beamDetailNow) {
      this.beamDetailNow = detail
      this.beamsDrawnFor = NaN
      this.refreshBeams()
    }
  }

  /** The angle the orbits have turned through since the first instant of the span, in radians. */
  orbitTurnRad(): number {
    return -(this.shells[0]?.lines.rotation.y ?? 0)
  }

  /** Names one shell to stand out, or none: the others are dimmed until none is named again. */
  showShell(shellId: string | null): void {
    for (const shell of this.shells) {
      const dimmed = shellId !== null && shell.shellId !== shellId
      shell.pointsMaterial.opacity = dimmed ? DIMMED_OPACITY : 1
      shell.lineMaterial.opacity = dimmed ? DIMMED_OPACITY : shellId === null ? AMONG_OTHERS_OPACITY : NAMED_OPACITY
      ;(shell.beams.material as LineBasicMaterial).opacity = dimmed ? DIMMED_OPACITY : BEAM_REACH_OPACITY
    }
  }

  /** Shows the view named: the whole constellation, one shell (``shellId``), or the region of
   * the park. The camera flies there, unless ``fly`` is false and is to stand there at once — as
   * when a scene is drawn anew and the view was named before. */
  showView(view: NamedView, shellId?: string, fly = true): void {
    const to = this.poseOf(view, shellId)
    if (fly) {
      this.flyTo(to)
      return
    }
    this.flight = null
    this.pose = to
    this.applyPose()
  }

  /** Flies the camera to a pose over {@link FLIGHT_S}. */
  flyTo(to: CameraPose): void {
    this.flight = { from: this.pose, to, elapsed: 0 }
  }

  /** Carries a flight on by ``deltaS`` seconds; whether it is still flying. */
  advance(deltaS: number): boolean {
    const flight = this.flight
    if (flight === null) {
      return false
    }
    flight.elapsed += deltaS
    const turn = Math.min(flight.elapsed / FLIGHT_S, 1)
    const eased = turn * turn * (3 - 2 * turn)
    this.pose = {
      position: flight.from.position.clone().lerp(flight.to.position, eased),
      target: flight.from.target.clone().lerp(flight.to.target, eased),
    }
    this.applyPose()
    if (turn >= 1) {
      this.flight = null
    }
    return this.flight !== null
  }

  /** Whether the camera is still flying. */
  flying(): boolean {
    return this.flight !== null
  }

  /** Takes up the pose a control of the camera put it in, giving up any flight. */
  adoptCamera(position: Vector3, target: Vector3): void {
    this.flight = null
    this.pose = { position: position.clone(), target: target.clone() }
    this.applyPose()
  }

  /** The pose the camera is in. */
  poseOfCamera(): CameraPose {
    return { position: this.pose.position.clone(), target: this.pose.target.clone() }
  }

  /** Where the park stands, in the scene's frame. */
  parkPosition(): Vector3 {
    return this.parkPoint.clone()
  }

  /** Whether the camera is near enough to the park for the view to offer the way to its scene. */
  nearPark(): boolean {
    return this.camera.position.distanceTo(this.parkPoint) < NEAR_PARK_KM
  }

  /** Whether the Earth stands between the camera and ``point``. */
  isHiddenByEarth(point: Vector3): boolean {
    if (point.lengthSq() === 0) {
      return false
    }
    return point.clone().sub(this.camera.position).dot(point.clone().normalize()) >= 0
  }

  /** Where ``point`` falls on the viewport, in pixels of the page; null when it is behind the
   * camera or the viewport has no size. */
  project(point: Vector3): { x: number; y: number } | null {
    if (this.width <= 0 || this.height <= 0) {
      return null
    }
    const inView = point.clone().applyMatrix4(this.camera.matrixWorldInverse)
    if (inView.z >= -this.camera.near) {
      return null
    }
    const projected = point.clone().project(this.camera)
    return { x: ((projected.x + 1) / 2) * this.width, y: ((1 - projected.y) / 2) * this.height }
  }

  /** Where the labels of the ground's places fall now, and whether each may be shown. */
  labels(): readonly LabelAnchor[] {
    return this.groundMarks.map((mark) => {
      const at = this.project(mark.position)
      const hidden = this.isHiddenByEarth(mark.position)
      return {
        id: mark.place.place_id,
        text: mark.place.name,
        x: at?.x ?? 0,
        y: at?.y ?? 0,
        visible: !hidden && at !== null,
      }
    })
  }

  /** The shape a kind of mark is drawn in. */
  markShape(kind: MarkKind): string {
    return MARK_SHAPES[kind]
  }

  /** Fits the camera to a viewport of ``width`` by ``height`` pixels of the page. */
  resize(width: number, height: number): void {
    this.width = Math.max(0, width)
    this.height = Math.max(0, height)
    this.camera.aspect = this.width > 0 && this.height > 0 ? this.width / this.height : 1
    this.camera.updateProjectionMatrix()
  }

  /** Lets go of everything the scene drew. */
  dispose(): void {
    for (const object of this.drawn) {
      object.traverse((child) => {
        const geometry = (child as { geometry?: { dispose(): void } }).geometry
        geometry?.dispose()
        const material = (child as { material?: { dispose(): void; map?: Texture } }).material
        material?.map?.dispose()
        material?.dispose()
      })
    }
    for (const texture of this.textures) {
      texture.dispose()
    }
    this.scene.clear()
  }

  // -- how it is drawn ----------------------------------------------------------------

  /** The pose a named view is seen from. */
  private poseOf(view: NamedView, shellId?: string): CameraPose {
    if (view === "park") {
      const up = this.parkPoint.clone().normalize()
      const north = AXIS_Y.clone().sub(up.clone().multiplyScalar(up.y)).normalize()
      return {
        position: this.parkPoint
          .clone()
          .add(up.multiplyScalar(PARK_VIEW_HEIGHT_KM))
          .sub(north.multiplyScalar(PARK_VIEW_SOUTH_KM)),
        target: this.parkPoint.clone().add(this.parkPoint.clone().normalize().multiplyScalar(PARK_VIEW_TARGET_HEIGHT_KM)),
      }
    }
    const radius =
      view === "shell" && shellId !== undefined ? this.shellRadiusKm(shellId) : this.highestOrbitKm()
    const distances = view === "shell" ? SHELL_VIEW_DISTANCES : WHOLE_VIEW_DISTANCES
    // From above the park's side of the Earth, a little to its north, so that the park is in view.
    const direction = this.parkPoint
      .clone()
      .normalize()
      .add(new Vector3(0, 0.55, 0))
      .normalize()
    return { position: direction.multiplyScalar(radius * distances), target: new Vector3(0, 0, 0) }
  }

  private wholeView(): CameraPose {
    return this.poseOf("whole")
  }

  private applyPose(): void {
    this.camera.position.copy(this.pose.position)
    this.camera.lookAt(this.pose.target)
    this.camera.updateMatrixWorld()
    this.holdAboveGround()
    this.refreshGround()
  }

  /** Holds the camera above the ground after a control moved it: the camera is not let into
   * the Earth. */
  holdAboveGround(): void {
    const height = this.camera.position.length()
    if (height < this.earthRadiusKm + LEAST_HEIGHT_KM) {
      this.camera.position.setLength(this.earthRadiusKm + LEAST_HEIGHT_KM)
      this.pose = { position: this.camera.position.clone(), target: this.pose.target }
      this.camera.lookAt(this.pose.target)
      this.camera.updateMatrixWorld()
    }
  }

  private refreshGround(): void {
    for (const mark of this.groundMarks) {
      mark.points.visible = !this.isHiddenByEarth(mark.position)
    }
  }

  /** Which sample of the span ``seconds`` falls in, and how far into it. */
  private sampleAt(seconds: number): { index: number; fraction: number } {
    const times = this.data.times_s
    const last = Math.max(times.length - 2, 0)
    const index = Math.min(Math.max(Math.floor((seconds - (times[0] ?? 0)) / this.data.step_s), 0), last)
    const start = times[index] ?? 0
    const end = times[index + 1] ?? start + this.data.step_s
    return { index, fraction: end > start ? (seconds - start) / (end - start) : 0 }
  }

  /** How far the Earth has turned through at ``seconds``, between the instants the view was
   * given. */
  private earthTurnAt(seconds: number): number {
    const turns = this.data.earth_rotation_rad
    const { index, fraction } = this.sampleAt(seconds)
    const start = turns[index] ?? 0
    const end = turns[index + 1] ?? start
    return start + (end - start) * fraction
  }

  /** Where a satellite is now, and how fast it moves, in the scene's frame and per second. */
  private sampleOf(track: SatelliteTrackJson, index: number, fraction: number): Sample {
    const from = track.positions_m[index] ?? track.positions_m[0]!
    const to = track.positions_m[index + 1] ?? from
    const start = this.data.times_s[index] ?? 0
    const end = this.data.times_s[index + 1] ?? start + this.data.step_s
    const position = new Vector3(
      (from[0] + (to[0] - from[0]) * fraction) / 1000,
      (from[2] + (to[2] - from[2]) * fraction) / 1000,
      -(from[1] + (to[1] - from[1]) * fraction) / 1000,
    )
    const velocity = new Vector3(
      (to[0] - from[0]) / 1000,
      (to[2] - from[2]) / 1000,
      -(to[1] - from[1]) / 1000,
    ).divideScalar(Math.max(end - start, 1e-9))
    return { position, velocity }
  }

  /** The sine of the elevation at which the park sees a satellite at ``position``. */
  private elevationSine(position: Vector3): number {
    const up = this.parkPoint.clone().normalize()
    return position.clone().sub(this.parkPoint).normalize().dot(up)
  }

  private shellRadiusKm(shellId: string): number {
    const line = this.data.orbits.find((orbit) => orbit.shell_id === shellId)
    const point = line?.points_m[0]
    if (point === undefined) {
      return this.earthRadiusKm
    }
    return Math.hypot(point[0], point[1], point[2]) / 1000
  }

  /** The radius of the highest orbit of the constellation, in kilometres. */
  highestOrbitKm(): number {
    return Math.max(...this.data.orbits.map((orbit) => this.shellRadiusKm(orbit.shell_id)), this.earthRadiusKm)
  }

  private drawEarth(): void {
    const texture = earthTexture(this.colours.earthOcean, this.colours.earthLand)
    if (texture !== null) {
      this.textures.push(texture)
    }
    const earth = new Mesh(
      new SphereGeometry(this.earthRadiusKm, 128, 96),
      new MeshLambertMaterial({
        map: texture ?? null,
        // White multiplies the texture by nothing: the Earth is painted as the texture is.
        color: texture === null ? new Color(this.colours.earthOcean) : new Color(),
        polygonOffset: true,
        polygonOffsetFactor: 2,
        polygonOffsetUnits: 2,
      }),
    )
    earth.userData["part"] = "earth"
    const limb = new Mesh(
      new SphereGeometry(this.earthRadiusKm * 1.012),
      new MeshBasicMaterial({
        color: this.colours.limb,
        transparent: true,
        opacity: 0.22,
        side: BackSide,
        depthWrite: false,
      }),
    )
    limb.userData["part"] = "limb"
    // The lights are white, the renderer's own default: they light the tokens' colours and tint
    // none of them.
    const light = new DirectionalLight()
    light.intensity = 2.2
    light.position.set(-0.6, 0.7, 1)
    this.camera.add(light)
    const ambient = new AmbientLight()
    ambient.intensity = 1.4
    this.scene.add(earth, limb, ambient)
    this.drawn.push(earth, limb)
  }

  private drawShell(shellId: string, colour: Color): ShellDrawing {
    const tracks = this.data.satellites.filter((track) => track.shell_id === shellId)
    const lines = new Group()
    const lineMaterial = new LineBasicMaterial({ color: colour, transparent: true, opacity: AMONG_OTHERS_OPACITY })
    for (const orbit of this.data.orbits.filter((line) => line.shell_id === shellId)) {
      const buffer = new Float32Array(orbit.points_m.length * 3)
      orbit.points_m.forEach((point, index) => writeScene(point, buffer, index * 3))
      const geometry = new BufferGeometry()
      geometry.setAttribute("position", new BufferAttribute(buffer, 3))
      const line = new LineLoop(geometry, lineMaterial)
      line.userData["shellId"] = shellId
      lines.add(line)
    }
    const buffer = new Float32Array(tracks.length * 3)
    const geometry = new BufferGeometry()
    geometry.setAttribute("position", new BufferAttribute(buffer, 3))
    const texture = markTexture(MARK_SHAPES.satellite, colour, this.colours.outline)
    if (texture !== null) {
      this.textures.push(texture)
    }
    const pointsMaterial = new PointsMaterial({
      color: colour,
      size: SATELLITE_MARK_PX,
      sizeAttenuation: false,
      map: texture,
      alphaTest: 0.4,
      transparent: true,
      depthWrite: false,
    })
    const points = new Points(geometry, pointsMaterial)
    points.userData["markKind"] = "satellite"
    points.userData["shellId"] = shellId
    const group = new Group()
    group.add(lines, points)
    // The reach of the beams of the shell's satellites: one drawing, in the shell's colour, with
    // no room of its own until something is drawn in it (`ensureBeamRoom` gives it room for what
    // is drawn, whatever the pattern and the constellation call for).
    const beamBuffer = new Float32Array(0)
    const beamGeometry = new BufferGeometry()
    beamGeometry.setAttribute("position", new BufferAttribute(beamBuffer, 3))
    beamGeometry.setDrawRange(0, 0)
    const beams = new LineSegments(
      beamGeometry,
      new LineBasicMaterial({ color: colour, transparent: true, opacity: BEAM_REACH_OPACITY }),
    )
    beams.userData["part"] = "beamReach"
    beams.userData["shellId"] = shellId
    this.scene.add(group, beams)
    this.drawn.push(group, beams)
    return {
      shellId,
      colour,
      lines,
      lineMaterial,
      points,
      pointsMaterial,
      buffer,
      ids: tracks.map((track) => track.satellite_id),
      tracks,
      pattern: this.data.beams.find((beam) => beam.shell_id === shellId),
      beams,
      beamBuffer,
    }
  }

  private drawGroundMark(place: GroundPlaceJson, kind: MarkKind, colour: Color): GroundMark {
    const texture = markTexture(MARK_SHAPES[kind], colour, this.colours.outline)
    if (texture !== null) {
      this.textures.push(texture)
    }
    const geometry = new BufferGeometry()
    const position = writeGround(place.position_m)
    geometry.setAttribute("position", new BufferAttribute(new Float32Array([position.x, position.y, position.z]), 3))
    const points = new Points(
      geometry,
      new PointsMaterial({
        color: colour,
        size: MARK_SIZES_PX[kind],
        sizeAttenuation: false,
        map: texture,
        alphaTest: 0.4,
        transparent: true,
        depthTest: false,
        depthWrite: false,
      }),
    )
    points.renderOrder = 10
    points.userData["markKind"] = kind
    points.userData["placeId"] = place.place_id
    this.scene.add(points)
    this.drawn.push(points)
    return { place, kind, points, position }
  }

  /** The satellites of ``shell`` that the park sees at or above the least elevation of the
   * shell's pattern at the instant ``index`` and ``fraction`` name, and where each is. */
  private seenOf(shell: ShellDrawing, index: number, fraction: number): readonly SeenSatellite[] {
    const pattern = shell.pattern
    if (pattern === undefined) {
      return []
    }
    const least = Math.sin((pattern.min_elevation_deg * Math.PI) / 180)
    const seen: SeenSatellite[] = []
    for (const track of shell.tracks) {
      const sample = this.sampleOf(track, index, fraction)
      if (this.elevationSine(sample.position) >= least) {
        seen.push({ track, sample })
      }
    }
    return seen
  }

  /** Gives ``shell`` room for the reach of ``satellites`` satellites, each drawn with ``rings``
   * rings on the ground. The room follows what is drawn, so that it holds whatever beams the
   * pattern has and whatever satellites the park sees; once it has to grow it grows to twice its
   * size, so that satellites coming into view one after another do not have it made anew for each.
   * The drawing takes a new geometry and lets the old one go, and with it its buffer on the card. */
  private ensureBeamRoom(shell: ShellDrawing, satellites: number, rings: number): void {
    const vertices = satellites * rings * BEAM_CIRCLE_POINTS * 2
    if (vertices * 3 <= shell.beamBuffer.length) {
      return
    }
    const room = Math.max(vertices, (shell.beamBuffer.length * 2) / 3)
    const buffer = new Float32Array(room * 3)
    const geometry = new BufferGeometry()
    geometry.setAttribute("position", new BufferAttribute(buffer, 3))
    geometry.setDrawRange(0, 0)
    shell.beams.geometry.dispose()
    shell.beams.geometry = geometry
    shell.beamBuffer = buffer
  }

  /** The satellites whose beams are drawn on the ground at the instant ``index`` and ``fraction``
   * name, shell by shell: those the park sees at or above the least elevation of its shell's
   * pattern and, near the park, only the nearest of them. The nearest come first in each shell's
   * list, and a satellite the park does not see is in none of them. */
  private beamsDrawnAt(index: number, fraction: number): readonly (readonly SeenSatellite[])[] {
    const seen = this.shells.map((shell) => this.seenOf(shell, index, fraction))
    if (this.beamDetailNow !== "beams") {
      return seen
    }
    // Every satellite seen, nearest first by the ground between its point below and the park;
    // satellites equally near keep the order of the shells and of their place in each.
    const groundTo = (satellite: SeenSatellite): number =>
      this.parkPoint.angleTo(satellite.sample.position) * this.earthRadiusKm
    const order = seen.flatMap((satellites, shell) =>
      satellites.map((satellite, place) => ({ satellite, shell, distance: groundTo(satellite), place })),
    )
    order.sort((one, other) => one.distance - other.distance || one.shell - other.shell || one.place - other.place)
    const drawn: SeenSatellite[][] = this.shells.map(() => [])
    let circles = 0
    for (const { satellite, shell } of order) {
      const beams = this.shells[shell]?.pattern?.axes.length ?? 0
      // The nearest satellite is drawn however many beams it has; each one after it fits whole.
      if (circles > 0 && circles + beams > MOST_BEAM_CIRCLES_OVER_PARK) {
        break
      }
      drawn[shell]!.push(satellite)
      circles += beams
    }
    return drawn
  }

  /** Draws the reach of the beams of the satellites whose beams are drawn, on the ground, in the
   * colour of each satellite's shell (`beamsDrawnAt` says which they are). */
  private refreshBeams(): void {
    if (this.beamsDrawnFor === this.now) {
      return
    }
    this.beamsDrawnFor = this.now
    const { index, fraction } = this.sampleAt(this.now)
    const drawn = this.beamsDrawnAt(index, fraction)
    for (const [shellIndex, shell] of this.shells.entries()) {
      const pattern = shell.pattern
      const satellites = drawn[shellIndex] ?? []
      this.ensureBeamRoom(
        shell,
        satellites.length,
        pattern !== undefined && this.beamDetailNow === "beams" ? pattern.axes.length : 1,
      )
      const buffer = shell.beamBuffer
      let vertex = 0
      if (pattern !== undefined) {
        const halfAngle = (pattern.half_angle_deg * Math.PI) / 180
        const cosHalf = Math.cos(halfAngle)
        const sinHalf = Math.sin(halfAngle)
        for (const { sample } of satellites) {
          // The satellite's frame: towards the ground, along its motion, and across.
          const down = sample.position.clone().negate().normalize()
          if (this.beamDetailNow === "footprint") {
            // The reach of the whole pattern: a cone three spacings wide about the nadir, which
            // is where the outermost beams end.
            const ring = this.reachCircle(sample.position, down, Math.cos(3 * halfAngle), Math.sin(3 * halfAngle))
            vertex = writeRing(ring, buffer, vertex)
            continue
          }
          const along = sample.velocity.clone().sub(down.clone().multiplyScalar(sample.velocity.dot(down)))
          if (along.lengthSq() < 1e-12) {
            continue
          }
          along.normalize()
          const across = down.clone().cross(along)
          for (const axis of pattern.axes) {
            const boresight = down
              .clone()
              .multiplyScalar(axis[0])
              .add(along.clone().multiplyScalar(axis[1]))
              .add(across.clone().multiplyScalar(axis[2]))
              .normalize()
            vertex = writeRing(this.reachCircle(sample.position, boresight, cosHalf, sinHalf), buffer, vertex)
          }
        }
      }
      shell.beams.geometry.getAttribute("position").needsUpdate = true
      shell.beams.geometry.setDrawRange(0, vertex)
    }
  }

  /** The line where the cone of a beam about ``boresight`` meets the ground, as points on the
   * sphere from the satellite at ``satellite``; a point the cone would cast beyond the horizon
   * is left out, and the line breaks there. */
  private reachCircle(satellite: Vector3, boresight: Vector3, cosHalf: number, sinHalf: number): Vector3[] {
    const side = Math.abs(boresight.x) < 0.9 ? new Vector3(1, 0, 0) : new Vector3(0, 1, 0)
    const u = new Vector3().crossVectors(boresight, side).normalize()
    const w = new Vector3().crossVectors(boresight, u).normalize()
    const points: Vector3[] = []
    const radius = this.earthRadiusKm
    const offset = satellite.lengthSq() - radius * radius
    for (let step = 0; step < BEAM_CIRCLE_POINTS; step += 1) {
      const angle = (step / BEAM_CIRCLE_POINTS) * 2 * Math.PI
      const direction = boresight
        .clone()
        .multiplyScalar(cosHalf)
        .add(u.clone().multiplyScalar(sinHalf * Math.cos(angle)))
        .add(w.clone().multiplyScalar(sinHalf * Math.sin(angle)))
      const along = satellite.dot(direction)
      const discriminant = along * along - offset
      if (discriminant < 0) {
        continue
      }
      points.push(satellite.clone().add(direction.multiplyScalar(-along - Math.sqrt(discriminant))))
    }
    return points
  }
}

/** The shells of a view, in the order its constellation lists them, with the count of each. */
function shellSummaries(data: ConstellationViewJson): readonly { shellId: string; count: number }[] {
  const counts = new Map<string, number>()
  for (const track of data.satellites) {
    counts.set(track.shell_id, (counts.get(track.shell_id) ?? 0) + 1)
  }
  const order: string[] = []
  for (const orbit of data.orbits) {
    if (!order.includes(orbit.shell_id)) {
      order.push(orbit.shell_id)
    }
  }
  for (const shellId of counts.keys()) {
    if (!order.includes(shellId)) {
      order.push(shellId)
    }
  }
  return order.map((shellId) => ({ shellId, count: counts.get(shellId) ?? 0 }))
}

/** Writes ``ring`` into ``buffer`` from ``vertex`` as the lines between its points, closed from
 * its last point to its first, and answers the vertex after it. The buffer holds room for the
 * ring (`ensureBeamRoom`). */
function writeRing(ring: readonly Vector3[], buffer: Float32Array, vertex: number): number {
  for (let point = 0; point < ring.length; point += 1) {
    vertex = writeVertex(ring[point]!, buffer, vertex)
    vertex = writeVertex(ring[(point + 1) % ring.length]!, buffer, vertex)
  }
  return vertex
}

/** Writes ``point`` into ``buffer`` at ``vertex`` and answers the vertex after it. */
function writeVertex(point: Vector3, buffer: Float32Array, vertex: number): number {
  buffer[vertex * 3] = point.x
  buffer[vertex * 3 + 1] = point.y
  buffer[vertex * 3 + 2] = point.z
  return vertex + 1
}

/** A place on the ground, in the scene's frame. */
function writeGround(position: readonly [number, number, number]): Vector3 {
  return new Vector3(position[0] / 1000, position[2] / 1000, -position[1] / 1000)
}
