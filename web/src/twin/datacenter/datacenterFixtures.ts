/**
 * Fixtures of the Run Data Center's answers, in the exact JSON the contracts document: the field
 * dictionary `DataDictionaryService` builds by reflection, a run as the console lists it, a
 * Collected Data Asset, a correlation report, and the snapshots of a twin session.
 */

import { metricsSummaryFixture } from "../../testing/jobFixtures"
import type { CorrelationAnalysisResponseJson, DataOriginJson, TwinSnapshotListResponseJson, TwinSnapshotResponseJson } from "../api/types"
import { twinRunManifestFixture } from "../api/twinFixtures"
import type { AssetSummaryJson, DataDictionaryJson, DataRunManifestJson, RunSummaryJson } from "./datacenterApi"

export const DICTIONARY_PATH = "/api/v1/twin/data-dictionary"
export const RUN_ID = "run-1"
export const SESSION_ID = "session-1"

/** A value the scenario set, as the gateway answers the origin of a field of the engine's manifest or of a window's bounds. */
const CONFIGURED: DataOriginJson = { kind: "configuration", computed_by: "", asked_of: null, is_estimate: false, note: "" }
/** A quantity the engine counted in a run: a hop's power or its failure, or a terminal's reading over a window. */
const ENGINE_STATISTIC: DataOriginJson = { kind: "engine_statistic", computed_by: "simulation_engine", asked_of: null, is_estimate: false, note: "" }

/** The dictionary of a host whose engine declares a few knobs, beside the traces, a window and a realtime event. */
export function dictionaryFixture(): DataDictionaryJson {
  return {
    engine_capability_api: "1.0.0",
    sources: [
      { source_id: "engine_manifest", title: "Engine Capability Manifest", model: "EngineCapabilityManifest", schema_sha256: "1".repeat(64), field_count: 2 },
      { source_id: "packet_trace", title: "Packet trace", model: "PacketEventRecord", schema_sha256: "2".repeat(64), field_count: 4 },
      { source_id: "playback_frame", title: "Playback window", model: "PlaybackFrame", schema_sha256: "3".repeat(64), field_count: 2 },
      { source_id: "realtime_event", title: "Realtime event (IDL v1)", model: "RealtimeEventBatch", schema_sha256: "4".repeat(64), field_count: 1 },
    ],
    fields: [
      { source_id: "engine_manifest", path: "engine_capability_api", type: "string", unit: null, description: "The capability API of the engine.", sample: "1.0.0", origin: CONFIGURED },
      { source_id: "engine_manifest", path: "knobs.node.enabled.value", type: "boolean", unit: null, description: "Whether a node is on the air.", sample: true, origin: CONFIGURED },
      // An identifier is not a quantity: nothing stands behind it, and its origin is null.
      { source_id: "packet_trace", path: "flow_id", type: "string", unit: null, description: "The flow a packet belongs to.", sample: "flow-1", origin: null },
      // A description and a sample a person collected may begin the way a spreadsheet formula does.
      { source_id: "packet_trace", path: "rx_power_dbm", type: "number", unit: "dBm", description: "=HYPERLINK(\"http://x\")", sample: -88.5, origin: ENGINE_STATISTIC },
      { source_id: "packet_trace", path: "failure_reason", type: "string", unit: null, description: "Why a hop failed, as LOW_SINR or CRC_FAILED.", sample: "+SUM(A1:A9)", origin: ENGINE_STATISTIC },
      { source_id: "packet_trace", path: "effective_sinr_db", type: "number", unit: "dB", description: "The effective SINR of a hop.", sample: 9.9, origin: ENGINE_STATISTIC },
      { source_id: "playback_frame", path: "terminals[].rsrp_dbm", type: "number", unit: "dBm", description: "A terminal's reference signal power over a window.", sample: -95, origin: ENGINE_STATISTIC },
      { source_id: "playback_frame", path: "terminals[].serving_node_id", type: "string", unit: null, description: "The station serving a terminal.", sample: null, origin: ENGINE_STATISTIC },
      {
        source_id: "realtime_event",
        path: "events[].payload",
        type: "object",
        unit: null,
        description: "",
        sample: { position_m: [1, 2, 0] },
        origin: { kind: "network_event", computed_by: "", asked_of: null, is_estimate: false, note: "a collector's report from the Live Site, as the stream gave it" },
      },
    ],
  }
}

