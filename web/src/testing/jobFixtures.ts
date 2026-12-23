/**
 * Fixtures for the gateway's answer shapes the job and run pages read, in the
 * exact JSON the gateway documents (`.scratch/web-ui/step1a-interfaces.md`,
 * `step1b-interfaces.md`, and the models in `wsim/contracts`). Tests build one
 * fixture and override the fields the scenario cares about, so a shape change
 * on the gateway side shows up here first.
 */

import type {
  JobResource,
} from "../pages/jobs/jobsApi"
import type {
  ControlDecisionsPageJson,
  FailureReasonCountJson,
  RunChartsJson,
  RunManifestJson,
  RunMetricsJson,
  SimulationMetricsSummaryJson,
} from "../results/runData"

export function jobFixture(overrides: Partial<JobResource> = {}): JobResource {
  return {
    job_id: "job-1",
    idempotency_key: "auto-1",
    job_kind: "single_run",
    status: "succeeded",
    target_ref_id: "",
    submitted_host: "dgx-spark",
    error_code: null,
    result: {},
    submitted_by_user_id: "usr-researcher",
    ...overrides,
  }
}

/** The result a finished single-run or reproduction job carries. */
export function runResultFixture(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    run_id: "run-1",
    scenario_id: "scenario-p2p",
    build_plan_digest: "b".repeat(64),
    replay_mode: "live_reexec",
    parent_run_id: null,
    runner_state: "succeeded",
    metrics: metricsSummaryFixture(),
    artifact_checksums: {},
    ...overrides,
  }
}

/** The result an experiment job carries: the experiment report without its bulk. */
export function experimentResultFixture(
  overrides: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    experiment_id: "exp-1",
    status: "succeeded",
    scenario_id: "scenario-p2p",
    baseline_run_id: null,
    spec_sha256: "a".repeat(64),
    run_count: 4,
    succeeded: 3,
    failed: 1,
    gpu_pool_stats: null,
    materialization_cache_hits: 0,
    materialization_cache_misses: 0,
    variants: [],
    ...overrides,
  }
}

export function metricsSummaryFixture(
  overrides: Partial<SimulationMetricsSummaryJson> = {},
): SimulationMetricsSummaryJson {
  return {
    total_e2e_packets_sent: 1000,
    total_e2e_packets_delivered: 973,
    e2e_delivery_ratio: 0.973,
    total_hop_transmissions: 1100,
    total_hop_successes: 1050,
    mean_e2e_delay_ms: 4.2,
    mean_sinr_db: 12.3456,
    failure_reason_counts: { LOW_SINR: 12, NO_ROUTE: 5 },
    interference_edges_evaluated: 300,
    control_decisions_count: 2,
    control_fallback_count: 1,
    ...overrides,
  }
}

export function runManifestFixture(overrides: Partial<RunManifestJson> = {}): RunManifestJson {
  return {
    run_id: "run-1",
    scenario_id: "scenario-p2p",
    experiment_id: null,
    parent_run_id: null,
    replay_mode: "live_reexec",
    runner_state: "succeeded",
    termination_reason: "completed",
    confidence_level: "measured_replay",
    metrics_summary: metricsSummaryFixture(),
    artifact_checksums: {},
    base_seed: 42,
    ...overrides,
  }
}

export function runMetricsFixture(overrides: Partial<RunMetricsJson> = {}): RunMetricsJson {
  return {
    run_id: "run-1",
    confidence_level: "measured_replay",
    metrics: metricsSummaryFixture(),
    analysis_reports: {},
    ...overrides,
  }
}

export function failureReasonsFixture(
  overrides: FailureReasonCountJson[] = [],
): FailureReasonCountJson[] {
  return overrides.length > 0
    ? overrides
    : [
        { reason: "LOW_SINR", count: 12 },
        { reason: "NO_ROUTE", count: 5 },
      ]
}

export function runChartsFixture(overrides: Partial<RunChartsJson> = {}): RunChartsJson {
  return {
    run_id: "run-1",
    failure_reasons: failureReasonsFixture(),
    sinr_over_time: {
      delivered: [
        [0, 10],
        [1, 12],
        [2, 8],
      ],
      lost: [[0.5, 2]],
    },
    ...overrides,
  }
}

export function controlDecisionsFixture(
  overrides: Partial<ControlDecisionsPageJson> = {},
): ControlDecisionsPageJson {
  return {
    run_id: "run-1",
    total: 2,
    offset: 0,
    entries: [
      {
        sim_time_s: 0.5,
        stage_name: "tx_power_control",
        instance_id: "policy-1",
        target_ids: ["node-1"],
        actions: [
          {
            target_id: "node-1",
            knob_writes: { tx_power_dbm: 23, fixed_channel: 3 },
            reason: "raise SINR",
          },
        ],
        fallback_triggered: false,
        fallback_reason: "",
      },
      {
        sim_time_s: 12.5,
        stage_name: "channel_selection",
        instance_id: "policy-2",
        target_ids: ["node-2", "node-3"],
        actions: [
          { target_id: "node-2", knob_writes: { fixed_channel: 7 }, reason: "avoid jammer" },
        ],
        fallback_triggered: true,
        fallback_reason: "apply window missed",
      },
    ],
    ...overrides,
  }
}
