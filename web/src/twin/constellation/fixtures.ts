/**
 * A Constellation View as the gateway answers it, for the tests of the component: two shells —
 * four satellites on an equatorial circle 2,000 km above the ground, and two on an orbit 20,000 km
 * up inclined at 30° — sampled every ten seconds for thirty seconds. The park stands at 30° north
 * and 120° east, where the platform assumes it, and the higher shell is placed so that one of its
 * satellites is directly above the park at the twentieth second.
 *
 * The positions are written by the mathematics of a circular orbit that the engine uses too, in
 * the frame fixed to the Earth and to the metre, so that a test can say where a satellite must be
 * drawn at an instant — from the data it was given, and from nothing else.
 */

import type {
  BeamPatternJson,
  ConstellationListJson,
  ConstellationViewJson,
  GroundPlaceJson,
  OrbitLineJson,
  SatelliteTrackJson,
} from "./types"

/** The Earth of the model, a sphere of 6,371 km, and the two altitudes, in metres. */
export const EARTH_RADIUS_M = 6_371_000
const LOW_ALTITUDE_M = 2_000_000
const HIGH_ALTITUDE_M = 20_000_000

const GRAVITATIONAL_PARAMETER = 398_600_441_800_000
const EARTH_RATE_RADPS = (2 * Math.PI) / 86_164.0905

/** Kepler's third law for a circle: its period from its radius. */
const periodOf = (altitudeM: number): number =>
  2 * Math.PI * Math.sqrt((EARTH_RADIUS_M + altitudeM) ** 3 / GRAVITATIONAL_PARAMETER)

export const TIMES_S: readonly number[] = [0, 10, 20, 30]
export const STEP_S = 10

/** The instant at which a satellite of the higher shell stands directly above the park. */
export const OVERHEAD_S = 20

const DEG = Math.PI / 180

const groundPosition = (latitudeDeg: number, longitudeDeg: number): [number, number, number] => {
  const latitude = latitudeDeg * DEG
  const longitude = longitudeDeg * DEG
  return [
    Math.round(EARTH_RADIUS_M * Math.cos(latitude) * Math.cos(longitude)),
    Math.round(EARTH_RADIUS_M * Math.cos(latitude) * Math.sin(longitude)),
    Math.round(EARTH_RADIUS_M * Math.sin(latitude)),
  ]
}

/** A circular orbit turned into the frame fixed to the Earth, as the engine's own convention
 * does it: the Earth's turning takes a direction fixed in the sky clockwise, seen from the north. */
function earthFixed(
  inertial: readonly [number, number, number],
  timeS: number,
): [number, number, number] {
  const angle = EARTH_RATE_RADPS * timeS
  const [x, y, z] = inertial
  return [Math.cos(angle) * x + Math.sin(angle) * y, -Math.sin(angle) * x + Math.cos(angle) * y, z]
}

function circular(
  altitudeM: number,
  inclinationDeg: number,
  raanDeg: number,
  phaseDeg: number,
  timeS: number,
): [number, number, number] {
  const radius = EARTH_RADIUS_M + altitudeM
  const node = raanDeg * DEG
  const inclination = inclinationDeg * DEG
  const argument = phaseDeg * DEG + ((2 * Math.PI) / periodOf(altitudeM)) * timeS
  const cosNode = Math.cos(node)
  const sinNode = Math.sin(node)
  const cosInclination = Math.cos(inclination)
  const cosArgument = Math.cos(argument)
  const sinArgument = Math.sin(argument)
  const inertial: [number, number, number] = [
    radius * (cosNode * cosArgument - sinNode * sinArgument * cosInclination),
    radius * (sinNode * cosArgument + cosNode * sinArgument * cosInclination),
    radius * sinArgument * Math.sin(inclination),
  ]
  const fixed = earthFixed(inertial, timeS)
  return [Math.round(fixed[0]), Math.round(fixed[1]), Math.round(fixed[2])]
}

export const LOW_SHELL_ID = "equatorial-2000"
export const HIGH_SHELL_ID = "tilted-30"
export const LOW_SHELL_ALTITUDE_M = LOW_ALTITUDE_M
export const HIGH_SHELL_ALTITUDE_M = HIGH_ALTITUDE_M

/** The phases, at the start, of the satellites of the lower shell: a quarter turn apart. */
export const LOW_PHASES_DEG: readonly number[] = [0, 90, 180, 270]

/** The right ascension of the higher shell's plane, chosen so that its first satellite crosses
 * the meridian of the park as it reaches its northernmost point at `OVERHEAD_S`. */
