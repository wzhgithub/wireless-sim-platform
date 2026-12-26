/**
 * What the gateway answers the Constellation View with: the shapes of
 * `/api/v1/constellations` and of `/api/v1/constellations/{ref}/view`, as
 * `wsim/gateway/constellation_view.py` writes them. Nothing here reads a field the gateway does
 * not answer.
 *
 * A position is in the frame fixed to the Earth, in metres, to the metre: `x` through the
 * Greenwich meridian, `z` along the Earth's axis and `y` where 90° east stands. The scene turns
 * it into its own frame, where `y` is the Earth's axis, in `toScene`.
 */

/** A place on the ground, as the view is given it. */
export interface GroundPlaceJson {
  readonly place_id: string
  readonly name: string
  readonly latitude_deg: number
  readonly longitude_deg: number
  readonly position_m: readonly [number, number, number]
  /** The place is an assumption the platform makes, not a position it was given. */
  readonly assumed: boolean
}

/** One satellite and where it is at each sampled instant. */
export interface SatelliteTrackJson {
  readonly satellite_id: string
  readonly shell_id: string
  readonly plane_index: number
  readonly satellite_index: number
  /** One position per instant of `ConstellationViewJson.times_s`. */
  readonly positions_m: readonly (readonly [number, number, number])[]
}

/** One orbital plane of a shell, as a line of positions at the first instant of the span. */
export interface OrbitLineJson {
  readonly shell_id: string
  readonly plane_index: number
  readonly points_m: readonly (readonly [number, number, number])[]
}

/** The beams of a satellite of one shell: how many, how wide, and where each points. */
export interface BeamPatternJson {
  readonly shell_id: string
  readonly beam_count: number
  readonly half_angle_deg: number
  /** Unit vectors towards the ground, along the satellite's motion and across it. */
  readonly axes: readonly (readonly [number, number, number])[]
  /** `assumed_from_altitude` while the width is drawn from the shell's altitude alone. */
  readonly basis: string
  readonly min_elevation_deg: number
}

/** One constellation over a span of simulation time. */
export interface ConstellationViewJson {
  readonly constellation_ref: string
  readonly constellation: {
    readonly constellation_id: string
    readonly version: string
    readonly name: string
    readonly description: string
  }
  readonly earth_radius_m: number
  readonly from_s: number
  readonly to_s: number
  readonly step_s: number
  readonly times_s: readonly number[]
  /** How far the Earth has turned through at each sampled instant, in radians. */
  readonly earth_rotation_rad: readonly number[]
  readonly satellites: readonly SatelliteTrackJson[]
  readonly orbits: readonly OrbitLineJson[]
  readonly feeder_stations: readonly GroundPlaceJson[]
  readonly park: GroundPlaceJson
  readonly beams: readonly BeamPatternJson[]
}

/** One orbital shell of a constellation, as the list of constellations names it. */
export interface ShellSummaryJson {
  readonly shell_id: string
  readonly altitude_km: number
  readonly inclination_deg: number
  readonly plane_count: number
  readonly satellites_per_plane: number
  readonly satellite_count: number
  /** The time a satellite of the shell takes to go round once, in seconds. */
  readonly orbit_period_s: number
}

/** One constellation, as the list of them names it. */
export interface ConstellationSummaryJson {
  readonly ref: string
  readonly constellation_id: string
  readonly version: string
  readonly name: string
  readonly description: string
  readonly satellite_count: number
  readonly shells: readonly ShellSummaryJson[]
  readonly feeder_stations: readonly { readonly station_id: string; readonly name: string }[]
}

/** The answer of `/api/v1/constellations`. */
export interface ConstellationListJson {
  readonly constellations: readonly ConstellationSummaryJson[]
}
