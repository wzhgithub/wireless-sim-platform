/**
 * The sky over the place and the light that falls on it: a sky that is a gradient from the
 * colour of the horizon to the colour overhead, a sun that casts shadows, and the light the sky
 * and the ground give from every side. The distance fades into the colour of the sky at its
 * horizon, so that the far side of a place and what stands beyond it melt into the sky rather
 * than ending at an edge.
 *
 * Nothing here is loaded. The sky is a shade the scene's own shader works out for each point.
 */

import { BackSide, Color, DirectionalLight, Fog, HemisphereLight, Mesh, ShaderMaterial, SphereGeometry, Vector3 } from "three"
import type { PerspectiveCamera, Scene } from "three"
import { PLACE_COLOURS, SUN } from "./placeColours"
import type { PlaceColours } from "./placeColours"

/** The sun's direction from the place, in the scene's axes: up, and towards where the sun stands. */
export function sunDirectionWorld(bearingDeg: number = SUN.bearingDeg, elevationDeg: number = SUN.elevationDeg): Vector3 {
  const bearing = (bearingDeg * Math.PI) / 180
  const elevation = (elevationDeg * Math.PI) / 180
  // The venue's north is the scene's −z.
  return new Vector3(Math.cos(elevation) * Math.sin(bearing), Math.sin(elevation), -Math.cos(elevation) * Math.cos(bearing)).normalize()
}

/** The sky and the lights of a scene, and the fog the distance fades into. */
export class SkyAndLight {
  readonly sun: DirectionalLight
  /** The light the sky gives from above and the ground from below: what a shadow is lit by. */
  readonly skylight: HemisphereLight
  readonly sky: Mesh
  readonly fog: Fog
  readonly #dome: ShaderMaterial
  readonly #scene: Scene

  constructor(scene: Scene, colours: PlaceColours = PLACE_COLOURS, shadowMapSize = 2048) {
    this.#scene = scene
    const horizon = new Color(colours.horizon)
    const zenith = new Color(colours.zenith)
    this.#dome = new ShaderMaterial({
      uniforms: { horizon: { value: horizon }, zenith: { value: zenith }, ground: { value: new Color(colours.beyond) } },
      vertexShader: `
        varying float vHeight;
        void main() {
          // How high over the horizon each point of the sky is, as a share of the dome's radius.
          vHeight = normalize(position).y;
          gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
        }
      `,
      fragmentShader: `
        uniform vec3 horizon;
        uniform vec3 zenith;
        uniform vec3 ground;
        varying float vHeight;
        void main() {
          // Below the horizon the sky sinks into the colour of the ground beyond the place. The
          // step's edges rise from the first to the second, as GLSL asks: the other way round, it
          // leaves the result undefined.
          float below = 1.0 - smoothstep(-0.2, 0.0, vHeight);
          vec3 colour = vHeight < 0.0 ? mix(horizon, ground, below) : mix(horizon, zenith, pow(smoothstep(0.0, 0.9, vHeight), 0.7));
          gl_FragColor = vec4(colour, 1.0);
          #include <tonemapping_fragment>
          #include <colorspace_fragment>
        }
      `,
      side: BackSide,
      depthWrite: false,
      fog: false,
    })
    this.sky = new Mesh(new SphereGeometry(1, 32, 16), this.#dome)
    this.sky.name = "sky"
    this.sky.frustumCulled = false
    this.sky.renderOrder = -10
    scene.add(this.sky)

    // The sun: a directional light that casts shadows, standing where the place's sun does. Its
    // edge is spread over a few texels of the shadow map, so that it reads soft and not cut out.
    this.sun = new DirectionalLight(new Color(colours.sun), 1.6)
    this.sun.castShadow = true
    this.sun.shadow.mapSize.set(shadowMapSize, shadowMapSize)
    this.sun.shadow.bias = -0.0004
    this.sun.shadow.normalBias = 0.8
    this.sun.shadow.radius = 3
    scene.add(this.sun, this.sun.target)

    // The light the sky gives from above and the ground from below. It stands to the sun's as
    // four to five: a shadow keeps most of the colour of what it falls on, and reads as the
    // street's own blue-grey rather than as a hole, as the reference page's shadows do.
    this.skylight = new HemisphereLight(new Color(colours.skyLight), new Color(colours.groundLight), 1.3)
    scene.add(this.skylight)

    // The distance fades into the colour of the sky at its horizon.
    this.fog = new Fog(horizon.clone(), 1000, 3000)
    scene.fog = this.fog
    scene.background = null
  }

  /** The colour the distance fades into: the sky's at its horizon, as the page writes it. */
  horizonHex(): string {
    return `#${this.fog.color.getHexString()}`
  }

  /** The colour of the sky straight overhead, as the page writes it. */
  zenithHex(): string {
    return `#${(this.#dome.uniforms["zenith"]?.value as Color).getHexString()}`
  }

  /** Where the sun stands, in the scene's axes. */
  sunDirection(): Vector3 {
    return sunDirectionWorld()
  }

  /**
   * Keeps the sky around the camera and sets where the fade begins and ends by how far the
   * camera stands from what it looks at: a view from across a park fades its far side into the
   * sky, and a view from a street above it fades nothing it can see.
   */
  follow(camera: PerspectiveCamera, target: Vector3, reach: number): void {
    this.sky.position.copy(camera.position)
    this.sky.scale.setScalar(Math.max(reach * 6, 1000))
    const distance = camera.position.distanceTo(target)
    this.fog.near = Math.max(distance * 1.0, 10)
    this.fog.far = Math.max(distance * 2.6 + reach * 0.12, 60)
  }

  /**
   * Aims the sun's shadows at a stretch of the place: the shadow camera is fitted to a square
   * of `radius` about `centre`, so that near the camera the shadows are as fine as the shadow
   * map can make them, and over the whole place they still cover all of it.
   */
  focus(centre: Vector3, radius: number, direction: Vector3): void {
    const half = radius * 1.25
    const camera = this.sun.shadow.camera
    camera.left = -half
    camera.right = half
    camera.top = half
    camera.bottom = -half
    camera.near = 1
    camera.far = radius * 8
    camera.updateProjectionMatrix()
    this.sun.target.position.copy(centre)
    this.sun.position.copy(centre).addScaledVector(direction, radius * 3)
    this.sun.target.updateMatrixWorld()
  }

  /** Takes the sky, the sun and the sky's light out of the scene, and lets what they held go. */
  dispose(): void {
    this.#scene.remove(this.sky, this.sun, this.sun.target, this.skylight)
    this.sky.geometry.dispose()
    this.#dome.dispose()
    this.sun.shadow.map?.dispose()
  }
}
