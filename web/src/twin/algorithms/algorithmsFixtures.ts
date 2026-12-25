/**
 * Fixtures of the algorithm benchmark's answers, in the exact JSON the contracts of
 * `wsim/contracts/twin.py` document and the registry of `wsim/twin/algorithms.py` gives: the three
 * algorithms the platform ships (`plugins_examples/twin_algorithms.py`), their parameter schemas,
 * and the results they make — and a fourth, of the kind a research group registers, so that a test
 * can see the page take to an algorithm it has never heard of.
 */

import type {
  AlgorithmBenchmarkInputJson,
  AlgorithmBenchmarkResultJson,
  AlgorithmPipelineStepJson,
  AlgorithmSummaryJson,
  EngineBackendListResponseJson,
} from "../api/types"
import { DIGESTS } from "../api/twinFixtures"
import { twinRunManifestFixture } from "../api/twinFixtures"

export const VI_RT_ID = "plugins_examples.virt_rt_benchmark"
export const MC_FM_ID = "plugins_examples.mc_fm_benchmark"
export const RA_CTC_ID = "plugins_examples.ra_ctc_benchmark"
/** An algorithm registered over HTTP by a research group: not one the console knows by name. */
export const CUSTOM_ID = "research.flow_matching_benchmark"

export const PLUGIN_VERSION = "1.0.0"

/** The input an algorithm is run on when a person names none: the seed alone. */
export function benchmarkInputFixture(overrides: Partial<AlgorithmBenchmarkInputJson> = {}): AlgorithmBenchmarkInputJson {
  return {
    run_id: null,
    venue_id: null,
    dataset_uri: null,
    dataset_sha256: null,
    seed: 42,
    ...overrides,
  }
}

const INTEGER = { type: "integer", minimum: 1 } as const

/** The three algorithms the platform ships, as `GET /api/v1/twin/algorithms` lists them. */
export function builtinAlgorithmsFixture(): AlgorithmSummaryJson[] {
  return [
    {
      plugin_id: VI_RT_ID,
      plugin_version: PLUGIN_VERSION,
      algorithm_id: VI_RT_ID,
      name: "VI-RT: dynamic paths, solved incrementally",
      provenance: "registered",
      param_schema: {
        type: "object",
        additionalProperties: false,
        properties: {
          frames: { ...INTEGER, default: 12, maximum: 200 },
          rays: { ...INTEGER, default: 120, maximum: 2000 },
          move_m: { type: "number", exclusiveMinimum: 0, default: 1.0 },
          reuse_tolerance_m: { type: "number", minimum: 0, default: 0.5 },
        },
      },
      metric_names: ["incremental_ms", "full_ms", "speedup", "rays_reused", "rays_traced", "frames"],
    },
    {
      plugin_id: MC_FM_ID,
      plugin_version: PLUGIN_VERSION,
      algorithm_id: MC_FM_ID,
      name: "MC-FM: a wireless field reconstructed from sparse samples",
      provenance: "registered",
      param_schema: {
        type: "object",
        additionalProperties: false,
        properties: {
          grid: { ...INTEGER, default: 20, maximum: 80 },
          samples: { ...INTEGER, default: 40, maximum: 2000 },
          kernel_m: { type: "number", exclusiveMinimum: 0, default: 60.0 },
        },
      },
      metric_names: ["mae_db", "nmae", "rmse_db", "samples"],
    },
    {
      plugin_id: RA_CTC_ID,
      plugin_version: PLUGIN_VERSION,
      algorithm_id: RA_CTC_ID,
      name: "RA-CTC: the channel coupled with the traffic",
      provenance: "registered",
      param_schema: {
        type: "object",
        additionalProperties: false,
        properties: {
          windows: { ...INTEGER, default: 250, maximum: 2000 },
          arrivals_pps: { type: "number", exclusiveMinimum: 0, default: 5.0 },
          packet_bytes: { type: "integer", default: 1024 },
          prbs: { ...INTEGER, default: 50, maximum: 400 },
        },
      },
      metric_names: [
        "windows",
        "mean_queue_packets",
        "mean_throughput_mbps",
        "dropped_packets",
        "archive_queue_mae",
        "archive_queue_rmse",
        "archive_throughput_mae",
        "archive_throughput_rmse",
      ],
    },
  ]
}

/**
 * A fourth algorithm, registered while the platform runs. Its schema uses every kind of parameter
 * a control can be drawn from: a whole number within bounds, a decimal within bounds, a choice
 * among a few, and a yes-or-no.
 */
