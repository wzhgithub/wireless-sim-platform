/**
 * Fixtures for the twin workbench's tests, in the JSON the contracts document: a small
 * laboratory with two virtual branches and one the Live Site owns, two robot dogs, a jammer, a
 * flow for each dog, a partition the site owns, and a route a dog patrols.
 *
 * The shapes are the ones `presets_examples/venues/lab_studio.py` builds, cut down to what a
 * test needs to name a value without reading it off the fixture.
 */

import { DIGESTS, VENUE_ID, VENUE_VERSION, venueFixture } from "../api/twinFixtures"
import { metricsSummaryFixture } from "../../testing/jobFixtures"
import type {
  BiasRegressionResponseJson,
  BindingMapJson,
  CoverageCalibrationJson,
  CoverageFieldResponseJson,
  PlaybackFrameJson,
  PlaybackMetaJson,
  PlaybackNodeInfoJson,
  PrecomputedFieldRefJson,
  StationCombinationCandidateJson,
  StationRecommendationResponseJson,
  TwinSceneBundleJson,
  TwinVenueJson,
  VenueObstacleJson,
  VenueRouteJson,
} from "../api/types"
import type { CompareRunsResponseJson, EstimateJson, RunSummaryJson } from "./workbenchApi"

export const SESSION_ID = "sess-1"
export const BASE_RUN_ID = "run-base"
export const FACTORY_DIGEST = "f".repeat(64)

/** The station the Live Site owns, and the two the twin may switch. */
export const LIVE_STATION = "rru-live-1"
export const VIRTUAL_STATION = "rru-5"
export const OTHER_STATION = "rru-3"

export const DOG = "dog-01"
/** The scene's jammer, by its id and by the node that emits for it. */
export const JAMMER_ID = "jammer-00"
export const JAMMER_NODE = "jam-00"

export const PARTITION_ID = "partition"
export const CABINET_ID = "rack-west"

/** The antenna and protocol models a branch and a dog mount. */
const ISOTROPIC = { type: "ant.isotropic.v1", version: "1.0.0", params: {} }
const TDMA = { type: "mac.tdma.v1", version: "1.0.0", params: { frame_duration_s: 0.05, slots_per_frame: 16 } }

/** One Radio Interface as a scenario document writes it. */
function radio(interfaceId: string, txPowerDbm: number, mac: Record<string, unknown> = TDMA, antenna: Record<string, unknown> = ISOTROPIC) {
  return {
    interface_id: interfaceId,
    band_center_hz: 2.4e9,
    bandwidth_hz: 2e7,
    tx_power_dbm: txPowerDbm,
    antenna,
    protocol_stack: mac,
    per_table_ref: null,
    channel_mode: "physical_model",
    extra_protocol_stacks: [],
  }
}

