/**
 * Fixtures for the gateway's answer shapes the 试验 and 实测数据 pages read, in
 * the exact JSON the gateway documents (`.scratch/web-ui/step1b-interfaces.md`
 * and the models in `wsim/contracts`: `ExperimentSummary`, `ExperimentDetail`,
 * `ExperimentVariant`, `AssetSummary`). Tests build one fixture and override
 * the fields the scenario cares about, so a shape change on the gateway side
 * shows up here first.
 */

import type { SimulationMetricsSummaryJson } from "../results/runData"
import { metricsSummaryFixture } from "./jobFixtures"
import type { ExperimentDetailJson, ExperimentSummaryJson, ExperimentVariantJson } from "../pages/experiments/experimentsApi"
import type { AssetSummaryJson } from "../pages/measured-data/measuredDataApi"

/** One experiment of the listing, as GET /api/v1/experiments answers it. */
export function experimentSummaryFixture(
  overrides: Partial<ExperimentSummaryJson> = {},
): ExperimentSummaryJson {
  return {
    experiment_id: "exp-1",
    status: "succeeded",
    run_count: 4,
    succeeded_run_count: 3,
    submitted_by_user_id: "usr-researcher",
    created_at: "2026-12-20T08:00:00Z",
    finished_at: "2026-12-20T08:05:00Z",
    ...overrides,
  }
}

/** One variant (one run of the sweep), as the experiment detail carries it. */
export function experimentVariantFixture(
  overrides: Partial<ExperimentVariantJson> = {},
): ExperimentVariantJson {
  return {
    variant_id: "exp-1#v0001",
    index: 0,
    sweep_values: { "environment.propagation.params.exponent": 2.5 },
    seed: 42,
    status: "succeeded",
    run_id: "run-1",
    metrics: metricsSummaryFixture(),
    error: null,
    ...overrides,
  }
}

/** One experiment with its variants, as GET /api/v1/experiments/{id} answers. */
export function experimentDetailFixture(
  overrides: Partial<Omit<ExperimentDetailJson, "variants"> & { variants?: ExperimentVariantJson[] }> = {},
): ExperimentDetailJson {
  const { variants, ...rest } = overrides
  return {
    ...experimentSummaryFixture(),
    scenario_id: "scenario-p2p",
    variants: variants ?? [
      experimentVariantFixture(),
      experimentVariantFixture({
        variant_id: "exp-1#v0002",
        index: 1,
        sweep_values: { "environment.propagation.params.exponent": 3.5 },
        seed: 42,
        run_id: "run-2",
        metrics: metricsSummaryFixture({
          total_e2e_packets_delivered: 910,
          e2e_delivery_ratio: 0.91,
          mean_sinr_db: 8.25,
          mean_e2e_delay_ms: 5.75,
        }),
      }),
    ],
    ...rest,
  }
}

/** One ingested data asset, as GET /api/v1/assets answers it. */
export function assetSummaryFixture(overrides: Partial<AssetSummaryJson> = {}): AssetSummaryJson {
  return {
    asset_id: "asset-trajectory-1",
    version: "1.0.0",
    kind: "trajectory_attitude",
    sha256: "ab".repeat(32),
    owner_user_id: "usr-researcher",
    created_at: "2026-12-20T09:00:00Z",
    has_reference_signal_power_s: true,
    has_noise_plus_interference: true,
    has_full_psd: false,
    usable_as_measured_sinr_trace: true,
    ...overrides,
  }
}

/** A metrics summary with distinct values per variant, for the comparison tests. */
export function variantMetricsFixture(
  overrides: Partial<SimulationMetricsSummaryJson> = {},
): SimulationMetricsSummaryJson {
  return metricsSummaryFixture(overrides)
}
