/**
 * What an algorithm of the comparison page is run on (`AlgorithmBenchmarkInput`): the seed, and
 * whichever of two things a person names — an archived curve asset, and a run made by the
 * containerized engine whose channel the model is set beside.
 */

import type { AlgorithmBenchmarkInputJson } from "../api/types"
import { assetDatasetName } from "../datacenter/datacenterApi"
import type { AssetSummaryJson } from "../datacenter/datacenterApi"

export interface BenchmarkSource {
  /** An archived curve asset, named as the platform names it; null for none. */
  readonly dataset: AssetSummaryJson | null
  /** A run the containerized engine made, whose channel is compared with the model's; null for none. */
  readonly runId: string | null
}

/** The seed every benchmark of the page runs from: the same input gives the same result on every host. */
export const BENCHMARK_SEED = 42

/** The input a run of an algorithm is sent with. */
export function benchmarkInputOf(source: BenchmarkSource): AlgorithmBenchmarkInputJson {
  return {
    run_id: source.runId,
    venue_id: null,
    dataset_uri: source.dataset === null ? null : assetDatasetName(source.dataset),
    dataset_sha256: source.dataset === null ? null : source.dataset.sha256,
    seed: BENCHMARK_SEED,
  }
}