/** The scenario of the small laboratory, as `ScenarioSpec` is written in JSON. */
export function scenarioFixture(): Record<string, unknown> {
  return {
    scenario_id: "lab-workbench",
    version: "1.0.0",
    duration_s: 60,
    preset_refs: [],
    environment: {
      propagation: { type: "prop.log_distance.v1", version: "1.0.0", params: { exponent: 3 } },
      noise_figure_db: 5,
      ambient_psd_dbm_hz: -174,
    },
    node_profiles: {
      branch: {
        profile_id: "branch",
        role: "gateway",
        mobility: { type: "mob.static.v1", version: "1.0.0", params: {} },
        interfaces: [radio("rf0", 10)],
      },
      dog: {
        profile_id: "dog",
        role: "terminal",
        mobility: { type: "mob.static.v1", version: "1.0.0", params: {} },
        interfaces: [radio("rf0", 14)],
      },
      jammer: {
        profile_id: "jammer",
        role: "jammer",
        mobility: { type: "mob.static.v1", version: "1.0.0", params: {} },
        interfaces: [radio("rf0", 20)],
      },
    },
    nodes: {
      [LIVE_STATION]: {
        node_id: LIVE_STATION,
        profile_id: "branch",
        subnet_ids: ["lab-air"],
        position_m: [1, 6, 2.8],
        metadata: { terminal_type: "base_station", live_site: "true" },
      },
      [OTHER_STATION]: {
        node_id: OTHER_STATION,
        profile_id: "branch",
        subnet_ids: ["lab-air"],
        position_m: [6, 1, 2.8],
        metadata: { terminal_type: "base_station", live_site: "false" },
      },
      [VIRTUAL_STATION]: {
        node_id: VIRTUAL_STATION,
        profile_id: "branch",
        subnet_ids: ["lab-air"],
        position_m: [12, 6, 2.8],
        metadata: { terminal_type: "base_station", live_site: "false" },
      },
      [DOG]: {
        node_id: DOG,
        profile_id: "dog",
        subnet_ids: ["lab-air"],
        position_m: [3, 1, 0.5],
        metadata: { terminal_type: "robot_dog", route_id: "dog-01-patrol", speed_mps: "1.0" },
      },
      "dog-02": {
        node_id: "dog-02",
        profile_id: "dog",
        subnet_ids: ["lab-air"],
        position_m: [10, 1, 0.5],
        metadata: { terminal_type: "robot_dog" },
      },
      "jam-00": {
        node_id: "jam-00",
        profile_id: "jammer",
        subnet_ids: ["lab-air"],
        position_m: [14, 3, 1],
        metadata: { terminal_type: "jammer" },
      },
    },
    logical_links: [
      {
        link_id: "dog-01-up",
        src_node_id: DOG,
        src_interface_id: "rf0",
        dst_node_id: LIVE_STATION,
        dst_interface_id: "rf0",
        link_role: "access",
      },
    ],
    traffic_flows: {
      "dog-01-video": {
        flow_id: "dog-01-video",
        src_node_id: DOG,
        dst_node_id: LIVE_STATION,
        model: { type: "traffic.cbr.v1", version: "1.0.0", params: { rate_pps: 8 } },
        start_s: 0,
        stop_s: 60,
        packet_size_bytes: 512,
        mcs: 2,
      },
      "dog-02-video": {
        flow_id: "dog-02-video",
        src_node_id: "dog-02",
        dst_node_id: OTHER_STATION,
        model: { type: "traffic.cbr.v1", version: "1.0.0", params: { rate_pps: 4 } },
        start_s: 0,
        stop_s: 60,
        packet_size_bytes: 256,
        mcs: 1,
      },
    },
    jammers: {
      // The jammer's id is not its node's, and it emits only inside its own window.
      "jammer-00": { jammer_id: "jammer-00", node_id: "jam-00", interface_id: "rf0", waveform: { type: "wave.noise.v1", version: "1.0.0", params: {} }, start_s: 15, stop_s: 30 },
    },
    faults: {},
    interference_pruning: {},
    data_bindings: {},
    plugin_bindings: {},
    remove_ids: {},
    output_level: {},
    base_seed: 7,
  }
}

/** The partition the Live Site owns: a polygon the venue's boundary locks. */
export function partitionFixture(): VenueObstacleJson {
  return {
    obstacle_id: PARTITION_ID,
    name: "现场隔断",
    shape: "polygon",
    position_m: [8.95, 2.3, 0],
    size_m: [0.2, 4.6, 2.5],
    rotation_deg: [0, 0, 0],
    footprint_m: [
      [8.85, 0],
      [9.05, 0],
      [9.05, 4.6],
      [8.85, 4.6],
    ],
    material: "concrete",
    attenuation_db: 18,
    editable: false,
    site_locked: true,
  }
}

/** A cabinet the twin may change. */
export function cabinetFixture(): VenueObstacleJson {
  return {
    obstacle_id: CABINET_ID,
    name: "西侧机柜",
    shape: "box",
    position_m: [4, 5.5, 1],
    size_m: [4, 0.8, 2],
    rotation_deg: [0, 0, 0],
    footprint_m: null,
    material: "metal",
    attenuation_db: 12,
    editable: true,
    site_locked: false,
  }
}

/** The route the first dog patrols. */
export function patrolRouteFixture(): VenueRouteJson {
  return {
    route_id: "dog-01-patrol",
    name: "dog-01 的巡检路线",
    waypoints_m: [
      [3, 1, 0],
      [8, 1, 0],
      [8, 5, 0],
      [3, 5, 0],
    ],
    closed_loop: true,
    default_speed_mps: 1,
  }
}

