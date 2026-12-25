/**
 * Fixtures for the twin's answers, in the exact JSON the contracts of `wsim/contracts/twin.py`
 * and `wsim/contracts/realtime.py` document. Tests build one fixture and override the fields a
 * case cares about, as the job pages' fixtures do.
 *
 * One small place runs through them all: a laboratory venue with two buildings and a pole that
 * belongs to a Live Site, a few base stations and as many terminals as a test asks for, and a run
 * of 100 ms windows over it. Where a terminal stands and what it measures follow from its number
 * and the window, so that a test can name a value without reading it off the fixture.
 */

import { metricsSummaryFixture, runManifestFixture } from "../../testing/jobFixtures"
import type {
  EngineBackendListResponseJson,
  EngineBackendStatusJson,
  PlaybackDetailResponseJson,
  PlaybackEventMarkerJson,
  PlaybackFrameJson,
  PlaybackFramesPageJson,
  PlaybackMetaJson,
  StationWindowSampleJson,
  TerminalWindowSampleJson,
  TwinRunManifestJson,
  TwinVenueJson,
} from "./types"

export const DIGESTS = {
  scenario: "a".repeat(64),
  buildPlan: "b".repeat(64),
  image: `sha256:${"c".repeat(64)}`,
} as const

export const RUN_ID = "run-1"
export const VENUE_ID = "lab-studio"
export const VENUE_VERSION = "1.0.0"

/** A run's manifest with the fields the Digital Twin adds to it. */
export function twinRunManifestFixture(overrides: Partial<TwinRunManifestJson> = {}): TwinRunManifestJson {
  return {
    ...runManifestFixture(),
    engine_image_digest: DIGESTS.image,
    engine_capability_api: "1.0.0",
    scenario_canonical_digest: DIGESTS.scenario,
    build_plan_digest: DIGESTS.buildPlan,
    engine_backend: "python_ref",
    venue_ref: `${VENUE_ID}@${VENUE_VERSION}`,
    window_ms: 100,
    confidence_level: "model_assumption",
    ...overrides,
  }
}

/** The laboratory: 40 m by 24 m, two buildings, a pole the Live Site owns, and some scenery. */
export function venueFixture(overrides: Partial<TwinVenueJson> = {}): TwinVenueJson {
  return {
    venue_id: VENUE_ID,
    version: VENUE_VERSION,
    name: "实验室",
    kind: "indoor_lab",
    seed: 42,
    description: "A laboratory with a robot dog on patrol.",
    bounds_m: [0, 40, 0, 24, 0, 4],
    coordinate_system: { basemap_uri: null, basemap_sha256: null, origin_note: "" },
    obstacles: [
      {
        obstacle_id: "bldg-a",
        name: "屏蔽间",
        shape: "box",
        position_m: [12, 8, 0],
        size_m: [8, 6, 3],
        rotation_deg: [0, 0, 0],
        footprint_m: null,
        material: "concrete",
        attenuation_db: 12,
        editable: true,
        site_locked: false,
      },
      {
        obstacle_id: "bldg-b",
        name: "机柜",
        shape: "box",
        position_m: [28, 15, 0],
        size_m: [10, 6, 2],
        rotation_deg: [0, 0, 0],
        footprint_m: null,
        material: "metal",
        attenuation_db: 20,
        editable: true,
        site_locked: false,
      },
      {
        obstacle_id: "rru-pole",
        name: "现场 RRU 支架",
        shape: "cylinder",
        position_m: [4, 20, 0],
        size_m: [0.4, 0.4, 3],
        rotation_deg: [0, 0, 0],
        footprint_m: null,
        material: "steel",
        attenuation_db: 3,
        editable: false,
        site_locked: true,
      },
    ],
    scenery: [
      {
        scenery_id: "road-1",
        kind: "road",
        name: "巡检通道",
        position_m: [0, 0, 0],
        size_m: [0, 0, 0],
        rotation_deg: [0, 0, 0],
        points_m: [
          [2, 12],
          [38, 12],
        ],
        attributes: {},
      },
      {
        scenery_id: "green-1",
        kind: "green",
        name: "草坪",
        position_m: [6, 4, 0],
        size_m: [8, 4, 0],
        rotation_deg: [0, 0, 0],
        points_m: [],
        attributes: {},
      },
      {
        scenery_id: "tree-1",
        kind: "tree",
        name: "树",
        position_m: [32, 4, 0],
        size_m: [1, 1, 2.5],
        rotation_deg: [0, 0, 0],
        points_m: [],
        attributes: {},
      },
      {
        scenery_id: "label-1",
        kind: "label",
        name: "控制室",
        position_m: [36, 20, 1],
        size_m: [0, 0, 0],
        rotation_deg: [0, 0, 0],
        points_m: [],
        attributes: {},
      },
    ],
    gltf_assets: [],
    routes: [],
    site_boundary: {
      has_live_site: true,
      locked_node_ids: [],
      locked_obstacle_ids: ["rru-pole"],
      boundary_statement: "The pole carries the Live Site's RRU and is never changed.",
      factory_default_snapshot_sha256: null,
    },
    precomputed_fields: [],
    ...overrides,
  }
}