export function customAlgorithmFixture(overrides: Partial<AlgorithmSummaryJson> = {}): AlgorithmSummaryJson {
  return {
    plugin_id: CUSTOM_ID,
    plugin_version: "0.3.0",
    algorithm_id: CUSTOM_ID,
    name: "Flow-Matching: a field reconstructed by a learned sampler",
    provenance: "registered",
    param_schema: {
      type: "object",
      additionalProperties: false,
      properties: {
        steps: { type: "integer", minimum: 1, maximum: 200, default: 50, description: "How many sampler steps to take." },
        guidance: { type: "number", minimum: 0, maximum: 10, default: 3.5 },
        sampler: { type: "string", enum: ["euler", "dopri5"], default: "euler" },
        use_ema: { type: "boolean", default: false },
      },
    },
    metric_names: ["mae_db", "nmae", "rmse_db", "steps"],
    ...overrides,
  }
}

/** The manifest a research group registers the fourth algorithm under. */
export function customManifestFixture(): Record<string, unknown> {
  return {
    plugin_id: CUSTOM_ID,
    version: "0.3.0",
    kind: "algorithm_benchmark",
    entrypoint: "research.flow_matching_benchmark:FlowMatchingBenchmark",
    config_schema: {
      type: "object",
      additionalProperties: false,
      properties: { steps: { type: "integer", minimum: 1, maximum: 200, default: 50 } },
    },
    dependencies_lock_hash: "d".repeat(64),
  }
}

/** One step of a benchmark's pipeline, as the plugin reported it. */
function stepFixture(index: number, stepId: string, label: string, elapsedMs: number): AlgorithmPipelineStepJson {
  return {
    step_id: stepId,
    index,
    label,
    status: "succeeded",
    input_sha256: String(index + 1).repeat(64),
    output_sha256: String(index + 5).repeat(64),
    elapsed_ms: elapsedMs,
  }
}

/** What VI-RT made of one input: the reference implementation of its demonstration script. */
export function virtRtResultFixture(overrides: Partial<AlgorithmBenchmarkResultJson> = {}): AlgorithmBenchmarkResultJson {
  return {
    algorithm_id: VI_RT_ID,
    algorithm_version: PLUGIN_VERSION,
    provenance: "demo_script_reference",
    metrics: {
      incremental_ms: { value: 18.4, origin: "measured", unit: "ms" },
      full_ms: { value: 142.7, origin: "measured", unit: "ms" },
      speedup: { value: 7.755434782608695, origin: "measured", unit: "" },
      rays_reused: { value: 660, origin: "measured", unit: "rays" },
      rays_traced: { value: 780, origin: "measured", unit: "rays" },
      frames: { value: 12, origin: "modelled", unit: "frames" },
    },
    curves: {
      incremental_ms: { values: [1.9, 1.6, 1.4, 1.5, 1.3, 1.6, 1.4, 1.5, 1.4, 1.6, 1.4, 1.8], origin: "measured", unit: "ms", label: "VI-RT per frame" },
      full_ms: { values: [11.2, 11.9, 12.1, 11.8, 12.4, 12.0, 11.7, 12.2, 11.9, 12.3, 11.8, 12.4], origin: "measured", unit: "ms", label: "full trace per frame" },
    },
    pipeline: [
      stepFixture(0, "load_scene", "Load the venue and lay out the rays", 1.5),
      stepFixture(1, "detect_changes", "Find the paths that change as the scene moves", 0.25),
      stepFixture(2, "trace_paths", "Trace every frame, in full and incrementally", 161.1),
      stepFixture(3, "assemble_field", "Assemble the field of every frame and compare the two", 3.1),
    ],
    params: { frames: 12, rays: 120, move_m: 1, reuse_tolerance_m: 0.5 },
    input: benchmarkInputFixture(),
    elapsed_ms: 166.2,
    confidence_level: "model_assumption",
    ...overrides,
  }
}

