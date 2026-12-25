/**
 * Fixtures of the High-Speed Heterogeneous Network preset and of the factory's five demonstrations,
 * in the exact JSON `presets_examples/high_speed_heterogeneous.py` and
 * `presets_examples/venues/factory_demo.py` put in them: the corridor's thousand terminals with
 * relays, monitors and jammers among them, and the hall's five sixty-second scenes.
 */

import { venueFixture } from "../api/twinFixtures"
import type {
  EngineBackendListResponseJson,
  TimelineActionJson,
  TwinSceneBundleJson,
  TwinSceneBundleListResponseJson,
  TwinSceneBundleResponseJson,
  TwinSessionResponseJson,
} from "../api/types"
import type { RunSummaryJson } from "../datacenter/datacenterApi"
import { runSummaryFixture } from "../datacenter/datacenterFixtures"
import type { JobResource } from "../../pages/jobs/jobsApi"

export const PRESET_VENUE_ID = "high-speed-hetero"
export const PRESET_BUNDLE_ID = "high-speed-hetero"
export const FACTORY_VENUE_ID = "factory-demo"

/** How many nodes of each kind the standard preset holds. */
export const STANDARD_MIX = {
  stations: 20,
  pedestrians: 300,
  trains: 200,
  cars: 300,
  uavs: 100,
  cameras: 100,
  relays: 40,
  monitors: 30,
  jammers: 10,
} as const

/** How a test wants the preset's scale: how many nodes of each kind; the standard scale for a kind it does not name. */
export type HighSpeedShape = { readonly [Kind in keyof typeof STANDARD_MIX]?: number }

const PROFILE_ROLE: Readonly<Record<string, string>> = {
  "hs-base-station": "gateway",
  "hs-relay": "relay",
  "hs-monitor": "passive_monitor",
  "hs-jammer": "jammer",
  "hs-pedestrian": "terminal",
  "hs-train": "terminal",
  "hs-car": "terminal",
  "hs-uav": "terminal",
  "hs-camera": "terminal",
}

/** One node of the corridor as its scenario writes it. */
interface NodeSpec {
  readonly id: string
  readonly profileId: string
  readonly position: readonly [number, number, number]
  readonly metadata: Readonly<Record<string, string>>
}

/** The nodes of the corridor at the scale asked for, in the order the preset lists them. */
function nodesOf(shape: HighSpeedShape): NodeSpec[] {
  const count = (kind: keyof typeof STANDARD_MIX): number => shape[kind] ?? STANDARD_MIX[kind]
  const nodes: NodeSpec[] = []
  for (let index = 0; index < count("stations"); index += 1) {
    nodes.push({ id: `bs-${String(index + 1).padStart(2, "0")}`, profileId: "hs-base-station", position: [index * 600, 40, 25], metadata: { terminal_type: "base_station" } })
  }
  for (let index = 0; index < count("relays"); index += 1) {
    nodes.push({ id: `relay-${String(index + 1).padStart(2, "0")}`, profileId: "hs-relay", position: [index * 600 + 300, -120, 12], metadata: { terminal_type: "relay" } })
  }
  for (let index = 0; index < count("monitors"); index += 1) {
    nodes.push({ id: `mon-${String(index + 1).padStart(2, "0")}`, profileId: "hs-monitor", position: [index * 400, 180, 8], metadata: { terminal_type: "passive_monitor" } })
  }
  for (let index = 0; index < count("jammers"); index += 1) {
    nodes.push({ id: `jam-${String(index + 1).padStart(2, "0")}`, profileId: "hs-jammer", position: [900 + index * 1200, 150, 10], metadata: { terminal_type: "jammer" } })
  }
  for (let index = 0; index < count("pedestrians"); index += 1) {
    nodes.push({ id: `ue-ped-${String(index).padStart(3, "0")}`, profileId: "hs-pedestrian", position: [40 + (index % 15) * 6, -290 + (index % 15) * 2, 1.5], metadata: { terminal_type: "pedestrian", speed_mps: "1.2" } })
  }
  for (let index = 0; index < count("trains"); index += 1) {
    nodes.push({ id: `ue-veh-${String(index).padStart(3, "0")}`, profileId: "hs-train", position: [-600 + index * 8, 0, 3], metadata: { terminal_type: "vehicle", on_board: "train", speed_mps: "97.222" } })
  }
  for (let index = 0; index < count("cars"); index += 1) {
    nodes.push({ id: `ue-veh-${String(count("trains") + index).padStart(3, "0")}`, profileId: "hs-car", position: [-600 + index * 40, 60, 1], metadata: { terminal_type: "vehicle", on_board: "car", speed_mps: "33.333" } })
  }
  for (let index = 0; index < count("uavs"); index += 1) {
    nodes.push({ id: `ue-uav-${String(index).padStart(3, "0")}`, profileId: "hs-uav", position: [-600 + index * 120, -300, 100], metadata: { terminal_type: "uav", speed_mps: "20.0" } })
  }
  for (let index = 0; index < count("cameras"); index += 1) {
    nodes.push({ id: `ue-cam-${String(index).padStart(3, "0")}`, profileId: "hs-camera", position: [(index % 20) * 600, -30, 6], metadata: { terminal_type: "fixed_camera" } })
  }
  return nodes
}

