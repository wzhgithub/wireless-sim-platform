/**
 * The Run Data Center's door to the gateway (feature 55), and the readers of what every later
 * page of the twin lists: the assets a user may see, the runs a user's jobs produced, and the
 * dictionary, snapshots, correlation and playback of the data center itself.
 *
 * Every request goes through the console's own {@link GatewayClient.request}, so it carries the
 * session's credentials and the CSRF header, and every refusal comes back as one typed error
 * (`GatewayError`, `NotSignedInError` for a 401, `GatewayUnreachableError` when no answer
 * arrived). Nothing here reads a field of an answer beyond what a route wraps: the types in
 * `../api/types.ts` say what the gateway answers.
 */

import { GatewayError } from "../../api/gatewayClient"
import type { GatewayClient } from "../../api/gatewayClient"
import type { SimulationMetricsSummaryJson } from "../../results/runData"
import { fetchPlaybackDetail, fetchPlaybackFrames, fetchPlaybackMeta, fetchTwinRunManifest } from "../api/twinClient"
import type {
  CorrelationAnalysisResponseJson,
  DataOriginJson,
  PlaybackDetailResponseJson,
  PlaybackFramesPageJson,
  PlaybackMetaJson,
  TwinRunManifestJson,
  TwinSnapshotCreateRequestJson,
  TwinSnapshotListResponseJson,
  TwinSnapshotResponseJson,
} from "../api/types"

// -- shapes the console's own pages had not needed until now -------------------------

/** One Collected Data Asset as `GET /api/v1/assets` lists it (`AssetSummary`). */
export interface AssetSummaryJson {
  readonly asset_id: string
  readonly version: string
  readonly kind: string
  readonly sha256: string
  /** The user the asset belongs to; null for one ingested from the command line. */
  readonly owner_user_id: string | null
  readonly created_at: string
  readonly has_reference_signal_power_s: boolean
  readonly has_noise_plus_interference: boolean
  readonly has_full_psd: boolean
  readonly usable_as_measured_sinr_trace: boolean
}

/** One run as `GET /api/v1/runs` lists it (`RunSummary`): what it was and how it ended. */
export interface RunSummaryJson {
  readonly run_id: string
  readonly scenario_id: string
  readonly experiment_id: string | null
  readonly runner_state: string
  readonly termination_reason: string
  readonly confidence_level: string
  readonly metrics: SimulationMetricsSummaryJson
}

/** One kind of data the field dictionary explains (`DataDictionarySource`). */
export interface DataDictionarySourceJson {
  readonly source_id: string
  readonly title: string
  readonly model: string
  readonly schema_sha256: string
  readonly field_count: number
}

/** One field of one kind of data (`DataDictionaryField`). */
export interface DataDictionaryFieldJson {
  readonly source_id: string
  /** Where the field lies in the data, as `lineage.flow_id` or `payload.position_m`. */
  readonly path: string
  readonly type: string
  readonly unit: string | null
  readonly description: string
  readonly sample: unknown
  /** What stands behind the field, as the gateway answers it; null for a field that is not a quantity — an identifier, a digest, a unit or a statement of confidence. */
  readonly origin: DataOriginJson | null
}

/** Every kind of data a run leaves, field by field (`DataDictionary`). */
export interface DataDictionaryJson {
  readonly sources: readonly DataDictionarySourceJson[]
  readonly fields: readonly DataDictionaryFieldJson[]
  readonly engine_capability_api: string | null
}

/** A plugin a run locked, as its manifest lists it (`LockedPlugin`). */
export interface LockedPluginJson {
  readonly plugin_id: string
  readonly version: string
  readonly kind: string
  readonly manifest_sha256: string
  readonly dependencies_lock_hash: string
}

/** A run's manifest with what says where its data comes from: the digests of the assets it bound and of the tables computed for it, and the plugins it locked. */
export interface DataRunManifestJson extends TwinRunManifestJson {
  readonly asset_digests?: Readonly<Record<string, string>>
  readonly materialized_ir_digests?: Readonly<Record<string, string>>
  readonly locked_plugins?: readonly LockedPluginJson[]
}

// -- paths ---------------------------------------------------------------------------