/** How a test wants a run's cast and length. */
export interface PlaybackShape {
  readonly durationS?: number
  readonly windowMs?: number
  readonly stationCount?: number
  readonly terminalCount?: number
}

export const DEFAULT_DURATION_S = 60

export function terminalId(index: number): string {
  return `ue-${String(index).padStart(3, "0")}`
}

export function stationId(index: number): string {
  return `gnb-${String(index).padStart(2, "0")}`
}

/**
 * The moments a run's timeline marks, every five seconds from 10 s: a handover, an occlusion,
 * a burst of interference, a fault, and a control decision, in that order.
 */
export function playbackEventsFixture(): PlaybackEventMarkerJson[] {
  const kinds = ["handover", "occlusion", "interference", "fault", "control_decision"] as const
  return kinds.map((kind, index) => ({
    sim_time_s: 10 + index * 5,
    kind,
    node_id: kind === "fault" ? stationId(1) : terminalId(index + 1),
    label: kind === "handover" ? `${terminalId(2)} → ${stationId(2)}` : "",
  }))
}

/** The shape of a run and its static cast. Terminals are numbered from 1, stations from 1. */
export function playbackMetaFixture(shape: PlaybackShape = {}): PlaybackMetaJson {
  const durationS = shape.durationS ?? DEFAULT_DURATION_S
  const windowMs = shape.windowMs ?? 100
  const stationCount = shape.stationCount ?? 3
  const terminalCount = shape.terminalCount ?? 6
  const stations = Array.from({ length: stationCount }, (_, index) => ({
    node_id: stationId(index + 1),
    role: "gateway" as const,
    terminal_type: "base_station",
    position_m: [8 + index * 12, 22, 2.5] as const,
    serving_node_id: null,
  }))
  const terminals = Array.from({ length: terminalCount }, (_, index) => ({
    node_id: terminalId(index + 1),
    role: "terminal" as const,
    terminal_type: index % 2 === 0 ? "pedestrian" : "agv",
    position_m: terminalPosition(index + 1, 0),
    serving_node_id: servingStationOf(index + 1, stationCount),
  }))
  return {
    run_id: RUN_ID,
    scenario_id: "lab-studio",
    duration_s: durationS,
    window_ms: windowMs,
    frame_count: Math.ceil(durationS / (windowMs / 1000)),
    engine_backend: "python_ref",
    confidence_level: "model_assumption",
    nodes: [...stations, ...terminals],
    events: playbackEventsFixture().filter((event) => event.sim_time_s < durationS),
  }
}

/** Where terminal number `number` stands at the start of window `windowIndex`: it walks the aisle. */
export function terminalPosition(number: number, windowIndex: number): readonly [number, number, number] {
  const step = 0.4 * windowIndex
  return [3 + ((number * 2.7 + step) % 34), 4 + ((number * 1.9) % 14), 0.6]
}