/** The high-speed heterogeneous preset as `GET /api/v1/twin/presets/high-speed-heterogeneous` answers it. */
export function highSpeedPresetFixture(shape: HighSpeedShape = {}): TwinSceneBundleResponseJson {
  const nodes = nodesOf(shape)
  const venue = venueFixture({ venue_id: PRESET_VENUE_ID, name: "高速异构走廊", kind: "high_speed_corridor", bounds_m: [-600, 12600, -800, 800, 0, 500], obstacles: [], scenery: [], site_boundary: { has_live_site: false, locked_node_ids: [], locked_obstacle_ids: [], boundary_statement: "", factory_default_snapshot_sha256: null } })
  const bundle: TwinSceneBundleJson = {
    bundle_id: PRESET_BUNDLE_ID,
    name: "高速异构：二十座基站与一千个异构终端的六十秒",
    description: "Twenty base stations along a high-speed corridor serve a thousand heterogeneous terminals for sixty seconds.",
    venue: { venue_id: venue.venue_id, version: venue.version, sha256: "e".repeat(64) },
    scenario: {
      scenario_id: PRESET_BUNDLE_ID,
      base_seed: 42,
      duration_s: 60,
      node_profiles: Object.fromEntries(Object.keys(PROFILE_ROLE).map((profileId) => [profileId, { profile_id: profileId, role: PROFILE_ROLE[profileId] }])),
      nodes: Object.fromEntries(
        nodes.map((node) => [node.id, { node_id: node.id, profile_id: node.profileId, subnet_ids: ["air"], position_m: [...node.position], metadata: { ...node.metadata } }]),
      ),
      logical_links: Object.fromEntries(
        nodes
          .filter((node) => node.metadata["terminal_type"] !== undefined && PROFILE_ROLE[node.profileId] === "terminal")
          .map((node, index) => [`link-${node.id}`, { link_id: `link-${node.id}`, src_node_id: node.id, src_interface_id: "rf0", dst_node_id: `bs-${String((index % (shape.stations ?? STANDARD_MIX.stations)) + 1).padStart(2, "0")}`, dst_interface_id: "rf0", link_role: "access" }]),
      ),
      traffic_flows: Object.fromEntries(
        nodes.filter((node) => PROFILE_ROLE[node.profileId] === "terminal").map((node) => [
          `${node.id}-up`,
          {
            flow_id: `${node.id}-up`,
            src_node_id: node.id,
            dst_node_id: "bs-01",
            model: { type: "traffic.poisson.v1", params: { rate_pps: 1 } },
            start_s: 0,
            stop_s: 60,
            packet_size_bytes: 256,
            mcs: 0,
          },
        ]),
      ),
      jammers: {},
      faults: {},
    },
    timeline_actions: [
      { action_id: "sample-train-10", kind: "sample", at_s: 10, target_id: "ue-veh-000", params: { metric: "sinr_db" } },
    ],
    binding_map: {
      raw_to_node_id: { "TRAIN-E1-01": "ue-veh-000", "CAR-000": "ue-veh-200", "UAV-000": "ue-uav-000" },
      raw_to_interface_id: { rf: "rf0" },
      raw_time_origin_iso: "2026-11-20T08:00:00.000Z",
    },
  }
  return { bundle, sha256: "f".repeat(64), owner_user_id: null, created_at: "2026-12-26T02:00:00Z" }
}

/** The corridor's bounds: twelve kilometres long from x = -600 m, eight hundred metres across. */
const CORRIDOR_BOUNDS: readonly [number, number, number, number, number, number] = [-600, 12600, -800, 800, 0, 500]