const HIGH_RAAN_DEG = 30 + (EARTH_RATE_RADPS * OVERHEAD_S) / DEG
const HIGH_RATE_RADPS = (2 * Math.PI) / periodOf(HIGH_ALTITUDE_M)
/** The satellites of the higher shell start a little short of the northernmost and the southernmost
 * points of their orbit, half a turn apart. */
const HIGH_PHASES_DEG: readonly number[] = [
  90 - (HIGH_RATE_RADPS * OVERHEAD_S) / DEG,
  270 - (HIGH_RATE_RADPS * OVERHEAD_S) / DEG,
]

/** The id of the satellite of the lower shell started at ``phaseDeg``. */
export const lowSatelliteId = (phaseDeg: number): string =>
  `${LOW_SHELL_ID}/0/${LOW_PHASES_DEG.indexOf(phaseDeg)}`

/** The satellite of the higher shell that stands above the park at `OVERHEAD_S`. */
export const OVERHEAD_SATELLITE_ID = `${HIGH_SHELL_ID}/0/0`

const trackOf = (
  shellId: string,
  index: number,
  positions: (time: number) => [number, number, number],
): SatelliteTrackJson => ({
  satellite_id: `${shellId}/0/${index}`,
  shell_id: shellId,
  plane_index: 0,
  satellite_index: index,
  positions_m: TIMES_S.map(positions),
})

/**
 * The half-angle of a beam of a shell, as the gateway assumes it until the task of the channel
 * defines it: a third of the nadir angle at which the satellite sees the ground that looks up at
 * it ten degrees above the horizon.
 */
function halfAngleDegOf(altitudeM: number): number {
  const reach = Math.asin((EARTH_RADIUS_M * Math.cos(10 * DEG)) / (EARTH_RADIUS_M + altitudeM))
  return reach / (3 * DEG)
}

/** The nineteen axes of the pattern about the nadir, as the gateway assumes it until the task of
 * the channel defines it (`beam_pattern` in `wsim/gateway/constellation_view.py`): the centre, a
 * ring of six one beam's width from the nadir and a ring of twelve two widths from it, each ring
 * at its angular distance from the nadir, so that the outermost beams end where the reach does. */
function beamAxes(halfAngleDeg: number): readonly (readonly [number, number, number])[] {
  return latticeAxes(halfAngleDeg, 2)
}

const beamPatternOf = (shellId: string, halfAngleDeg: number): BeamPatternJson => ({
  shell_id: shellId,
  beam_count: 19,
  half_angle_deg: halfAngleDeg,
  axes: beamAxes(halfAngleDeg),
  basis: "assumed_from_altitude",
  min_elevation_deg: 10,
})

const shellSummary = (shellId: string, altitudeM: number, inclinationDeg: number, count: number) => ({
  shell_id: shellId,
  altitude_km: altitudeM / 1000,
  inclination_deg: inclinationDeg,
  plane_count: 1,
  satellites_per_plane: count,
  satellite_count: count,
  orbit_period_s: periodOf(altitudeM),
})

/** One Constellation View, as `/api/v1/constellations/{ref}/view` answers it. */
export function viewFixture(): ConstellationViewJson {
  const low = LOW_PHASES_DEG.map((phase, index) =>
    trackOf(LOW_SHELL_ID, index, (time) => circular(LOW_ALTITUDE_M, 0, 0, phase, time)),
  )
  const high = HIGH_PHASES_DEG.map((phase, index) =>
    trackOf(HIGH_SHELL_ID, index, (time) => circular(HIGH_ALTITUDE_M, 30, HIGH_RAAN_DEG, phase, time)),
  )
  const highOrbit: OrbitLineJson = {
    shell_id: HIGH_SHELL_ID,
    plane_index: 0,
    points_m: Array.from({ length: 8 }, (_, point) =>
      circular(HIGH_ALTITUDE_M, 30, HIGH_RAAN_DEG, point * 45, 0),
    ),
  }
  return {
    constellation_ref: "fixture@1.0.0",
    constellation: {
      constellation_id: "fixture",
      version: "1.0.0",
      name: "测试星座",
      description: "两个轨道壳层上的六颗卫星。",
    },
    earth_radius_m: EARTH_RADIUS_M,
    from_s: 0,
    to_s: 30,
    step_s: STEP_S,
    times_s: TIMES_S,
    earth_rotation_rad: TIMES_S.map((time) => EARTH_RATE_RADPS * time),
    satellites: [...low, ...high],
    orbits: [
      {
        shell_id: LOW_SHELL_ID,
        plane_index: 0,
        points_m: Array.from({ length: 8 }, (_, point) =>
          circular(LOW_ALTITUDE_M, 0, 0, point * 45, 0),
        ),
      },
      highOrbit,
    ],
    feeder_stations: [
      {
        place_id: "feeder-1",
        name: "测试信关站",
        latitude_deg: 31,
        longitude_deg: 121,
        position_m: groundPosition(31, 121),
        assumed: false,
      },
    ],
    park: {
      place_id: "park",
      name: "园区",
      latitude_deg: 30,
      longitude_deg: 120,
      position_m: groundPosition(30, 120),
      assumed: true,
    },
    beams: [
      beamPatternOf(LOW_SHELL_ID, halfAngleDegOf(LOW_ALTITUDE_M)),
      beamPatternOf(HIGH_SHELL_ID, halfAngleDegOf(HIGH_ALTITUDE_M)),
    ],
  }
}