/** The laboratory with a Live Site: one station and the partition are the site's own. */
export function workbenchVenueFixture(overrides: Partial<TwinVenueJson> = {}): TwinVenueJson {
  const base = venueFixture()
  return {
    ...base,
    description: "A small laboratory with one live RRU for the workbench.",
    obstacles: [
      partitionFixture(),
      cabinetFixture(),
      ...base.obstacles.filter((obstacle) => obstacle.obstacle_id === "bldg-a" || obstacle.obstacle_id === "rru-pole"),
    ],
    routes: [patrolRouteFixture()],
    site_boundary: {
      has_live_site: true,
      locked_node_ids: [LIVE_STATION],
      locked_obstacle_ids: [PARTITION_ID, "rru-pole"],
      boundary_statement: "不修改现场设备",
      factory_default_snapshot_sha256: FACTORY_DIGEST,
    },
    ...overrides,
  }
}

/** The laboratory's scene: the scenario, the venue it is made in, and two timed switches. */
export function workbenchBundleFixture(overrides: Partial<TwinSceneBundleJson> = {}): TwinSceneBundleJson {
  const bindingMap: BindingMapJson = {
    raw_to_node_id: { "DOG-01": DOG },
    raw_to_interface_id: { rf: "rf0" },
    raw_time_origin_iso: "2026-11-03T09:00:00.000Z",
  }
  return {
    bundle_id: "lab-workbench",
    name: "实验室：工作台",
    description: "A robot dog patrols while a virtual branch is switched off and on.",
    venue: { venue_id: VENUE_ID, version: VENUE_VERSION, sha256: DIGESTS.buildPlan },
    scenario: scenarioFixture() as unknown as TwinSceneBundleJson["scenario"],
    timeline_actions: [
      { action_id: "off-1", kind: "station_switch", at_s: 20, target_id: VIRTUAL_STATION, params: { on: false } },
      { action_id: "on-1", kind: "station_switch", at_s: 40, target_id: VIRTUAL_STATION, params: { on: true } },
    ],
    binding_map: bindingMap,
    ...overrides,
  }
}

/**
 * A scene shaped like the park: stations that are relays, each linked to the terminals and
 * joined by a backhaul to a core gateway that no terminal is linked to. The console draws the
 * core apart from the stations, by the scenario's links.
 */
export function parkLikeBundleFixture(overrides: Partial<TwinSceneBundleJson> = {}): TwinSceneBundleJson {
  const scenario = scenarioFixture() as Record<string, unknown>
  const profiles = { ...(scenario["node_profiles"] as Record<string, Record<string, unknown>>) }
  profiles["relay"] = { ...profiles["branch"], profile_id: "relay", role: "relay" }
  const node = (nodeId: string, profileId: string, at: readonly [number, number, number]): Record<string, unknown> => ({
    node_id: nodeId,
    profile_id: profileId,
    subnet_ids: ["park-air"],
    position_m: at,
    metadata: { terminal_type: profileId === "relay" || profileId === "branch" ? "base_station" : "robot_dog" },
  })
  const stations = ["station-1", "station-2", "station-3"]
  const dogs = ["dog-01", "dog-02"]
  const links: Record<string, unknown> = {}
  for (const dog of dogs) {
    for (const station of stations) {
      links[`${dog}-${station}`] = { src_node_id: dog, dst_node_id: station, role: "access" }
    }
  }
  for (const station of stations) {
    links[`${station}-core`] = { src_node_id: station, dst_node_id: "core", role: "backbone" }
  }
  return workbenchBundleFixture({
    bundle_id: "park-like",
    name: "园区：三座基站与核心网关",
    scenario: {
      ...scenario,
      scenario_id: "park-like",
      node_profiles: profiles,
      nodes: {
        core: node("core", "branch", [20, 12, 9]),
        ...Object.fromEntries(stations.map((station, index) => [station, node(station, "relay", [6 + index * 12, 6, 9])])),
        ...Object.fromEntries(dogs.map((dog, index) => [dog, node(dog, "dog", [8 + index * 10, 4, 0.5])])),
      },
      logical_links: links,
      traffic_flows: {},
    } as unknown as TwinSceneBundleJson["scenario"],
    timeline_actions: [],
    ...overrides,
  })
}