export const DICTIONARY_PATH = "/api/v1/twin/data-dictionary"
export const ASSETS_PATH = "/api/v1/assets"
export const SNAPSHOTS_PATH = "/api/v1/twin/snapshots"
/** The correlation report of one metric of one run, with the query its route reads. */
export const correlationPath = (runId: string): string => `/api/v1/twin/runs/${encodeURIComponent(runId)}/correlation`
const snapshotPath = (snapshotId: string): string => `${SNAPSHOTS_PATH}/${encodeURIComponent(snapshotId)}`

/** The runs listing path, with how many of the newest runs are asked for. */
export function runsPath(limit: number): string {
  return `/api/v1/runs?limit=${limit}`
}

/** How the platform names an archived curve asset to a benchmark: `<asset_id>@<version>`. */
export function assetDatasetName(asset: Pick<AssetSummaryJson, "asset_id" | "version">): string {
  return `${asset.asset_id}@${asset.version}`
}

// -- readers -------------------------------------------------------------------------

/** Every algorithm-independent asset the signed-in user may see; an administrator's is every asset. */
export function fetchAssets(client: GatewayClient): Promise<AssetSummaryJson[]> {
  return client.request<AssetSummaryJson[]>("GET", ASSETS_PATH)
}

/** The newest `limit` runs the signed-in user's jobs produced; an administrator's is every run. */
export function fetchRuns(client: GatewayClient, limit: number): Promise<RunSummaryJson[]> {
  return client.request<RunSummaryJson[]>("GET", runsPath(limit))
}

/** The engine backend that made one run, read from its manifest; null when the run cannot be read. */
export async function fetchRunBackend(client: GatewayClient, runId: string): Promise<TwinRunManifestJson["engine_backend"] | null> {
  try {
    return (await fetchTwinRunManifest(client, runId)).engine_backend
  } catch {
    // A run that cannot be read (another user's, or one that is gone) is one nothing is said of.
    return null
  }
}

/** The field dictionary: every field of every kind of data a run leaves. */
export function fetchDataDictionary(client: GatewayClient): Promise<DataDictionaryJson> {
  return client.request<DataDictionaryJson>("GET", DICTIONARY_PATH)
}

/** The snapshots of one session, oldest first. */
export function fetchSnapshots(client: GatewayClient, sessionId: string): Promise<TwinSnapshotListResponseJson> {
  const query = new URLSearchParams({ session_id: sessionId })
  return client.request<TwinSnapshotListResponseJson>("GET", `${SNAPSHOTS_PATH}?${query.toString()}`)
}

/** One snapshot, as the gateway keeps it. */
export function fetchSnapshot(client: GatewayClient, snapshotId: string): Promise<TwinSnapshotResponseJson> {
  return client.request<TwinSnapshotResponseJson>("GET", snapshotPath(snapshotId))
}

/** Saves the state of a session at one moment. */
export function saveSnapshot(client: GatewayClient, request: TwinSnapshotCreateRequestJson): Promise<TwinSnapshotResponseJson> {
  return client.request<TwinSnapshotResponseJson>("POST", SNAPSHOTS_PATH, request)
}

/**
 * Deletes a snapshot of a session one may change. The gateway answers 204 and no body, and the
 * console's client reads bodies as JSON, so its word for "a body that is not JSON" at that status
 * is the success it is.
 */
export async function deleteSnapshot(client: GatewayClient, snapshotId: string): Promise<void> {
  try {
    await client.request<null>("DELETE", snapshotPath(snapshotId))
  } catch (error) {
    if (error instanceof GatewayError && error.status === 204) {
      return
    }
    throw error
  }
}

/** Why a metric of one run moved: the factors considered, and the one that explains most of it. */
export function fetchCorrelation(
  client: GatewayClient,
  runId: string,
  query: Readonly<Record<string, string | number | undefined>>,
): Promise<CorrelationAnalysisResponseJson> {
  const search = new URLSearchParams()
  for (const [name, value] of Object.entries(query)) {
    if (value !== undefined) {
      search.set(name, String(value))
    }
  }
  const text = search.toString()
  return client.request<CorrelationAnalysisResponseJson>("GET", text === "" ? correlationPath(runId) : `${correlationPath(runId)}?${text}`)
}

export { fetchPlaybackDetail, fetchPlaybackFrames, fetchPlaybackMeta, fetchTwinRunManifest }
export type { CorrelationAnalysisResponseJson, PlaybackDetailResponseJson, PlaybackFramesPageJson, PlaybackMetaJson, TwinRunManifestJson }
