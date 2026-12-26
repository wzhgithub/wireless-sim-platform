/**
 * The bodies a node is given when the camera is near it. Far off, a node is its mark — a dot, a
 * square, a lens — at a size in pixels; near by, a body stands under the mark and says by its
 * shape what the node is: a person walking with a phone, a car, a camera on its pole, a drone,
 * a robot dog. The reference pages draw their bodies so too, and only near by.
 *
 * Every body of one kind is one instanced drawing, so that the bodies cost a handful of drawings
 * however many nodes are near. A body takes the colour of its station, quietened, so that it
 * belongs to the mark above it. The bodies are drawn from the scene's own solids; nothing is
 * loaded. They cast no shadow: the sun's shadow map is drawn once for the place, and a body that
 * moves would have it drawn every frame.
 */

import { BoxGeometry, BufferGeometry, Color, CylinderGeometry, Group, IcosahedronGeometry, InstancedMesh, Matrix4, MeshLambertMaterial } from "three"
import type { Vector3 } from "three"
import { mergeGeometries } from "three/examples/jsm/utils/BufferGeometryUtils.js"
import type { SceneNode } from "../shared/twinScene"

/** The grey a body's colour is quietened with. */
const GREY = new Color("#d9d7d0")

/**
 * How high a drone's figure is built over its origin, in metres: a walker's height over the
 * ground. Every other figure stands on the ground at its origin.
 */
export const DRONE_FLIGHT_M = 1.5

/** The kinds of body a node can be given. */
export type BodyKind = "pedestrian" | "vehicle" | "camera" | "drone" | "robot_dog" | "other"

/** The body a terminal is given, by its type. */
export function bodyKindOf(node: SceneNode): BodyKind | null {
  if (node.kind !== "terminal") {
    return null
  }
  switch (node.terminalType) {
    case "pedestrian":
      return "pedestrian"
    case "vehicle":
      return "vehicle"
    case "fixed_camera":
    case "camera":
      return "camera"
    case "uav":
      return "drone"
    case "robot_dog":
      return "robot_dog"
    default:
      return "other"
  }
}

/** A box moved to where it stands in a body: centred on `at`, with its size. */
function part(size: readonly [number, number, number], at: readonly [number, number, number], turnY = 0): BufferGeometry {
  const geometry = new BoxGeometry(...size)
  if (turnY !== 0) {
    geometry.rotateY(turnY)
  }
  geometry.translate(...at)
  return geometry
}

/** A cylinder of radius `radius` and height `height` standing from `base` up. */
function pole(radius: number, height: number, base: number): BufferGeometry {
  const geometry = new CylinderGeometry(radius, radius, height, 8)
  geometry.translate(0, base + height / 2, 0)
  return geometry
}

/** A ball of radius `radius` centred at `at`. */
function ball(radius: number, at: readonly [number, number, number]): BufferGeometry {
  const geometry = new IcosahedronGeometry(radius, 1)
  geometry.translate(...at)
  return geometry
}

/** The solids of one kind of body, merged into one geometry that stands on the ground at the origin, facing north. */
function bodyGeometry(kind: BodyKind): BufferGeometry {
  const parts: BufferGeometry[] = []
  switch (kind) {
    case "pedestrian":
      // Legs, a torso in a jacket, a head, and an arm held up with a phone in the hand.
      parts.push(part([0.16, 0.8, 0.2], [-0.11, 0.4, 0]), part([0.16, 0.8, 0.2], [0.11, 0.4, 0]), part([0.44, 0.6, 0.26], [0, 1.1, 0]))
      parts.push(ball(0.13, [0, 1.58, 0.02]))
      parts.push(part([0.1, 0.1, 0.5], [0.26, 1.36, 0.22], 0))
      parts.push(part([0.07, 0.08, 0.14], [0.26, 1.42, 0.46]))
      break
    case "vehicle":
      // A car: its body, a cabin set towards the back, and a roof.
      parts.push(part([1.8, 0.6, 4.2], [0, 0.55, 0]), part([1.6, 0.5, 2.2], [0, 1.1, -0.35]))
      break
    case "camera":
      // A pole with a camera's head on it, looking a little down the street.
      parts.push(pole(0.07, 4.2, 0), part([0.3, 0.26, 0.62], [0, 4.3, 0.18]))
      break
    case "drone": {
      // A drone flying a walker's height over its origin: a body, four arms and their rotors.
      parts.push(part([0.5, 0.14, 0.5], [0, DRONE_FLIGHT_M, 0]))
      const arms: readonly (readonly [number, number])[] = [
        [0.5, 0.5],
        [-0.5, 0.5],
        [0.5, -0.5],
        [-0.5, -0.5],
      ]
      for (const [x, z] of arms) {
        parts.push(part([0.06, 0.05, 0.75], [x / 2, DRONE_FLIGHT_M, z / 2], Math.atan2(x, z)))
        parts.push(new CylinderGeometry(0.26, 0.26, 0.03, 12).translate(x, DRONE_FLIGHT_M + 0.04, z))
      }
      break
    }
    case "robot_dog": {
      // A low body on four legs, with its head forward.
      parts.push(part([0.3, 0.26, 0.76], [0, 0.52, 0]), part([0.2, 0.16, 0.26], [0, 0.62, 0.5]))
      const legs: readonly (readonly [number, number])[] = [
        [0.13, 0.27],
        [-0.13, 0.27],
        [0.13, -0.27],
        [-0.13, -0.27],
      ]
      for (const [x, z] of legs) {
        parts.push(part([0.07, 0.4, 0.09], [x, 0.2, z]))
      }
      break
    }
    default:
      parts.push(part([0.8, 0.8, 0.8], [0, 0.4, 0]))
  }
  // A box and a cylinder keep a corner once and list their faces by its number; a ball lists a
  // corner for every face. The two kinds are not merged as they stand, so every part is brought to
  // the ball's kind first: a corner for every face.
  const corners = parts.map((piece): BufferGeometry => (piece.index === null ? piece : piece.toNonIndexed()))
  const merged = mergeGeometries(corners, false)
  for (const piece of parts) {
    piece.dispose()
  }
  for (const [index, piece] of corners.entries()) {
    if (piece !== parts[index]) {
      piece.dispose()
    }
  }
  if (merged === null) {
    // Nothing to draw the figure with: one box stands for it, so that the node is not lost.
    return new BoxGeometry(0.8, 0.8, 0.8).translate(0, 0.4, 0)
  }
  return merged
}