// -- what the gateway answers while the workbench runs --------------------------------------

/** The run ids of the workbench's tests: the first exact run, then one per edit. */
export const EDIT_RUN_ID = "run-edit-1"
export const SECOND_RUN_ID = "run-edit-2"
export const JOB_OF_RUN: Readonly<Record<string, string>> = { [BASE_RUN_ID]: "job-base", [EDIT_RUN_ID]: "job-edit-1", [SECOND_RUN_ID]: "job-edit-2" }

/** Where each node stands in the small laboratory. */
export const NODE_POSITIONS: Readonly<Record<string, readonly [number, number, number]>> = {
  [LIVE_STATION]: [1, 6, 2.8],
  [OTHER_STATION]: [6, 1, 2.8],
  [VIRTUAL_STATION]: [12, 6, 2.8],
  [DOG]: [3, 1, 0.5],
  "dog-02": [10, 1, 0.5],
  "jam-00": [14, 3, 1],
}

/** The shape of a run of the small laboratory, before its first frame is read. */
export function workbenchMeta(runId: string, durationS = 60): PlaybackMetaJson {
  const node = (nodeId: string, role: PlaybackNodeInfoJson["role"], terminal_type = ""): PlaybackNodeInfoJson => ({
    node_id: nodeId,
    role,
    terminal_type,
    position_m: NODE_POSITIONS[nodeId] ?? [0, 0, 0],
    serving_node_id: role === "terminal" ? LIVE_STATION : null,
  })
  return {
    run_id: runId,
    scenario_id: "lab-workbench",
    duration_s: durationS,
    window_ms: 100,
    frame_count: durationS * 10,
    engine_backend: "python_ref",
    confidence_level: "model_assumption",
    nodes: [
      node(LIVE_STATION, "gateway", "base_station"),
      node(OTHER_STATION, "gateway", "base_station"),
      node(VIRTUAL_STATION, "gateway", "base_station"),
      node(DOG, "terminal", "robot_dog"),
      node("dog-02", "terminal", "robot_dog"),
      node("jam-00", "jammer", "jammer"),
    ],
    events: [],
  }
}

/** One window of a run: what each station and terminal measured over it. */
export function workbenchFrame(_runId: string, windowIndex: number, offline: readonly string[] = []): PlaybackFrameJson {
  const stations = [LIVE_STATION, OTHER_STATION, VIRTUAL_STATION]
  const terminals = [DOG, "dog-02"]
  return {
    window_index: windowIndex,
    start_s: windowIndex * 0.1,
    stop_s: (windowIndex + 1) * 0.1,
    network: metricsSummaryFixture(),
    stations: stations.map((nodeId, index) => ({
      node_id: nodeId,
      online: !offline.includes(nodeId),
      attached_terminals: offline.includes(nodeId) ? 0 : terminals.length - index,
      downlink_throughput_mbps: 4 + index,
      uplink_throughput_mbps: 1 + index * 0.5,
      prb_utilization: 0.2 + index * 0.1,
      load: 0.3,
    })),
    terminals: terminals.map((nodeId, index) => ({
      node_id: nodeId,
      position_m: NODE_POSITIONS[nodeId] ?? [0, 0, 0],
      serving_node_id: LIVE_STATION,
      rsrp_dbm: -80 - index * 4,
      sinr_db: 12 - index * 3,
      effective_throughput_mbps: 2 - index * 0.5,
      queue_depth: 0,
      lost_packets: 0,
      retransmissions: 0,
      mean_latency_ms: 4,
      occluded: false,
      occluding_obstacle_ids: [],
      prb_used: 2,
      handover_count: 0,
    })),
    handovers: [],
  }
}

