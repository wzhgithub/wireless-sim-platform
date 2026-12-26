import { LineLoop, LineSegments, Points, Vector3 } from "three"
import type { LineBasicMaterial, PointsMaterial } from "three"
import type { MarkKind } from "./marks"
import { describe, expect, it } from "vitest"
import { coloursFromTokens } from "./colours"
import {
  HIGH_SHELL_ALTITUDE_M,
  HIGH_SHELL_ID,
  LOW_SHELL_ALTITUDE_M,
  LOW_SHELL_ID,
  OVERHEAD_S,
  OVERHEAD_SATELLITE_ID,
  crowdedViewFixture,
  lowSatelliteId,
  viewFixture,
} from "./fixtures"
import type { ConstellationViewJson } from "./types"
import { toScene } from "./frame"
import {
  BEAM_CIRCLE_POINTS,
  MOST_BEAM_CIRCLES_OVER_PARK,
  NEAR_PARK_KM,
  PARK_MARK_PX,
  SATELLITE_MARK_PX,
  SHELL_VIEW_DISTANCES,
  STATION_MARK_PX,
  WHOLE_VIEW_DISTANCES,
  ConstellationScene,
} from "./ConstellationScene"

/** A palette whose every colour is a token's value, read through the names the scene asks by. */
const TOKENS: Readonly<Record<string, string>> = {
  "--info": "#010203",
  "--control": "#040506",
  "--success": "#070809",
  "--warning": "#0a0b0c",
  "--destructive": "#0d0e0f",
  "--muted": "#111213",
  "--muted-foreground": "#141516",
  "--background": "#171819",
}
const colours = coloursFromTokens((name) => TOKENS[name] ?? null)

const data: ConstellationViewJson = viewFixture()

function rigOf(): ConstellationScene {
  const rig = new ConstellationScene(data, colours)
  rig.resize(800, 600)
  return rig
}

/** Every orbit line in the scene, in whichever group it stands. */
function linesOf(rig: ConstellationScene): LineLoop[] {
  const found: LineLoop[] = []
  rig.scene.traverse((object) => {
    if (object instanceof LineLoop) {
      found.push(object)
    }
  })
  return found
}

/** The points of the scene that are marks of ``kind``, in whichever group they stand. */
function marksOf(rig: ConstellationScene, kind: MarkKind): Points[] {
  const found: Points[] = []
  rig.scene.traverse((object) => {
    if (object instanceof Points && object.userData["markKind"] === kind) {
      found.push(object)
    }
  })
  return found
}

/** The lines of the scene that are the reach of the beams, in whichever group they stand. */
function beamsOf(rig: ConstellationScene): LineSegments[] {
  const found: LineSegments[] = []
  rig.scene.traverse((object) => {
    if (object instanceof LineSegments && object.userData["part"] === "beamReach") {
      found.push(object)
    }
  })
  return found
}

/** The points of the scene that are marks, in whichever group they stand. */
function allMarks(rig: ConstellationScene): Points[] {
  const found: Points[] = []
  rig.scene.traverse((object) => {
    if (object instanceof Points) {
      found.push(object)
    }
  })
  return found
}

/** Flies a view's flight to its end, as frames go by. */
function settle(rig: ConstellationScene): void {
  for (let frame = 0; frame < 400 && rig.advance(1 / 60); frame += 1) {
    // A flight is over in a second or so.
  }
}

const distanceFromEarth = (rig: ConstellationScene): number => rig.camera.position.length()