/** The corridor's venue as its document route answers it. */
export function highSpeedVenueResponse(): { readonly venue: ReturnType<typeof venueFixture>; readonly sha256: string; readonly owner_user_id: string | null; readonly created_at: string } {
  return {
    venue: venueFixture({
      venue_id: PRESET_VENUE_ID,
      name: "高速异构走廊",
      kind: "high_speed_corridor",
      bounds_m: CORRIDOR_BOUNDS,
      obstacles: [],
      scenery: [],
      site_boundary: { has_live_site: false, locked_node_ids: [], locked_obstacle_ids: [], boundary_statement: "", factory_default_snapshot_sha256: null },
    }),
    sha256: "e".repeat(64),
    owner_user_id: null,
    created_at: "2026-12-26T02:00:00Z",
  }
}

/** The engine backends as a host that has no container image of the containerized engine answers. */
export function enginesWithoutLenaFixture(): EngineBackendListResponseJson {
  return {
    backends: [
      { backend: "python_ref", available: true, reason: null, image_digest: null, engine_capability_api: "1.1.0" },
      { backend: "ns3_5g_lena", available: false, reason: "docker_image_not_found", image_digest: null, engine_capability_api: null },
    ],
  }
}

/** The engine backends as a host that can run the containerized engine answers. */
export function enginesWithLenaFixture(): EngineBackendListResponseJson {
  return {
    backends: [
      { backend: "python_ref", available: true, reason: null, image_digest: null, engine_capability_api: "1.1.0" },
      { backend: "ns3_5g_lena", available: true, reason: null, image_digest: `sha256:${"c".repeat(64)}`, engine_capability_api: "1.1.0" },
    ],
  }
}

/** The session a run of the preset opens. */
export function highSpeedSessionFixture(overrides: Partial<TwinSessionResponseJson> = {}): TwinSessionResponseJson {
  return {
    session_id: "session-hs",
    owner_user_id: "usr-researcher",
    engine_backend: "python_ref",
    window_ms: 100,
    venue: { venue_id: PRESET_VENUE_ID, version: "1.0.0", sha256: "e".repeat(64) },
    latest_edit_seq: null,
    base_run_id: null,
    created_at: "2026-12-26T03:00:00Z",
    updated_at: "2026-12-26T03:00:00Z",
    ...overrides,
  }
}

/** The job a run of the preset queues, as its submission and each later reading answer it. */
export function highSpeedJobFixture(status: "pending" | "running" | "succeeded" | "failed" | "cancelled", overrides: Partial<JobResource> = {}): JobResource {
  return {
    job_id: "job-hs",
    idempotency_key: "twin:session-hs:1",
    job_kind: "single_run",
    status,
    target_ref_id: "",
    submitted_host: "gateway-diagnostic",
    error_code: null,
    result: status === "succeeded" ? { run_id: "run-hs" } : {},
    submitted_by_user_id: "usr-researcher",
    ...overrides,
  }
}

/** A run of the corridor as the console lists it. */
export function highSpeedRunFixture(runId: string, confidence = "model_assumption"): RunSummaryJson {
  return runSummaryFixture({ run_id: runId, scenario_id: PRESET_BUNDLE_ID, confidence_level: confidence })
}

/** The five demonstrations of the factory hall as `GET /api/v1/twin/scenes?venue_id=factory-demo` lists them. */
export const FACTORY_DEMO_IDS: readonly string[] = [
  "factory-demo-agv-inspection",
  "factory-demo-field-reconstruction",
  "factory-demo-video-backhaul",
  "factory-demo-robot-coordination",
  "factory-demo-bs-coordination",
]

export const FACTORY_DEMO_NAMES: Readonly<Record<string, string>> = {
  "factory-demo-agv-inspection": "AGV 移动巡检",
  "factory-demo-field-reconstruction": "无线场重构",
  "factory-demo-video-backhaul": "多路视频回传",
  "factory-demo-robot-coordination": "机器人协同控制",
  "factory-demo-bs-coordination": "基站协同调控",
}

/** The scene library's listing of the factory hall. */
export function factoryScenesFixture(): TwinSceneBundleListResponseJson {
  return {
    bundles: FACTORY_DEMO_IDS.map((bundleId) => ({
      bundle_id: bundleId,
      name: FACTORY_DEMO_NAMES[bundleId] ?? bundleId,
      venue_id: FACTORY_VENUE_ID,
      venue_version: "1.0.0",
      sha256: bundleId.slice(-1).repeat(64),
      owner_user_id: null,
      created_at: "2026-12-26T02:00:00Z",
    })),
  }
}