/** What the estimator answers for the small laboratory at one moment. */
export function estimateFixture(overrides: Partial<EstimateJson> = {}): EstimateJson {
  return {
    coverage_ratio: 1,
    mean_rsrp_dbm: -70,
    mean_sinr_db: 10.5,
    effective_throughput_mbps: 3,
    stations: [LIVE_STATION, OTHER_STATION, VIRTUAL_STATION].map((node_id) => ({
      node_id,
      online: true,
      attached_terminals: 1,
      prb_utilization: 0.25,
    })),
    terminals: [DOG, "dog-02"].map((node_id, index) => ({
      node_id,
      serving_node_id: LIVE_STATION,
      rsrp_dbm: -80 - index * 4,
      sinr_db: 12 - index * 3,
      effective_throughput_mbps: 2 - index * 0.5,
      prb_used: 2,
      covered: true,
      occluded: false,
      occluding_obstacle_ids: [],
    })),
    is_estimate: true,
    provenance: "estimate: a link budget over the scene and the venue's geometry",
    method: "link_budget",
    engine_backend: "python_ref",
    edit_time_s: 0,
    elapsed_ms: 1.5,
    ...overrides,
  }
}

/** A coverage field over the small laboratory: one value per metre, stronger near the live station. */
export function coverageFieldFixture(fieldId: string, liftDb = 0, method: "builtin_ray_caster" | "sionna_rt" = "builtin_ray_caster"): CoverageFieldResponseJson {
  const bounds_m: [number, number, number, number] = [0, 40, 0, 24]
  const values = Array.from({ length: 25 }, (_, row) =>
    Array.from({ length: 41 }, (_, column) => Number((-95 + Math.max(0, 20 - Math.hypot(column - 1, row - 6)) + liftDb).toFixed(2))),
  )
  return {
    field_id: fieldId,
    venue_id: VENUE_ID,
    venue_version: VENUE_VERSION,
    run_id: null,
    grid: { bounds_m, step_m: 1, height_m: 1.5, method },
    source: method,
    metric: "rsrp_dbm",
    unit: "dBm",
    values,
    confidence_level: "model_assumption",
    artifact_sha256: "a".repeat(64),
  }
}

/** The references of the laboratory's eleven ray fields and three measured walks, as its venue lists them. */
export function labFieldRefsFixture(): PrecomputedFieldRefJson[] {
  const ray = (fieldId: string, name: string): PrecomputedFieldRefJson => ({
    field_id: fieldId,
    name,
    kind: "ray_field",
    method: "builtin_ray_caster",
    center_freq_hz: 2.4e9,
    uri: `objects/twin_fields/ab/${fieldId}.json`,
    artifact_sha256: fieldId.padEnd(64, "0").slice(0, 64),
    source_note: "A reference field computed from the venue's own geometry.",
  })
  // The laboratory's walks are synthetic reference data, as its venue ships them since version
  // 1.1.0: `method` names what made them, where a recorded walk's is empty.
  const walk = (fieldId: string, name: string): PrecomputedFieldRefJson => ({
    field_id: fieldId,
    name,
    kind: "measured_walk",
    method: "synthetic_reference",
    center_freq_hz: 2.4e9,
    uri: `objects/twin_fields/cd/${fieldId}.json`,
    artifact_sha256: fieldId.padEnd(64, "1").slice(0, 64),
    source_note: "合成参考数据：按场所几何由程序生成的一次步行读数，用于代替实测导出，未接入实测。",
  })
  return [
    ...["rru-live-1", "rru-live-2", "rru-3", "rru-4", "rru-5", "rru-6"].map((branch) => ray(`rt-${branch}-2g4`, `${branch} 的参考信号场（2.4 GHz）`)),
    ray("rt-all-2g4", "全分支最强参考信号场（2.4 GHz）"),
    ray("rt-all-2g4-h0p5", "全分支最强参考信号场（2.4 GHz，机器狗高度）"),
    ray("rt-live-2g4", "现场两台 RRU 的最强参考信号场（2.4 GHz）"),
    ray("rt-all-5g8", "全分支最强参考信号场（5.8 GHz）"),
    ray("rt-all-2g4-no-partition", "反事实：移走隔断后的全分支最强参考信号场（2.4 GHz）"),
    walk("walk-test-1", "合成参考数据 Test 1：西侧机房"),
    walk("walk-test-2", "合成参考数据 Test 2：东侧机房"),
    walk("walk-test-3", "合成参考数据 Test 3：穿过隔断通道"),
  ]
}