/** What MC-FM made of one input: four ways of reconstructing a field, each scored against the field. */
export function mcFmResultFixture(overrides: Partial<AlgorithmBenchmarkResultJson> = {}): AlgorithmBenchmarkResultJson {
  return {
    algorithm_id: MC_FM_ID,
    algorithm_version: PLUGIN_VERSION,
    provenance: "demo_script_reference",
    metrics: {
      mae_db: { value: 2.35, origin: "modelled", unit: "dB" },
      nmae: { value: 0.047, origin: "modelled", unit: "" },
      rmse_db: { value: 3.12, origin: "modelled", unit: "dB" },
      samples: { value: 40, origin: "modelled", unit: "points" },
      mc_fm_mae: { value: 2.35, origin: "modelled", unit: "dB" },
      idw_mae: { value: 3.41, origin: "modelled", unit: "dB" },
    },
    curves: {
      mc_fm_error_db: { values: [2.1, 1.8, 2.6, 2.4, 1.9, 2.2], origin: "modelled", unit: "dB", label: "mc_fm error" },
      idw_error_db: { values: [3.2, 3.6, 3.1, 3.9, 3.3, 3.5], origin: "modelled", unit: "dB", label: "idw error" },
    },
    pipeline: [
      stepFixture(0, "make_field", "Make the field that is to be reconstructed", 0.9),
      stepFixture(1, "sample_field", "Sample the field where it was measured", 0.2),
      stepFixture(2, "reconstruct", "Reconstruct the field four ways", 28.4),
      stepFixture(3, "score", "Score each reconstruction against the field", 0.7),
    ],
    params: { grid: 20, samples: 40, kernel_m: 60 },
    input: benchmarkInputFixture(),
    elapsed_ms: 30.4,
    confidence_level: "model_assumption",
    ...overrides,
  }
}

/** What RA-CTC made of one input, on the channel of an archived curve or of a run. */
export function raCtcResultFixture(
  provenance: "demo_script_reference" | "archive_curve" | "ns3_5g_lena",
  overrides: Partial<AlgorithmBenchmarkResultJson> = {},
): AlgorithmBenchmarkResultJson {
  const queue = [12, 14, 15, 13, 16, 18, 17, 15, 14, 16]
  const compared = provenance !== "demo_script_reference"
  return {
    algorithm_id: RA_CTC_ID,
    algorithm_version: PLUGIN_VERSION,
    provenance,
    metrics: {
      windows: { value: 250, origin: "modelled", unit: "windows" },
      mean_queue_packets: { value: 15, origin: "modelled", unit: "packets" },
      mean_throughput_mbps: { value: 4.096, origin: "modelled", unit: "Mbit/s" },
      dropped_packets: { value: 0, origin: "modelled", unit: "packets" },
      ...(compared ? { archive_queue_mae: { value: 1.2, origin: "archived", unit: "packets" } } : {}),
    },
    curves: {
      queue_depth_packets: { values: queue, origin: "modelled", unit: "packets", label: "RA-CTC queue" },
      throughput_mbps: { values: queue.map(() => 4.096), origin: "modelled", unit: "Mbit/s", label: "RA-CTC throughput" },
      ...(compared ? { archive_queue_depth: { values: queue.map((value) => value + 1), origin: "archived", unit: "packets", label: "archived queue_depth" } } : {}),
    },
    pipeline: [
      stepFixture(0, "load_channel", "Load the channel of every window", 0.8),
      stepFixture(1, "couple", "Carry the offered traffic over the channel", 3.4),
      compared ? stepFixture(2, "compare_archive", "Set the model beside an archived curve", 0.6) : { ...stepFixture(2, "compare_archive", "Set the model beside an archived curve", 0), status: "skipped", output_sha256: null },
      stepFixture(3, "report", "Report the queue and the throughput of every window", 0.3),
    ],
    params: { windows: 250, arrivals_pps: 5, packet_bytes: 1024, prbs: 50 },
    input: benchmarkInputFixture(),
    elapsed_ms: 5.1,
    confidence_level: compared ? "hybrid_calibrated" : "model_assumption",
    ...overrides,
  }
}

/** Both engine backends as a host that can run the containerized engine answers. */
export function engineBackendsWithLenaFixture(): EngineBackendListResponseJson {
  return {
    backends: [
      { backend: "python_ref", available: true, reason: null, image_digest: null, engine_capability_api: "1.1.0" },
      { backend: "ns3_5g_lena", available: true, reason: null, image_digest: `sha256:${"e".repeat(64)}`, engine_capability_api: "1.1.0" },
    ],
  }
}

/** The manifest of a run the containerized engine made, with the digest fields the twin adds. */
export function lenaRunManifestFixture() {
  return twinRunManifestFixture({
    run_id: "run-lena",
    scenario_id: "high-speed-hetero",
    engine_backend: "ns3_5g_lena",
    engine_image_digest: `sha256:${DIGESTS.image.replace("sha256:", "")}`,
  })
}

/** One archived curve asset as `GET /api/v1/assets` lists it. */
export function archiveAssetFixture(assetId: string, version = "1.0.0") {
  return {
    asset_id: assetId,
    version,
    kind: "archive_curve",
    sha256: assetId === "arch-ns3" ? "a".repeat(64) : "b".repeat(64),
    owner_user_id: null,
    created_at: "2026-12-20T08:00:00Z",
    has_reference_signal_power_s: false,
    has_noise_plus_interference: false,
    has_full_psd: false,
    usable_as_measured_sinr_trace: false,
  }
}