/** One run as `GET /api/v1/runs` lists it. */
export function runSummaryFixture(overrides: Partial<RunSummaryJson> = {}): RunSummaryJson {
  return {
    run_id: RUN_ID,
    scenario_id: "lab-studio",
    experiment_id: null,
    runner_state: "succeeded",
    termination_reason: "completed",
    confidence_level: "model_assumption",
    metrics: metricsSummaryFixture(),
    ...overrides,
  }
}

/** The manifest of a run that bound two assets and computed two intermediate tables; one asset a measured SINR trace may be built on. */
export function dataRunManifestFixture(overrides: Partial<DataRunManifestJson> = {}): DataRunManifestJson {
  return {
    ...twinRunManifestFixture(),
    asset_digests: { "walk-1@1.0.0": "b".repeat(64), "sinr-1@2.0.0": "a".repeat(64) },
    materialized_ir_digests: { channel_trace_tensor: "c".repeat(64), antenna_gain_grid: "9".repeat(64) },
    locked_plugins: [
      { plugin_id: "plugins_examples.handover_a3", version: "1.0.0", kind: "control_policy", manifest_sha256: "e".repeat(64), dependencies_lock_hash: "f".repeat(64) },
    ],
    ...overrides,
  }
}

/** One Collected Data Asset as `GET /api/v1/assets` lists it. */
export function assetSummaryFixture(overrides: Partial<AssetSummaryJson> = {}): AssetSummaryJson {
  return {
    asset_id: "walk-1",
    version: "1.0.0",
    kind: "link_loss_or_snr",
    sha256: "b".repeat(64),
    owner_user_id: null,
    created_at: "2026-12-20T08:00:00Z",
    has_reference_signal_power_s: false,
    has_noise_plus_interference: false,
    has_full_psd: false,
    usable_as_measured_sinr_trace: false,
    ...overrides,
  }
}

/** Why a terminal's SINR moved: two factors, one of which explains most of it. */
export function correlationFixture(overrides: Partial<CorrelationAnalysisResponseJson> = {}): CorrelationAnalysisResponseJson {
  return {
    run_id: RUN_ID,
    baseline_run_id: null,
    node_id: "ue-002",
    window_idx: null,
    metric: "sinr_db",
    factors: [
      { kind: "occlusion", correlation: -0.82, contribution: 0.61, node_id: "ue-002", explanation: "A body of the venue stood on the terminal's path in the windows where its SINR fell." },
      { kind: "handover", correlation: -0.47, contribution: 0.27, node_id: "ue-002", explanation: "The terminal changed its serving station in some of those windows." },
      { kind: "interference", correlation: 0.02, contribution: 0.02, node_id: null, explanation: "No jammer was emitting while the metric fell." },
    ],
    primary_factor: "occlusion",
    summary: "The SINR of ue-002 fell in 24 windows; paths blocked by bodies of the venue line up most closely with the fall. This is a correlation, not a proven cause.",
    ...overrides,
  }
}

/** One snapshot of a session, as the gateway keeps it. */
export function snapshotResponseFixture(overrides: Partial<TwinSnapshotResponseJson["snapshot"]> = {}): TwinSnapshotResponseJson {
  return {
    snapshot: {
      snapshot_id: "snap-1",
      name: "第十秒的视角",
      session_id: SESSION_ID,
      run_id: RUN_ID,
      sim_time_s: 10,
      state: { camera: { preset: "follow", node_id: "ue-002" }, parameters: { tx_power_dbm: 23 } },
      ...overrides,
    },
    created_at: "2026-12-26T03:00:00Z",
  }
}

export function snapshotListFixture(snapshots: readonly TwinSnapshotResponseJson[] = [snapshotResponseFixture()]): TwinSnapshotListResponseJson {
  return { snapshots: [...snapshots] }
}