/** The three paths the laboratory's walks follow, as the venue lists them among its routes. */
export function walkRoutesFixture(): VenueRouteJson[] {
  const route = (routeId: string, name: string, corners: readonly (readonly [number, number])[], closedLoop: boolean): VenueRouteJson => ({
    route_id: routeId,
    name,
    waypoints_m: corners.map(([x, y]) => [x, y, 0]),
    closed_loop: closedLoop,
    default_speed_mps: 0.8,
  })
  return [
    route("walk-test-1", "实测步行 Test 1：西侧机房", [[3, 1], [8.3, 1], [8.3, 5], [3, 5]], true),
    route("walk-test-2", "实测步行 Test 2：东侧机房", [[9.6, 1], [14.9, 1], [14.9, 5], [9.6, 5]], true),
    route("walk-test-3", "实测步行 Test 3：穿过隔断通道", [[2, 5.05], [16, 5.05]], false),
  ]
}

/** What fitting a field to a walk answers: the last third of the walk's readings held out of the fit. */
export function biasFitFixture(fieldId: string, assetId: string, overrides: Partial<BiasRegressionResponseJson> = {}): BiasRegressionResponseJson {
  return {
    field_id: fieldId,
    // The gateway names the corrected field after the one it fitted, which is the walk's id here.
    corrected_field_id: `${assetId}-calibrated`,
    sample_count: 47,
    intercept_db: -3.2,
    slope: 1.02,
    r_squared: 0.94,
    mae_db: 1.1,
    rmse_db: 1.6,
    confidence_level: "hybrid_calibrated",
    held_out_count: 15,
    held_out_by: "group",
    uncalibrated_mae_db: 7.8,
    uncalibrated_rmse_db: 9.1,
    held_out_mae_db: 3.4,
    held_out_rmse_db: 4.0,
    measurement_kind: "synthetic_reference",
    ...overrides,
  }
}

/** The Calibration of a field against every walk a venue ships, the last walk held out of the fit. */
export function calibrationFixture(fieldId: string, overrides: Partial<CoverageCalibrationJson> = {}): CoverageCalibrationJson {
  return {
    venue_id: VENUE_ID,
    venue_version: VENUE_VERSION,
    field_id: fieldId,
    calibrated: true,
    reason: null,
    walk_count: 3,
    measurement_kind: "synthetic_reference",
    field_origin: { kind: "geometry", computed_by: "builtin_ray_caster", asked_of: null, is_estimate: true, note: "" },
    measurement_origin: { kind: "geometry", computed_by: "", asked_of: null, is_estimate: false, note: "made by a program from the venue's geometry" },
    fit: biasFitFixture(fieldId, "walks", { corrected_field_id: `${fieldId}-calibrated`, held_out_count: 36, held_out_by: "walk" }),
    ...overrides,
  }
}

/** Runs side by side as the gateway compares them: each with its quantities, and its distance from the baseline. */
export function comparisonFixture(runIds: readonly string[]): CompareRunsResponseJson {
  const quantity = (name: string, value: number): [string, number] => [name, value]
  const metricsOf = (runId: string): Record<string, number | null> =>
    Object.fromEntries([
      quantity("hop_delivery_ratio", runId === runIds[0] ? 0.97 : 0.94),
      quantity("mean_sinr_db", runId === runIds[0] ? 12.5 : 10.25),
      quantity("effective_throughput_mbps", runId === runIds[0] ? 4.2 : 3.6),
      quantity("packet_delivery_ratio", runId === runIds[0] ? 0.98 : 0.95),
    ])
  const unit = { hop_delivery_ratio: "ratio", mean_sinr_db: "dB", effective_throughput_mbps: "Mbit/s", packet_delivery_ratio: "ratio" }
  const baseline = runIds[0] ?? ""
  return {
    baseline_run_id: baseline,
    runs: runIds.map((runId) => ({ run_id: runId, scenario_id: "lab-workbench", engine_backend: "python_ref", confidence_level: "model_assumption", metrics: metricsOf(runId), unit })),
    deltas: Object.fromEntries(
      runIds.slice(1).map((runId) => [
        runId,
        Object.entries(metricsOf(baseline)).map(([metric, base]) => {
          const value = metricsOf(runId)[metric] ?? null
          return { metric, baseline: base ?? null, value, delta: base === null || value === null ? null : value - base, unit: unit[metric as keyof typeof unit] ?? "" }
        }),
      ]),
    ),
    comparable: true,
  }
}