const KINDS: readonly BodyKind[] = ["pedestrian", "vehicle", "camera", "drone", "robot_dog", "other"]

/** How many bodies of each kind a layer holds to begin with; it is made again, to hold twice as many, when more are wanted. */
const LEAST_BODIES = 16

/** How much of its station's colour a body takes: the rest is a quiet grey, so that the mark above it leads. */
const COLOUR_SHARE = 0.55

/** A body to draw: the node's kind, where it stands, its colour, and which way it faces. */
export interface BodyEntry {
  readonly id: string
  readonly kind: BodyKind
  /** The point the figure is built from: the ground it stands on, or — a drone's — the point it flies from. */
  readonly at: Vector3
  readonly colour: string
  /** Its turn about the vertical, in degrees clockwise from the place's north. */
  readonly headingDeg: number
}

/** The bodies of the nodes near the camera, one instanced drawing for each kind. */
export class BodyLayer {
  readonly group = new Group()
  #layers = new Map<BodyKind, InstancedMesh>()
  readonly #shown = new Set<string>()
  readonly #origins = new Map<string, Vector3>()
  readonly #scratch = new Matrix4()
  readonly #tint = new Color()

  constructor() {
    this.group.name = "bodies"
    for (const kind of KINDS) {
      this.#layers.set(kind, this.#make(kind, LEAST_BODIES))
    }
  }

  #make(kind: BodyKind, count: number): InstancedMesh {
    const mesh = new InstancedMesh(bodyGeometry(kind), new MeshLambertMaterial({ color: "#ffffff" }), count)
    mesh.name = `bodies-${kind}`
    mesh.count = 0
    mesh.frustumCulled = false
    mesh.castShadow = false
    mesh.receiveShadow = true
    this.group.add(mesh)
    return mesh
  }

  /** The ids of the nodes a body is drawn for now. */
  shownIds(): string[] {
    return [...this.#shown]
  }

  /** The point of the scene the body of a node is built from, as it is drawn now; null where the node has no body. */
  originOf(id: string): Vector3 | null {
    return this.#origins.get(id) ?? null
  }

  /** Draws a body for each entry within `range` of `centre`, and for no other. */
  set(bodies: readonly BodyEntry[], centre: Vector3, range: number): void {
    this.#shown.clear()
    this.#origins.clear()
    for (const [kind, layer] of this.#layers) {
      const near = bodies.filter((body) => body.kind === kind && body.at.distanceTo(centre) <= range)
      let mesh = layer
      if (near.length > mesh.instanceMatrix.count) {
        // More bodies of this kind than the drawing holds: it is made again, to hold twice as many.
        this.group.remove(mesh)
        mesh.geometry = new BufferGeometry()
        mesh.dispose()
        mesh = this.#make(kind, Math.max(near.length, mesh.instanceMatrix.count * 2))
        this.#layers.set(kind, mesh)
      }
      near.forEach((body, index) => {
        this.#scratch.makeRotationY(-(body.headingDeg * Math.PI) / 180)
        this.#scratch.setPosition(body.at)
        mesh.setMatrixAt(index, this.#scratch)
        this.#origins.set(body.id, body.at)
        // The body faces the place's north unturned; its turn about the vertical is clockwise seen from above.
        this.#tint.set(body.colour).lerp(GREY, 1 - COLOUR_SHARE)
        mesh.setColorAt(index, this.#tint)
        this.#shown.add(body.id)
      })
      mesh.count = near.length
      mesh.instanceMatrix.needsUpdate = true
      if (mesh.instanceColor !== null) {
        mesh.instanceColor.needsUpdate = true
      }
    }
  }

  /** Lets the drawings go. */
  dispose(): void {
    for (const layer of this.#layers.values()) {
      layer.geometry.dispose()
      layer.dispose()
    }
    this.#layers.clear()
    this.group.clear()
  }
}
