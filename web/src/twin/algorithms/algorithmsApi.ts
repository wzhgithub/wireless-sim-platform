/**
 * The algorithm engines' door to the gateway (feature 53): every algorithm the platform has
 * registered, a run of one of them, several on one input, and the way an Administrator registers
 * another while the platform runs.
 *
 * Each request goes through the console's own {@link GatewayClient.request}, so it carries the
 * session's credentials and the CSRF header, and every refusal comes back as one typed error.
 * Nothing here names an algorithm: the page asks the registry, and offers what it answers.
 */

import type { GatewayClient } from "../../api/gatewayClient"
import type {
  AlgorithmBenchmarkInputJson,
  AlgorithmBenchmarkResultJson,
  AlgorithmCompareResponseJson,
  AlgorithmListResponseJson,
  AlgorithmSummaryJson,
} from "../api/types"

export const ALGORITHMS_PATH = "/api/v1/twin/algorithms"

/** Every algorithm registered with the platform, built-in or registered while it runs. */
export function fetchAlgorithms(client: GatewayClient): Promise<AlgorithmListResponseJson> {
  return client.request<AlgorithmListResponseJson>("GET", ALGORITHMS_PATH)
}

export interface RunAlgorithmRequest {
  readonly algorithm_id: string
  readonly input: AlgorithmBenchmarkInputJson
  readonly params: Readonly<Record<string, unknown>>
}

/** Runs one algorithm on one input with values for its parameters; answers what it made. */
export async function runAlgorithm(client: GatewayClient, request: RunAlgorithmRequest): Promise<AlgorithmBenchmarkResultJson> {
  const answer = await client.request<{ readonly result: AlgorithmBenchmarkResultJson }>("POST", `${ALGORITHMS_PATH}/run`, request)
  return answer.result
}

export interface CompareAlgorithmsRequest {
  readonly algorithm_ids: readonly string[]
  readonly input: AlgorithmBenchmarkInputJson
  /** One set of parameters, given to every algorithm named. */
  readonly params: Readonly<Record<string, unknown>>
}

/** Several algorithms on one input, in the order they were named. */
export function compareAlgorithms(client: GatewayClient, request: CompareAlgorithmsRequest): Promise<AlgorithmCompareResponseJson> {
  return client.request<AlgorithmCompareResponseJson>("POST", `${ALGORITHMS_PATH}/compare`, request)
}

/** The manifest an algorithm is registered under: of the kind the registry reads, with the schema of its parameters. */
export interface AlgorithmManifestJson {
  readonly plugin_id: string
  readonly version: string
  readonly kind: "algorithm_benchmark"
  readonly entrypoint: string
  readonly config_schema: Readonly<Record<string, unknown>>
  readonly dependencies_lock_hash: string
}

export interface RegisterAlgorithmRequest {
  readonly manifest: AlgorithmManifestJson
  /** Where the plugin class is found as `module:Class`, when the manifest's entrypoint does not say. */
  readonly entrypoint: string
}

/**
 * Registers an algorithm from now on. An Administrator's alone, since it puts code into the
 * gateway's process: for anyone else the gateway answers 403.
 */
export function registerAlgorithm(client: GatewayClient, request: RegisterAlgorithmRequest): Promise<AlgorithmSummaryJson> {
  return client.request<AlgorithmSummaryJson>("POST", `${ALGORITHMS_PATH}/register`, request)
}