/** Which stations to leave on, as the recommender answers it: the site's station is on in every way considered. */
export function recommendationFixture(): StationRecommendationResponseJson {
  const candidate = (stationIds: readonly string[], coverage: number, throughput: number, feasible: boolean): StationCombinationCandidateJson => ({
    station_ids: stationIds,
    coverage_ratio: coverage,
    mean_effective_throughput_mbps: throughput,
    mean_rsrp_dbm: -78,
    score: coverage + 0.2 - 0.001 * stationIds.length,
    feasible,
    is_estimate: true,
  })
  const candidates = [
    candidate([LIVE_STATION, OTHER_STATION], 0.98, 2.6, true),
    candidate([LIVE_STATION, OTHER_STATION, VIRTUAL_STATION], 1, 3.1, true),
    candidate([LIVE_STATION], 0.7, 1.4, false),
  ]
  return { candidates, recommended: candidates[0] ?? null, combinations_evaluated: 4, is_estimate: true }
}

/** One run of the user's listing. */
export function runSummaryFixture(runId: string): RunSummaryJson {
  return {
    run_id: runId,
    scenario_id: "lab-workbench",
    experiment_id: null,
    runner_state: "succeeded",
    termination_reason: "completed",
    confidence_level: "model_assumption",
    metrics: metricsSummaryFixture(),
  }
}

/** A smallest valid glTF 2.0 binary container: the twelve-byte header and one chunk, the glTF JSON. */
export function minimalGlbFixture(): Uint8Array<ArrayBuffer> {
  const json = new TextEncoder().encode(JSON.stringify({ asset: { version: "2.0" }, scenes: [{ nodes: [] }] }))
  const bytes = new Uint8Array(12 + 8 + json.length)
  bytes.set([0x67, 0x6c, 0x54, 0x46], 0)
  const view = new DataView(bytes.buffer)
  view.setUint32(4, 2, true)
  view.setUint32(8, bytes.length, true)
  view.setUint32(12, json.length, true)
  view.setUint32(16, 0x4e4f534a, true)
  bytes.set(json, 20)
  return bytes
}

/** A glTF 2.0 binary container with the given fault, for a test of what the gateway refuses. */
export function brokenGlbFixture(fault: "magic" | "version" | "length" | "chunk" | "short" | "json"): Uint8Array<ArrayBuffer> {
  const bytes = minimalGlbFixture()
  const view = new DataView(bytes.buffer)
  if (fault === "magic") {
    bytes.set([0x67, 0x6c, 0x54, 0x45], 0)
  } else if (fault === "version") {
    view.setUint32(4, 1, true)
  } else if (fault === "length") {
    view.setUint32(8, bytes.length + 8, true)
  } else if (fault === "chunk") {
    view.setUint32(16, 0x0042494e, true)
  } else if (fault === "json") {
    bytes.set([0x7b, 0x22, 0x61, 0x73, 0x73, 0x65, 0x74, 0x22, 0x3a, 0x7b, 0x22, 0x76, 0x65, 0x72, 0x73, 0x69, 0x6f, 0x6e, 0x22, 0x3a, 0x22, 0x31, 0x2e, 0x30], 20)
  }
  return fault === "short" ? bytes.slice(0, 14) : bytes
}

/** A copy of a document without some of its keys, for a test of what the page makes of a document that lacks them. */
export function withoutKeys<T extends object>(document: T, ...keys: readonly (keyof T)[]): Record<string, unknown> {
  return Object.fromEntries(Object.entries(document).filter(([key]) => !(keys as readonly string[]).includes(key)))
}