/** Which base station serves terminal number `number`: they are shared out among the stations in turn. */
export function servingStationOf(number: number, stationCount: number): string {
  return stationId((number - 1) % stationCount + 1)
}

/** The terminal that hands over in this run, and the window it does so in. */
export const HANDOVER = { terminal: terminalId(4), windowIndex: 120, from: stationId(1), to: stationId(2) } as const

/** The windows in which terminal 5 is behind a building, and the building it is behind. */
export const OCCLUSION = { terminal: terminalId(5), fromWindow: 200, toWindow: 240, obstacleId: "bldg-b" } as const

/** What one terminal measures over one window. */
export function terminalSampleFixture(number: number, windowIndex: number, stationCount = 3): TerminalWindowSampleJson {
  const occluded = terminalId(number) === OCCLUSION.terminal && windowIndex >= OCCLUSION.fromWindow && windowIndex < OCCLUSION.toWindow
  const handedOver = terminalId(number) === HANDOVER.terminal && windowIndex >= HANDOVER.windowIndex
  return {
    node_id: terminalId(number),
    position_m: terminalPosition(number, windowIndex),
    serving_node_id: handedOver ? HANDOVER.to : servingStationOf(number, stationCount),
    rsrp_dbm: -95 + ((number * 3 + windowIndex) % 20),
    sinr_db: 6 + ((number + windowIndex) % 14),
    effective_throughput_mbps: Number(((number % 5) * 1.5 + (windowIndex % 7) * 0.25).toFixed(2)),
    queue_depth: (number + windowIndex) % 9,
    lost_packets: (windowIndex * number) % 3,
    retransmissions: windowIndex % 4 === 0 ? 1 : 0,
    mean_latency_ms: 8 + ((number + windowIndex) % 11),
    occluded,
    occluding_obstacle_ids: occluded ? [OCCLUSION.obstacleId] : [],
    prb_used: (number + windowIndex) % 12,
    handover_count: handedOver ? 1 : 0,
  }
}

/** The second station is off from window 300 to window 360. */
export const OFFLINE = { stationIndex: 1, fromWindow: 300, toWindow: 360 } as const

/** What one base station measures over one window. A station that is off serves nothing and allocates nothing. */
export function stationSampleFixture(nodeId: string, index: number, windowIndex: number, terminalCount: number): StationWindowSampleJson {
  const online = !(index === OFFLINE.stationIndex && windowIndex >= OFFLINE.fromWindow && windowIndex < OFFLINE.toWindow)
  if (!online) {
    return {
      node_id: nodeId,
      online: false,
      attached_terminals: 0,
      downlink_throughput_mbps: 0,
      uplink_throughput_mbps: 0,
      prb_utilization: 0,
      load: 0,
    }
  }
  return {
    node_id: nodeId,
    online: true,
    attached_terminals: Math.floor(terminalCount / (index + 1)) - Math.floor(terminalCount / (index + 2)),
    downlink_throughput_mbps: Number((12.5 + index * 3 + (windowIndex % 4) * 0.5).toFixed(2)),
    uplink_throughput_mbps: Number((3.25 + index * 0.75).toFixed(2)),
    prb_utilization: Number((((index + 1) * 0.18 + (windowIndex % 5) * 0.04) % 1).toFixed(2)),
    load: Number((((index + 1) * 0.15 + (windowIndex % 3) * 0.05) % 1).toFixed(2)),
  }
}

/** One window of the run. */
export function playbackFrameFixture(
  windowIndex: number,
  shape: PlaybackShape = {},
): PlaybackFrameJson {
  const meta = playbackMetaFixture(shape)
  const windowS = meta.window_ms / 1000
  const stationCount = shape.stationCount ?? 3
  const terminals = meta.nodes.filter((node) => node.role === "terminal")
  const stations = meta.nodes.filter((node) => node.role === "gateway")
  return {
    window_index: windowIndex,
    start_s: Number((windowIndex * windowS).toFixed(6)),
    stop_s: Number(((windowIndex + 1) * windowS).toFixed(6)),
    network: metricsSummaryFixture({ mean_sinr_db: 12 + (windowIndex % 5) }),
    stations: stations.map((station, index) => stationSampleFixture(station.node_id, index, windowIndex, terminals.length)),
    terminals: terminals.map((_terminal, index) => terminalSampleFixture(index + 1, windowIndex, stationCount)),
    handovers:
      windowIndex === HANDOVER.windowIndex
        ? [
            {
              sim_time_s: Number((windowIndex * windowS).toFixed(6)),
              node_id: HANDOVER.terminal,
              previous_station_id: HANDOVER.from,
              target_station_id: HANDOVER.to,
              reason: "A3",
            },
          ]
        : [],
  }
}