describe("the Constellation View's scene", () => {
  it("holds one mark to a satellite of the data, and each satellite once", () => {
    const rig = rigOf()

    expect([...rig.satelliteIds()].sort()).toEqual(
      data.satellites.map((satellite) => satellite.satellite_id).sort(),
    )
    // The marks are the points of the scene: as many as there are satellites, and no more.
    const marks = marksOf(rig, "satellite")
    const count = marks.reduce((sum, points) => sum + points.geometry.getAttribute("position").count, 0)
    expect(count).toBe(data.satellites.length)
  })

  it("keeps the size of its marks in pixels, however far the camera is from them", () => {
    const rig = rigOf()

    const sizesOf = (kind: MarkKind): number[] =>
      marksOf(rig, kind).map((points) => {
        const material = points.material as PointsMaterial
        expect(material.sizeAttenuation).toBe(false)
        return material.size
      })

    rig.showView("whole")
    settle(rig)
    const far = { satellite: sizesOf("satellite"), station: sizesOf("station"), park: sizesOf("park") }
    rig.showView("park")
    settle(rig)
    const near = { satellite: sizesOf("satellite"), station: sizesOf("station"), park: sizesOf("park") }

    // The lower shell and the higher one each have their own marks; all are of one size to a kind.
    expect(far.satellite.length).toBe(2)
    expect(far).toEqual(near)
    expect([...new Set(far.satellite)]).toEqual([SATELLITE_MARK_PX])
    expect(far.station).toEqual([STATION_MARK_PX])
    expect(far.park).toEqual([PARK_MARK_PX])
  })

  it("tells the kinds of mark apart by their shape as well as by their colour", () => {
    const rig = rigOf()

    const kinds: readonly MarkKind[] = ["satellite", "station", "park"]
    const shapes = kinds.map((kind) => rig.markShape(kind))
    expect(new Set(shapes).size).toBe(3)

    const colourOf = (kind: MarkKind): number =>
      (marksOf(rig, kind)[0]?.material as PointsMaterial).color.getHex()
    // Every colour is the value of a token, read by its name: a satellite of the lower shell in
    // the first shell's colour, a station in the colour of a station and the park in its own.
    expect(colourOf("satellite")).toBe(0x010203)
    expect(colourOf("station")).toBe(0x070809)
    expect(colourOf("park")).toBe(0x0a0b0c)
  })

  it("moves a satellite along the data it was given as time moves", () => {
    const rig = rigOf()
    const satellite = data.satellites.find((track) => track.satellite_id === lowSatelliteId(0))
    if (satellite === undefined) {
      throw new Error("no satellite in the fixture")
    }

    const drawnAt = (seconds: number): Vector3 => {
      rig.setTime(seconds)
      const drawn = rig.satellitePosition(satellite.satellite_id)
      if (drawn === null) {
        throw new Error("the satellite is not drawn")
      }
      return drawn
    }

    expect(drawnAt(0).distanceTo(toScene(satellite.positions_m[0]!))).toBeLessThan(2e-3)
    expect(drawnAt(20).distanceTo(toScene(satellite.positions_m[2]!))).toBeLessThan(2e-3)
    // Between two instants the satellite is drawn on the way from one place to the other.
    const halfway = new Vector3()
      .add(toScene(satellite.positions_m[2]!))
      .add(toScene(satellite.positions_m[3]!))
      .multiplyScalar(0.5)
    expect(drawnAt(25).distanceTo(halfway)).toBeLessThan(2e-3)
    // Outside the span it stays at the span's ends.
    expect(drawnAt(-5).distanceTo(toScene(satellite.positions_m[0]!))).toBeLessThan(2e-3)
    expect(drawnAt(999).distanceTo(toScene(satellite.positions_m[3]!))).toBeLessThan(2e-3)
    expect(rig.time()).toBe(30)
  })

  it("draws every orbit as a line of positions, turning with the Earth as time moves", () => {
    const rig = rigOf()

    const lines = linesOf(rig)
    expect(lines).toHaveLength(data.orbits.length)
    const radius = data.earth_radius_m / 1000 + LOW_SHELL_ALTITUDE_M / 1000
    const positions = lines[0]!.geometry.getAttribute("position")
    for (let index = 0; index < (positions?.count ?? 0); index += 1) {
      const point = new Vector3().fromBufferAttribute(positions!, index)
      expect(point.length()).toBeCloseTo(radius, 3)
    }
    // At the first instant a line passes through the satellites of its plane.
    rig.setTime(0)
    const satellite = rig.satellitePosition(lowSatelliteId(0))
    expect(satellite?.length()).toBeCloseTo(radius, 3)
    expect(rig.orbitTurnRad()).toBeCloseTo(0, 9)
    // The Earth turns under the orbit, and the line with it.
    rig.setTime(30)
    expect(rig.orbitTurnRad()).toBeCloseTo(data.earth_rotation_rad[3]! - data.earth_rotation_rad[0]!, 12)
    expect(rig.orbitTurnRad()).toBeGreaterThan(0)
  })

  it("changes the camera when a view is named", () => {
    const rig = rigOf()
    const lowRadius = (data.earth_radius_m + LOW_SHELL_ALTITUDE_M) / 1000
    const highRadius = (data.earth_radius_m + HIGH_SHELL_ALTITUDE_M) / 1000

    rig.showView("whole")
    settle(rig)
    const whole = distanceFromEarth(rig)
    rig.showView("shell", LOW_SHELL_ID)
    settle(rig)
    const lowShell = distanceFromEarth(rig)
    rig.showView("shell", HIGH_SHELL_ID)
    settle(rig)
    const highShell = distanceFromEarth(rig)

    // The whole constellation is seen from beyond its highest orbit, far enough to take that
    // orbit in; one shell from as far again as its own orbit needs, and no further.
    expect(whole / highRadius).toBeCloseTo(WHOLE_VIEW_DISTANCES, 3)
    expect(highShell / highRadius).toBeCloseTo(SHELL_VIEW_DISTANCES, 3)
    expect(lowShell / lowRadius).toBeCloseTo(SHELL_VIEW_DISTANCES, 3)
    expect(whole).toBeGreaterThan(lowShell)
    expect(highShell).toBeGreaterThan(lowShell)
  })

  it("looks down on the park from the region of the park when that view is named", () => {
    const rig = rigOf()
    const park = toScene(data.park.position_m)

    rig.showView("park")
    settle(rig)

    const camera = rig.camera.position
    // Above the ground, near the park, and looking at it.
    expect(camera.length()).toBeGreaterThan(data.earth_radius_m / 1000)
    expect(camera.distanceTo(park)).toBeLessThan(NEAR_PARK_KM)
    const toPark = park.clone().sub(camera)
    const forward = new Vector3()
    rig.camera.getWorldDirection(forward)
    expect(forward.dot(toPark.normalize())).toBeGreaterThan(0.9)
  })

  it("flies to a named view over a few frames rather than at once", () => {
    const rig = rigOf()
    rig.showView("whole")
    settle(rig)
    const before = rig.camera.position.clone()

    rig.showView("park")

    expect(rig.advance(1 / 60)).toBe(true)
    expect(rig.camera.position.equals(before)).toBe(false)
    expect(rig.nearPark()).toBe(false)
    settle(rig)
    expect(rig.nearPark()).toBe(true)
  })

  it("offers the way to the park's scene only when the view is close enough to the park", () => {
    const rig = rigOf()
    const park = toScene(data.park.position_m)

    rig.showView("whole")
    settle(rig)
    expect(rig.nearPark()).toBe(false)

    rig.flyTo({ position: park.clone().multiplyScalar(1.2), target: park.clone() })
    settle(rig)
    expect(rig.nearPark()).toBe(true)

    // Far from the park, even if close to the Earth, is not near it.
    rig.flyTo({ position: park.clone().multiplyScalar(-1.2), target: park.clone().multiplyScalar(-1) })
    settle(rig)
    expect(rig.nearPark()).toBe(false)
  })

  it("says where a place on the ground is drawn, and when the Earth hides it", () => {
    const rig = rigOf()
    const park = toScene(data.park.position_m)

    rig.showView("park")
    settle(rig)
    const seen = rig.project(park)
    expect(seen).not.toBeNull()
    expect(seen?.x).toBeGreaterThan(0)
    expect(seen?.x).toBeLessThan(800)
    expect(seen?.y).toBeGreaterThan(0)
    expect(seen?.y).toBeLessThan(600)
    expect(rig.isHiddenByEarth(park)).toBe(false)

    // From the whole constellation, the camera looks at the park's side of the Earth; a place
    // on the other side is hidden by it.
    rig.showView("whole")
    settle(rig)
    expect(rig.isHiddenByEarth(park.clone().multiplyScalar(-1))).toBe(true)
  })

  it("labels the park and the feeder stations where they are drawn, and not when the Earth hides them", () => {
    const rig = rigOf()

    rig.showView("whole")
    settle(rig)
    const labels = rig.labels()
    expect(labels.map((label) => label.id)).toEqual(["feeder-1", "park"])
    expect(labels.find((label) => label.id === "park")?.text).toBe("园区")
    expect(labels.every((label) => label.visible)).toBe(true)

    // Seen from the far side of the Earth, the labels are there but not shown.
    const antipode = toScene(data.park.position_m).multiplyScalar(-1.2)
    rig.flyTo({ position: antipode, target: antipode.clone().multiplyScalar(0.9) })
    settle(rig)
    expect(rig.labels().map((label) => label.visible)).toEqual([false, false])
  })

  it("draws the reach of the beams on the ground of the satellites the park can see, and of no others", () => {
    const rig = rigOf()
    const earthRadius = data.earth_radius_m / 1000

    rig.setTime(OVERHEAD_S)
    // The satellite directly above the park has its beams drawn; the lower shell's satellites
    // are below the park's horizon at that instant, and have none drawn.
    expect(rig.satellitesWithBeams()).toContain(OVERHEAD_SATELLITE_ID)
    expect(rig.satellitesWithBeams()).not.toContain(lowSatelliteId(0))

    // Seen from the whole constellation, each satellite's reach is one outline on the ground.
    expect(rig.beamDetail()).toBe("footprint")
    const satellites = rig.satellitesWithBeams().length
    expect(rig.beamReachVertexCount()).toBe(satellites * BEAM_CIRCLE_POINTS * 2)
    for (let vertex = 0; vertex < rig.beamReachVertexCount(); vertex += 7) {
      expect(rig.beamReachPoint(vertex).length()).toBeCloseTo(earthRadius, 0)
    }

    // Near the park, every beam of each satellite drawn is drawn: nineteen circles to a satellite.
    rig.setBeamDetail("beams")
    const drawn = rig.satellitesWithBeams().length
    expect(drawn).toBe(satellites)
    expect(rig.beamReachVertexCount()).toBe(drawn * 19 * BEAM_CIRCLE_POINTS * 2)
    for (let vertex = 0; vertex < rig.beamReachVertexCount(); vertex += 37) {
      expect(rig.beamReachPoint(vertex).length()).toBeCloseTo(earthRadius, 0)
    }

    // At another instant the same satellites are seen, from elsewhere along their orbit.
    rig.setTime(0)
    expect(rig.satellitesWithBeams()).toContain(OVERHEAD_SATELLITE_ID)
    expect(rig.beamReachVertexCount()).toBe(rig.satellitesWithBeams().length * 19 * BEAM_CIRCLE_POINTS * 2)
  })

  it("draws every beam of the satellites nearest to the park when the view is near it, and nothing for the others", () => {
    // Seventy satellites seen at once, thirty-seven beams to a satellite: 2,590 circles over the
    // park, which cannot be told apart from one another or from the ground. Near the park, every
    // beam is drawn for the satellites whose point on the ground below them lies nearest to it —
    // as many as draw no more circles than the view allows — and nothing for the rest: from there
    // their outlines, one to a satellite, would cover the ground in lines as surely as their beams.
    const satellites = 70
    const beams = 37
    const rig = new ConstellationScene(crowdedViewFixture(satellites, beams), colours)
    const earthRadius = data.earth_radius_m / 1000
    const park = rig.parkPosition()
    /** How far the point on the ground below a satellite lies from the park, in kilometres. */
    const groundDistance = (id: string): number => park.angleTo(rig.satellitePosition(id)!) * earthRadius

    rig.setTime(0)
    // Far from the park each of the seventy has its one outline.
    rig.setBeamDetail("footprint")
    const seen = rig.satellitesWithBeams()
    expect(seen).toHaveLength(satellites)
    expect(rig.beamReachVertexCount()).toBe(satellites * BEAM_CIRCLE_POINTS * 2)

    rig.setBeamDetail("beams")
    const nearest = rig.satellitesWithBeams()
    const allowed = Math.floor(MOST_BEAM_CIRCLES_OVER_PARK / beams)
    expect(allowed).toBeGreaterThan(1)
    expect(allowed).toBeLessThan(satellites)
    expect(nearest).toHaveLength(allowed)
    // Every beam of each of them is drawn: no ring is cut.
    expect(rig.beamReachVertexCount()).toBe(allowed * beams * BEAM_CIRCLE_POINTS * 2)
    for (let vertex = 0; vertex < rig.beamReachVertexCount(); vertex += 211) {
      expect(rig.beamReachPoint(vertex).length()).toBeCloseTo(earthRadius, 0)
    }
    // They are the nearest: no satellite left out stands over ground nearer to the park than the
    // farthest of them does.
    const leftOut = seen.filter((id) => !nearest.includes(id))
    expect(leftOut).toHaveLength(satellites - allowed)
    const farthestDrawn = Math.max(...nearest.map(groundDistance))
    const nearestLeftOut = Math.min(...leftOut.map(groundDistance))
    expect(farthestDrawn).toBeLessThanOrEqual(nearestLeftOut)
  })

  it("draws every beam of the satellite nearest to the park, however many beams it has", () => {
    // A satellite's beams are drawn whole or not at all: a pattern with more beams than the
    // circles the view allows is not cut down to fit, and its satellite is not passed over.
    const beams = 271
    const rig = new ConstellationScene(crowdedViewFixture(3, beams), colours)

    rig.setBeamDetail("beams")

    expect(rig.satellitesWithBeams()).toHaveLength(1)
    expect(rig.beamReachVertexCount()).toBe(beams * BEAM_CIRCLE_POINTS * 2)
  })

  it("draws the beams of a satellite as reaching as far on the ground as the outline of its reach", () => {
    // Far from the park a satellite's reach is one outline; near it, every beam. The two must
    // agree on how far the satellite reaches, or its coverage changes as the view closes in.
    const rig = rigOf()
    const earthRadius = data.earth_radius_m / 1000
    const outlineVertices = BEAM_CIRCLE_POINTS * 2
    const beamsVertices = 19 * outlineVertices

    rig.setTime(0)
    const seen = rig.satellitesWithBeams()
    expect(seen.length).toBeGreaterThan(0)
    /** The farthest of a satellite's ``per`` drawn vertices from the point on the ground below it. */
    const farthestOf = (satellite: number, per: number): number => {
      const below = rig.satellitePosition(seen[satellite]!)!.clone().setLength(earthRadius)
      let farthest = 0
      for (let vertex = satellite * per; vertex < (satellite + 1) * per; vertex += 1) {
        farthest = Math.max(farthest, rig.beamReachPoint(vertex).distanceTo(below))
      }
      return farthest
    }

    rig.setBeamDetail("footprint")
    const outlines = seen.map((_, satellite) => farthestOf(satellite, outlineVertices))

    rig.setBeamDetail("beams")
    expect(rig.beamReachVertexCount()).toBe(seen.length * beamsVertices)
    seen.forEach((_, satellite) => {
      // The satellite the park sees here is the higher shell's, 26,371 km up, where a ring placed
      // by its angle from the nadir and one placed on a flat plane differ least: with the latter
      // the beams stop 1.7 percent short of the outline on the ground (a fifth short for a shell
      // 2,000 km up). A ring drawn from thirty-two points touches the outline only as closely as
      // its points lie to the place where it does, so no closer than half a percent is asked.
      expect(farthestOf(satellite, beamsVertices)).toBeGreaterThan(outlines[satellite]! * 0.995)
      expect(farthestOf(satellite, beamsVertices)).toBeLessThanOrEqual(outlines[satellite]! * 1.001)
    })
  })

  it("draws the reach of the beams in the colour of each satellite's shell, and leaves it out when asked", () => {
    const rig = rigOf()

    const reach = (shellId: string): LineSegments | undefined =>
      beamsOf(rig).find((lines) => lines.userData["shellId"] === shellId)
    expect((reach(LOW_SHELL_ID)?.material as LineBasicMaterial).color.getHex()).toBe(0x010203)
    expect((reach(HIGH_SHELL_ID)?.material as LineBasicMaterial).color.getHex()).toBe(0x040506)
    expect(beamsOf(rig).every((lines) => lines.visible)).toBe(true)

    rig.showBeams(false)
    expect(beamsOf(rig).every((lines) => !lines.visible)).toBe(true)

    rig.showBeams(true)
    expect(beamsOf(rig).every((lines) => lines.visible)).toBe(true)
  })

  it("dims the other shells when one is named, and restores them when none is", () => {
    const rig = rigOf()
    const opacityOf = (shellId: string): number =>
      (allMarks(rig).find((points) => points.userData["shellId"] === shellId)?.material as PointsMaterial | undefined)?.opacity ?? NaN

    rig.showShell(LOW_SHELL_ID)
    expect(opacityOf(LOW_SHELL_ID)).toBe(1)
    expect(opacityOf(HIGH_SHELL_ID)).toBeLessThan(0.2)

    rig.showShell(null)
    expect(opacityOf(HIGH_SHELL_ID)).toBe(1)
  })

  it("keeps the camera outside the Earth", () => {
    const rig = rigOf()
    const park = toScene(data.park.position_m)

    // Asked to look from a point inside the Earth, the camera is held above the ground.
    rig.flyTo({ position: park.clone().multiplyScalar(0.5), target: park.clone() })
    settle(rig)
    expect(distanceFromEarth(rig)).toBeGreaterThanOrEqual(data.earth_radius_m / 1000)
  })

  it("follows the shape of its viewport", () => {
    const rig = rigOf()

    rig.resize(1600, 600)
    expect(rig.camera.aspect).toBeCloseTo(1600 / 600, 9)
    rig.resize(800, 600)
    expect(rig.camera.aspect).toBeCloseTo(800 / 600, 9)
  })

  it("lets everything it drew go", () => {
    const rig = rigOf()

    rig.dispose()

    expect(rig.scene.children).toHaveLength(0)
  })
})