/** The list of constellations as `/api/v1/constellations` answers it, naming the view's constellation. */
export function listFixture(): ConstellationListJson {
  return {
    constellations: [
      {
        ref: "fixture@1.0.0",
        constellation_id: "fixture",
        version: "1.0.0",
        name: "测试星座",
        description: "两个轨道壳层上的六颗卫星。",
        satellite_count: 6,
        shells: [
          shellSummary(LOW_SHELL_ID, LOW_ALTITUDE_M, 0, 4),
          shellSummary(HIGH_SHELL_ID, HIGH_ALTITUDE_M, 30, 2),
        ],
        feeder_stations: [{ station_id: "feeder-1", name: "测试信关站" }],
      },
    ],
  }
}

/** A ground place of the fixture, for a test that asks where one is drawn. */
export const PARK_PLACE: GroundPlaceJson = viewFixture().park

/** The axes of a hexagonal pattern about the nadir with rings up to ``ring``, as
 * {@link beamAxes} places them: 19 for two rings, 37 for three. */
function latticeAxes(halfAngleDeg: number, ring: number): readonly (readonly [number, number, number])[] {
  const points: { readonly ring: number; readonly bearing: number; readonly axis: readonly [number, number, number] }[] = []
  for (let row = -ring; row <= ring; row += 1) {
    for (let column = -ring; column <= ring; column += 1) {
      const rings = Math.floor((Math.abs(row) + Math.abs(column) + Math.abs(row + column)) / 2)
      if (rings > ring) {
        continue
      }
      const bearing = Math.atan2((Math.sqrt(3) / 2) * row, column + row / 2)
      const turn = rings * halfAngleDeg * DEG
      points.push({
        ring: rings,
        bearing,
        axis: [Math.cos(turn), Math.sin(turn) * Math.cos(bearing), Math.sin(turn) * Math.sin(bearing)],
      })
    }
  }
  return points.sort((first, second) => first.ring - second.ring || first.bearing - second.bearing).map((point) => point.axis)
}

/**
 * The rings of a hexagonal pattern about the nadir that has ``beams`` beams: one at the centre,
 * six in the first ring and six more in each ring after it, so 19 for two rings, 37 for three and
 * 271 for nine. A count no such pattern has is refused.
 */
function ringsOfBeamCount(beams: number): number {
  const rings = Math.round((Math.sqrt(12 * beams - 3) - 3) / 6)
  if (1 + 3 * rings * (rings + 1) !== beams) {
    throw new RangeError(`no hexagonal pattern of beams has ${beams} of them`)
  }
  return rings
}

/**
 * A view like {@link viewFixture} whose higher shell carries ``satellites`` satellites, a degree
 * apart on their orbit around the one above the park, and ``beams`` beams to a satellite: more of
 * both than the park sees in the other view, for a test of how the beams are drawn when the park
 * sees many satellites at once. The pattern has as many rings as ``beams`` calls for, and each
 * beam is narrower the more rings there are, so that the outermost still end at the reach.
 */
export function crowdedViewFixture(satellites: number, beams: number): ConstellationViewJson {
  const view = viewFixture()
  const rings = ringsOfBeamCount(beams)
  const halfAngle = (halfAngleDegOf(HIGH_ALTITUDE_M) * 3) / (rings + 1)
  return {
    ...view,
    satellites: [
      ...view.satellites.filter((track) => track.shell_id === LOW_SHELL_ID),
      ...Array.from({ length: satellites }, (_, index) =>
        trackOf(HIGH_SHELL_ID, index, (time) =>
          circular(
            HIGH_ALTITUDE_M,
            30,
            HIGH_RAAN_DEG,
            HIGH_PHASES_DEG[0]! + index - (satellites - 1) / 2,
            time,
          ),
        ),
      ),
    ],
    beams: [
      view.beams[0]!,
      { ...view.beams[1]!, beam_count: beams, half_angle_deg: halfAngle, axes: latticeAxes(halfAngle, rings) },
    ],
  }
}