/** One page of a run's frames, as the gateway answers it: fewer than the limit at the end of the run. */
export function playbackFramesPageFixture(
  fromIdx: number,
  limit: number,
  shape: PlaybackShape = {},
): PlaybackFramesPageJson {
  const meta = playbackMetaFixture(shape)
  const frames = Array.from({ length: Math.max(0, Math.min(limit, meta.frame_count - fromIdx)) }, (_, index) =>
    playbackFrameFixture(fromIdx + index, shape),
  )
  return {
    run_id: RUN_ID,
    from_idx: fromIdx,
    limit,
    total_frames: meta.frame_count,
    frames,
    next_from_idx: fromIdx + frames.length < meta.frame_count ? fromIdx + frames.length : null,
  }
}

/** One node's detail in one window: a grant of four blocks every other slot, and two packets. */
export function playbackDetailFixture(windowIndex: number, nodeId: string, slotDurationS = 0.001): PlaybackDetailResponseJson {
  return {
    run_id: RUN_ID,
    window_idx: windowIndex,
    node_id: nodeId,
    // The engine numbers a slot across the whole run, as the clock's time over the slot's length:
    // window 120 of 100 ms holds slots 12000 to 12099 when a slot is a millisecond. The node is
    // given four blocks in every other slot of the window, from a start three blocks further on each time.
    prb_allocations: Array.from({ length: 5 }, (_, index) => ({
      slot_index: Math.round((windowIndex * 0.1) / slotDurationS) + index * 2,
      node_id: nodeId,
      link_direction: "uplink" as const,
      start_prb: (index * 3) % 48,
      prb_count: 4,
    })),
    packets: [
      {
        sim_time_s: windowIndex * 0.1 + 0.012,
        lineage: { flow_id: "video", flow_packet_id: "p-1", hop_id: 0, transmission_id: "t-1", attempt_id: 1 },
        src_node_id: nodeId,
        src_interface_id: "rf0",
        dst_node_id: stationId(1),
        dst_interface_id: "rf0",
        delivered_hop: true,
        rx_power_dbm: -88.5,
        interference_dbm: -104.2,
        noise_dbm: -98.1,
        effective_sinr_db: 9.9,
        per: 0.01,
        failure_reason: null,
        rng_stream_id: `phy:${nodeId}`,
      },
      {
        sim_time_s: windowIndex * 0.1 + 0.054,
        lineage: { flow_id: "video", flow_packet_id: "p-2", hop_id: 0, transmission_id: "t-2", attempt_id: 2 },
        src_node_id: nodeId,
        src_interface_id: "rf0",
        dst_node_id: stationId(1),
        dst_interface_id: "rf0",
        delivered_hop: false,
        rx_power_dbm: -97.4,
        interference_dbm: -90.3,
        noise_dbm: -98.1,
        effective_sinr_db: 1.2,
        per: 0.42,
        failure_reason: "CRC_FAILED",
        rng_stream_id: `phy:${nodeId}`,
      },
    ],
  }
}

/** Both engine backends as a host that has no container image answers. */
export function engineBackendsFixture(overrides: Partial<EngineBackendStatusJson> = {}): EngineBackendListResponseJson {
  return {
    backends: [
      { backend: "python_ref", available: true, reason: null, image_digest: null, engine_capability_api: "1.1.0", ...overrides },
      {
        backend: "ns3_5g_lena",
        available: false,
        reason: "docker_image_not_found",
        image_digest: null,
        engine_capability_api: null,
      },
    ],
  }
}