/** One of the factory's demonstrations, with its story, its traffic and its script. */
export function factoryDemoBundleFixture(bundleId: string): TwinSceneBundleResponseJson {
  const stories: Readonly<Record<string, string>> = {
    "factory-demo-agv-inspection": "Both AGVs are sent along their routes and report where they are as they go.",
    "factory-demo-field-reconstruction": "The field is read wherever the AGVs stand, again and again as they move.",
    "factory-demo-video-backhaul": "Each AGV sends four video streams at once; the forklift crosses their aisles.",
    "factory-demo-robot-coordination": "Both AGVs are commanded at the same moments and answer, so that they work together.",
    "factory-demo-bs-coordination": "The second base station is taken off the air for twenty seconds; then it is brought back.",
  }
  const scripts: Readonly<Record<string, readonly TimelineActionJson[]>> = {
    "factory-demo-agv-inspection": [
      { action_id: "move-agv-01-10", kind: "move", at_s: 10, target_id: "agv-01", params: { route_id: "agv-patrol-1" } },
      { action_id: "move-agv-02-25", kind: "move", at_s: 25, target_id: "agv-02", params: { route_id: "agv-patrol-2" } },
    ],
    "factory-demo-field-reconstruction": [{ action_id: "sample-agv-01-05", kind: "sample", at_s: 5, target_id: "agv-01", params: { metric: "rsrp_dbm" } }],
    "factory-demo-video-backhaul": [{ action_id: "move-forklift-15", kind: "move", at_s: 15, target_id: "forklift-01", params: { route_id: "forklift-route" } }],
    "factory-demo-robot-coordination": [
      { action_id: "move-agv-01-10", kind: "move", at_s: 10, target_id: "agv-01", params: { route_id: "agv-patrol-1" } },
      { action_id: "move-agv-02-10", kind: "move", at_s: 10, target_id: "agv-02", params: { route_id: "agv-patrol-2" } },
    ],
    "factory-demo-bs-coordination": [
      { action_id: "bs-2-off-20", kind: "station_switch", at_s: 20, target_id: "bs-2", params: { on: false } },
      { action_id: "bs-2-on-40", kind: "station_switch", at_s: 40, target_id: "bs-2", params: { on: true } },
    ],
  }
  const nodes: Record<string, unknown> = {}
  for (const id of ["bs-1", "bs-2", "agv-01", "agv-02", "forklift-01"]) {
    nodes[id] = { node_id: id, profile_id: id.startsWith("bs") ? "hall-station" : "hall-vehicle", subnet_ids: ["hall"], position_m: [10, 10, 1], metadata: {} }
  }
  const flows: Record<string, unknown> = {}
  for (const id of ["agv-01", "agv-02", "forklift-01"]) {
    flows[`${id}-up`] = { flow_id: `${id}-up`, src_node_id: id, dst_node_id: "bs-1", model: { type: "traffic.poisson.v1", params: { rate_pps: 2 } }, start_s: 0, stop_s: 60, packet_size_bytes: 256, mcs: 0 }
  }
  return {
    bundle: {
      bundle_id: bundleId,
      name: FACTORY_DEMO_NAMES[bundleId] ?? bundleId,
      description: stories[bundleId] ?? "",
      venue: { venue_id: FACTORY_VENUE_ID, version: "1.0.0", sha256: "a".repeat(64) },
      scenario: {
        scenario_id: bundleId,
        base_seed: 42,
        duration_s: 60,
        node_profiles: { "hall-station": { profile_id: "hall-station", role: "gateway" }, "hall-vehicle": { profile_id: "hall-vehicle", role: "terminal" } },
        nodes,
        logical_links: {},
        traffic_flows: flows,
        jammers: {},
        faults: {},
      },
      timeline_actions: scripts[bundleId] ?? [],
      binding_map: { raw_to_node_id: { "AGV-01": "agv-01", "AGV-02": "agv-02", "FL-01": "forklift-01" }, raw_to_interface_id: { rf: "rf0" }, raw_time_origin_iso: "2026-11-20T08:00:00.000Z" },
    },
    sha256: bundleId.slice(-1).repeat(64),
    owner_user_id: null,
    created_at: "2026-12-26T02:00:00Z",
  }
}
