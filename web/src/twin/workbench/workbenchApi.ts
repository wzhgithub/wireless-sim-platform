/**
 * The twin workbench's own door to the gateway: the routes it sends to and the readers that
 * answer them as typed values. Every JSON request goes through the console's
 * {@link GatewayClient.request}, so it carries the session's credentials and the CSRF header and
 * every refusal comes back as one typed error. The routes are the gateway's own, as
 * `wsim/gateway/twin_routes.py` lists them; nothing here reads a field of an answer.
 *
 * One request is not JSON: the upload of a glTF or GLB appearance model, whose body is the model's
 * bytes. The JSON-only gateway client cannot send it, so {@link uploadVenueGltf} speaks it itself
 * with the same credentials, the same CSRF header and the same typed errors — as the measured-data
 * upload does.
 *
 * Beside the readers are the guards that stand before a request leaves the page and the words a
 * refusal is shown in: which files are appearance models at all, what a scene file brought in by a
 * person must look like before any of it is sent on, and how a table the workbench writes as CSV
 * keeps a spreadsheet from running what a cell says.
 */

import { GatewayError, GatewayUnreachableError, NotSignedInError } from "../../api/gatewayClient"
import type { GatewayClient } from "../../api/gatewayClient"
import { errorMessageOf } from "../../results/RequestStates"
import type { SimulationMetricsSummaryJson } from "../../results/runData"
import { twinVenuePath } from "../api/twinClient"
import type {
  BiasRegressionRequestJson,
  BiasRegressionResponseJson,
  CoverageDeltaResponseJson,
  CoverageFieldResponseJson,
  CoverageRecomputeRequestJson,
  EngineBackendKind,
  LiveEditPatchJson,
  StationRecommendationRequestJson,
  StationRecommendationResponseJson,
  TwinSceneBundleJson,
  TwinSceneBundleListResponseJson,
  TwinSceneBundleResponseJson,
  TwinSessionCreateRequestJson,
  TwinSessionResponseJson,
  TwinVenueJson,
  TwinVenueResponseJson,
} from "../api/types"

// -- shapes the gateway answers that the twin's shared types do not name ----------------

/** A job as the gateway answers it (`JobResponse` of the frozen gateway contract). */
export interface TwinJobJson {
  readonly job_id: string
  readonly status: "pending" | "running" | "succeeded" | "failed" | "cancelled"
  /** The scenario, run or experiment the job is about; a twin session's job names its run here. */
  readonly target_ref_id: string
  readonly error_code: string | null
  readonly result: Readonly<Record<string, unknown>>
}

/** One station of an instant estimate. */
export interface EstimateStationJson {
  readonly node_id: string
  readonly online: boolean
  readonly attached_terminals: number
  readonly prb_utilization: number
}

/** One terminal of an instant estimate. */
export interface EstimateTerminalJson {
  readonly node_id: string
  readonly serving_node_id: string | null
  readonly rsrp_dbm: number | null
  readonly sinr_db: number | null
  readonly effective_throughput_mbps: number
  readonly prb_used: number
  readonly covered: boolean
  readonly occluded: boolean
  readonly occluding_obstacle_ids: readonly string[]
}

/** What the estimator answers for a scene at one moment. Every number in it is an estimate. */
export interface EstimateJson {
  readonly coverage_ratio: number
  readonly mean_rsrp_dbm: number | null
  readonly mean_sinr_db: number | null
  readonly effective_throughput_mbps: number
  readonly stations: readonly EstimateStationJson[]
  readonly terminals: readonly EstimateTerminalJson[]
  readonly is_estimate: boolean
  readonly provenance: string
  readonly method: string
  readonly engine_backend: EngineBackendKind
  readonly edit_time_s: number
  readonly elapsed_ms: number
}

/** The instant estimate of an edit, before anything is recomputed (`TwinEstimateResponse`). */
export interface TwinEstimateResponseJson {
  readonly session_id: string
  readonly edit_seq: number
  readonly base_run_id: string
  readonly edit_time_s: number
  readonly engine_backend: EngineBackendKind
  readonly is_estimate: boolean
  readonly provenance: string
  readonly estimate: EstimateJson
}

/** What restoring the Live Site of a session's scene did (`TwinRestoreSiteResponse`). */
export interface TwinRestoreSiteResponseJson {
  readonly session_id: string
  readonly restored_node_ids: readonly string[]
  readonly factory_default_snapshot_sha256: string | null
  readonly live_site_snapshot_sha256: string
  readonly at_factory_default: boolean
  readonly changed: boolean
}

/** An appearance model as it is stored (`GltfUploadResponse`). */
export interface GltfUploadResponseJson {
  readonly uri: string
  readonly sha256: string
  readonly size_bytes: number
}

/** One quantity of one run against the baseline's (`MetricDelta`). */
export interface MetricDeltaJson {
  readonly metric: string
  readonly baseline: number | null
  readonly value: number | null
  readonly delta: number | null
  readonly unit: string
}

/** One run as a comparison table reads it (`RunComparison`). */
export interface RunComparisonJson {
  readonly run_id: string
  readonly scenario_id: string
  readonly engine_backend: string
  readonly confidence_level: string
  readonly metrics: Readonly<Record<string, number | null>>
  readonly unit: Readonly<Record<string, string>>
}

/** Several runs on one table, each with its distance from the baseline (`CompareRunsResponse`). */
export interface CompareRunsResponseJson {
  readonly baseline_run_id: string
  readonly runs: readonly RunComparisonJson[]
  readonly deltas: Readonly<Record<string, readonly MetricDeltaJson[]>>
  readonly comparable: boolean
}

/** One run of the console's listing (`RunSummary`). */
export interface RunSummaryJson {
  readonly run_id: string
  readonly scenario_id: string
  readonly experiment_id: string | null
  readonly runner_state: string
  readonly termination_reason: string
  readonly confidence_level: string
  readonly metrics: SimulationMetricsSummaryJson
}

// -- paths --------------------------------------------------------------------------

/** The scene library. */
export const SCENES_PATH = "/api/v1/twin/scenes"
/** The twin sessions. */
export const SESSIONS_PATH = "/api/v1/twin/sessions"
/** A coverage field over a grid; `?session_id=` or `?bundle_id=` names the scene. */
export const COVERAGE_PATH = "/api/v1/twin/coverage"
/** A coverage field against the field it was set from. */
export const COVERAGE_DELTA_PATH = "/api/v1/twin/coverage/delta"
/** A coverage field fitted to a measured walk. */
export const BIAS_REGRESSION_PATH = "/api/v1/twin/coverage/bias-regression"
/** Runs side by side. */
export const COMPARE_PATH = "/api/v1/twin/compare"
/** Which base stations to leave on. */
export const RECOMMEND_STATIONS_PATH = "/api/v1/twin/recommend-stations"
/** The runs of the signed-in user, newest first. */
export const RUNS_PATH = "/api/v1/runs"

/** Where a venue version is stored, and the venue versions listed. */
export function venueSavePath(): string {
  return "/api/v1/twin/venues"
}

/** Where a venue's appearance model is stored; `filename` tells a `.glb` from a `.gltf`. */
export function twinVenueGltfPath(venueId: string, filename?: string): string {
  const base = `/api/v1/twin/venues/${encodeURIComponent(venueId)}/gltf`
  return filename === undefined ? base : `${base}?filename=${encodeURIComponent(filename)}`
}

/** Where the bytes of a stored appearance model are read. */
export function gltfDownloadPath(sha256: string): string {
  return `/api/v1/twin/gltf/${encodeURIComponent(sha256)}`
}

/** One scene of the library. */
export function scenePath(bundleId: string): string {
  return `${SCENES_PATH}/${encodeURIComponent(bundleId)}`
}

/** One session's own routes: the session itself, its run, an edit, or its Live Site. */
export function sessionPath(
  sessionId: string,
  part?: "run" | "estimate" | "recompute" | "restore-site",
  editSeq?: number,
): string {
  const base = `${SESSIONS_PATH}/${encodeURIComponent(sessionId)}`
  if (part === undefined) {
    return base
  }
  if (editSeq === undefined) {
    return `${base}/${part}`
  }
  return `${base}/${part}/${editSeq}`
}

/** One job, as the gateway's own jobs route answers it. */
export function jobPath(jobId: string): string {
  return `/api/v1/jobs/${encodeURIComponent(jobId)}`
}

export { twinVenuePath }

// -- readers ------------------------------------------------------------------------

/** One saved scene of the library's listing (`TwinSceneBundleSummary`). */
export type TwinSceneBundleSummaryJson = TwinSceneBundleListResponseJson["bundles"][number]

/** The scene library: one line for each saved scene the signed-in user may see. */
export function fetchScenes(client: GatewayClient, venueId?: string): Promise<readonly TwinSceneBundleSummaryJson[]> {
  const query = venueId === undefined ? "" : `?venue_id=${encodeURIComponent(venueId)}`
  return client.request<TwinSceneBundleListResponseJson>("GET", `${SCENES_PATH}${query}`).then((answer) => answer.bundles)
}


/** One saved scene, whole, with the digest it is stored under. */
export function fetchScene(client: GatewayClient, bundleId: string): Promise<TwinSceneBundleResponseJson> {
  return client.request<TwinSceneBundleResponseJson>("GET", scenePath(bundleId))
}

/** One version of a venue, with everything the plan draws of it. */
export function fetchVenueDocument(client: GatewayClient, venueId: string, version: string): Promise<TwinVenueResponseJson> {
  return client.request<TwinVenueResponseJson>("GET", twinVenuePath(venueId, version))
}

/** Store one version of a venue. */
export function saveVenue(client: GatewayClient, venue: TwinVenueJson): Promise<TwinVenueResponseJson> {
  return client.request<TwinVenueResponseJson>("POST", venueSavePath(), { venue })
}

/** Save a scene to the library. A scene that differs from one stored under its id is given an id of its own. */
export function saveScene(client: GatewayClient, bundle: TwinSceneBundleJson): Promise<TwinSceneBundleResponseJson> {
  return client.request<TwinSceneBundleResponseJson>("POST", SCENES_PATH, { bundle })
}

/** Open a session on a scene. */
export function openSession(client: GatewayClient, body: TwinSessionCreateRequestJson): Promise<TwinSessionResponseJson> {
  return client.request<TwinSessionResponseJson>("POST", SESSIONS_PATH, body)
}

/** A session as it stands: which venue version its scene names, and the run it shows. */
export function fetchSession(client: GatewayClient, sessionId: string): Promise<TwinSessionResponseJson> {
  return client.request<TwinSessionResponseJson>("GET", sessionPath(sessionId))
}

/** Queue the run that computes the session's scene exactly, from the beginning. */
export function runSession(client: GatewayClient, sessionId: string): Promise<TwinJobJson> {
  return client.request<TwinJobJson>("POST", sessionPath(sessionId, "run"))
}

/** One job's state. */
export function fetchJob(client: GatewayClient, jobId: string): Promise<TwinJobJson> {
  return client.request<TwinJobJson>("GET", jobPath(jobId))
}

/** A live edit as the gateway takes it (`TwinLiveEditRequest`). */
export interface LiveEditRequestJson {
  readonly session_id: string
  readonly edit_seq: number
  readonly base_run_id: string
  readonly edit_time_s: number
  readonly delta_patch: readonly LiveEditPatchJson[]
  readonly engine_backend: EngineBackendKind
}

/** The instant estimate of an edit. Nothing is stored and no job is made. */
export function estimateEdit(client: GatewayClient, sessionId: string, edit: LiveEditRequestJson): Promise<TwinEstimateResponseJson> {
  return client.request<TwinEstimateResponseJson>("POST", sessionPath(sessionId, "estimate"), edit)
}

/** Take an edit: it is estimated at once and its exact recomputation is queued. */
export async function recomputeEdit(
  client: GatewayClient,
  sessionId: string,
  edit: LiveEditRequestJson,
): Promise<TwinLiveEditEstimateJson> {
  return client.request<TwinLiveEditEstimateJson>("POST", sessionPath(sessionId, "recompute"), edit)
}

/** What the gateway answers when it takes an edit (`TwinLiveEditEstimateResponse`). */
export interface TwinLiveEditEstimateJson {
  readonly session_id: string
  readonly edit_seq: number
  readonly job_id: string
  readonly superseded_job_ids: readonly string[]
  readonly resumed_from_s: number | null
  readonly estimate: EstimateJson
}

/** How the exact recomputation of one edit stands, or stood (`TwinRecomputeResponse`). */
export interface TwinRecomputeJson {
  readonly session_id: string
  readonly edit_seq: number
  readonly job_id: string
  readonly status: TwinJobJson["status"]
  readonly run_id: string | null
  readonly base_run_id: string | null
  readonly resumed_from_s: number | null
  readonly error_code: string | null
  readonly error_message: string
}

/** How one edit's exact recomputation stands. */
export function recomputeStatus(client: GatewayClient, sessionId: string, editSeq: number): Promise<TwinRecomputeJson> {
  return client.request<TwinRecomputeJson>("GET", sessionPath(sessionId, "recompute", editSeq))
}

/** Put the Live Site of a session's scene back as its factory default has it. */
export function restoreSite(client: GatewayClient, sessionId: string): Promise<TwinRestoreSiteResponseJson> {
  return client.request<TwinRestoreSiteResponseJson>("POST", sessionPath(sessionId, "restore-site"))
}

/** Which scene a coverage field is computed for. */
export interface CoverageSceneQuery {
  readonly sessionId?: string
  readonly bundleId?: string
}

/** The reference-signal power over a grid, from the stations of one of a venue's scenes. */
export function computeCoverage(
  client: GatewayClient,
  body: CoverageRecomputeRequestJson,
  query: CoverageSceneQuery = {},
): Promise<CoverageFieldResponseJson> {
  const parameters = new URLSearchParams()
  if (query.sessionId !== undefined) {
    parameters.set("session_id", query.sessionId)
  }
  if (query.bundleId !== undefined) {
    parameters.set("bundle_id", query.bundleId)
  }
  const text = parameters.toString()
  return client.request<CoverageFieldResponseJson>("POST", `${COVERAGE_PATH}${text === "" ? "" : `?${text}`}`, body)
}

/** A coverage field against the field it was set from. */
export function coverageDelta(
  client: GatewayClient,
  body: { readonly current_field_id: string; readonly baseline_field_id: string },
): Promise<CoverageDeltaResponseJson> {
  return client.request<CoverageDeltaResponseJson>("POST", COVERAGE_DELTA_PATH, body)
}

/** Fit a coverage field to a measured walk, and correct the field by the fit. */
export function fitMeasuredBias(client: GatewayClient, body: BiasRegressionRequestJson): Promise<BiasRegressionResponseJson> {
  return client.request<BiasRegressionResponseJson>("POST", BIAS_REGRESSION_PATH, body)
}

/** Runs side by side, each against a baseline. */
export function compareRuns(
  client: GatewayClient,
  body: { readonly run_ids: readonly string[]; readonly baseline_run_id?: string },
): Promise<CompareRunsResponseJson> {
  const request = body.baseline_run_id === undefined ? { run_ids: body.run_ids } : body
  return client.request<CompareRunsResponseJson>("POST", COMPARE_PATH, request)
}

/** What is asked of the recommender; what is left out takes the contract's own default. */
export type StationRecommendationAskJson = Partial<StationRecommendationRequestJson> &
  Pick<StationRecommendationRequestJson, "session_id">

/** Which sets of base stations to leave on, best first. */
export function recommendStations(client: GatewayClient, ask: StationRecommendationAskJson): Promise<StationRecommendationResponseJson> {
  return client.request<StationRecommendationResponseJson>("POST", RECOMMEND_STATIONS_PATH, {
    candidate_station_ids: [],
    min_rsrp_dbm: -100,
    target_coverage_ratio: 0.95,
    min_effective_throughput_mbps: 0,
    max_combinations: 1024,
    ...ask,
  })
}

/** The newest runs of the signed-in user. */
export function fetchRunHistory(client: GatewayClient, limit = 50): Promise<RunSummaryJson[]> {
  return client.request<RunSummaryJson[]>("GET", `${RUNS_PATH}?limit=${limit}`)
}

// -- an appearance model, before and as it is sent -------------------------------------

/** How large an appearance model may be: the gateway's own limit. */
export const MAX_GLTF_BYTES = 32 * 1024 * 1024

/** A file the page refuses before any request leaves it; `problem` says which guard it met. */
export class FileRefusedError extends Error {
  readonly problem: string

  constructor(problem: string, message: string) {
    super(message)
    this.name = "FileRefusedError"
    this.problem = problem
  }
}

/** Why `file` is not an appearance model the gateway will store, or null when it may be one. */
export function gltfUploadProblem(file: { readonly name: string; readonly size: number }): string | null {
  const lowered = file.name.toLowerCase()
  if (!lowered.endsWith(".gltf") && !lowered.endsWith(".glb")) {
    return `「${file.name}」不是 glTF 模型：场所的外观模型只能是 .gltf 或 .glb 文件。`
  }
  if (file.size > MAX_GLTF_BYTES) {
    return `「${file.name}」超过网关允许的 32 MiB，没有上传。`
  }
  return null
}

/** The form a file's name says its bytes are in. */
function gltfMediaOf(filename: string): "model/gltf-binary" | "model/gltf+json" {
  return filename.toLowerCase().endsWith(".glb") ? "model/gltf-binary" : "model/gltf+json"
}

/** Turns one refusal into the same typed errors the gateway client answers with. */
async function refusalFrom(response: Response): Promise<GatewayError> {
  let envelope: Record<string, unknown> | null = null
  try {
    const parsed: unknown = await response.json()
    if (typeof parsed === "object" && parsed !== null) {
      envelope = parsed as Record<string, unknown>
    }
  } catch {
    envelope = null
  }
  const code = typeof envelope?.["error_code"] === "string" ? envelope["error_code"] : ""
  const message = typeof envelope?.["message"] === "string" ? envelope["message"] : `the gateway answered HTTP ${response.status}`
  const details =
    typeof envelope?.["details"] === "object" && envelope?.["details"] !== null
      ? (envelope["details"] as Record<string, unknown>)
      : {}
  if (response.status === 401) {
    return new NotSignedInError(response.status, code, message, details)
  }
  return new GatewayError(response.status, code, message, details)
}

/** The bytes of a file, read the way this browser lets one be read. */
async function fileBytes(file: Blob): Promise<Uint8Array> {
  if (typeof file.arrayBuffer === "function") {
    return new Uint8Array(await file.arrayBuffer())
  }
  // A browser whose files cannot be read as a buffer hands them to its file reader.
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(new Uint8Array(reader.result as ArrayBuffer))
    reader.onerror = () => reject(reader.error ?? new Error("the file could not be read"))
    reader.readAsArrayBuffer(file)
  })
}

/**
 * Stores a glTF or GLB appearance model of a venue: `POST /api/v1/twin/venues/{id}/gltf`, whose
 * body is the model's bytes. A file that is not a `.gltf` or `.glb`, or that is too large, is
 * refused before any request is made.
 */
export async function uploadVenueGltf(
  fetchImpl: typeof fetch,
  venueId: string,
  file: File,
): Promise<GltfUploadResponseJson> {
  const problem = gltfUploadProblem(file)
  if (problem !== null) {
    throw new FileRefusedError("not_a_gltf_file", problem)
  }
  // The file is read before anything is sent, so that a file this browser cannot read is not
  // told of as a gateway that cannot be reached.
  const bytes = await fileBytes(file)
  let response: Response
  try {
    response = await fetchImpl(twinVenueGltfPath(venueId, file.name), {
      method: "POST",
      credentials: "include",
      headers: {
        Accept: "application/json",
        "Content-Type": gltfMediaOf(file.name),
        "X-CSRF-Token": "wsim-console",
      },
      body: bytes as unknown as BodyInit,
    })
  } catch {
    throw new GatewayUnreachableError()
  }
  if (!response.ok) {
    throw await refusalFrom(response)
  }
  return (await response.json()) as GltfUploadResponseJson
}

/** Whether the error is the gateway refusing a change to what belongs to a Live Site. */
export function isSiteLockedRefusal(error: unknown): error is GatewayError {
  return error instanceof GatewayError && error.status === 403 && error.code === "SITE_BOUNDARY_LOCKED"
}

/** Whether the error is the gateway saying an edit arrived after a later one had superseded it. */
export function isSupersededEditRefusal(error: unknown): boolean {
  return error instanceof GatewayError && error.status === 422 && error.details["reason"] === "superseded_edit"
}

/** One sentence of the console's own for whatever a request met. */
export function workbenchErrorMessage(error: unknown): string {
  if (error instanceof FileRefusedError) {
    return error.message
  }
  if (isSiteLockedRefusal(error)) {
    return "现场设备只读：这项改动属于现场（Live Site），网关已拒绝；现场设备只被读取，不被修改。"
  }
  if (error instanceof GatewayError && error.status === 503) {
    return "引擎当前不可用，这次改动没有计算；请稍后用「立即应用并重算」再试。"
  }
  if (error instanceof GatewayError && error.status === 404) {
    return "网关中没有这条记录。"
  }
  if (isSupersededEditRefusal(error)) {
    return "这次改动已被更新的一次改动取代，没有计算。"
  }
  return errorMessageOf(error)
}

// -- a scene file brought in by a person -------------------------------------------------

/** What names a scene file the console writes, so that it is told from any other JSON. */
export const SCENE_FILE_FORMAT = "wsim.twin.scene-bundle"

/** How large a scene file may be that a person brings in. */
export const MAX_SCENE_FILE_CHARS = 5 * 1024 * 1024

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value)
const isText = (value: unknown): value is string => typeof value === "string" && value.trim() !== ""
const isCount = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value) && value >= 0

const ACTION_KINDS: readonly string[] = ["move", "station_switch", "interference", "sample"]

export interface SceneExportDocument {
  readonly format: typeof SCENE_FILE_FORMAT
  readonly version: 1
  /** The venue the scene was made in, as its document; null when only the scene is exported. */
  readonly venue: TwinVenueJson | null
  readonly bundle: TwinSceneBundleJson
}

/** The scene and the venue it was made in, as one document to export. */
export function sceneExportDocument(venue: TwinVenueJson | null, bundle: TwinSceneBundleJson): SceneExportDocument {
  return { format: SCENE_FILE_FORMAT, version: 1, venue, bundle }
}

/** Why a scene file was refused. */
export type SceneFileProblem = "not_json" | "too_large" | "not_a_document" | "no_scene" | "bad_timeline_action" | "bad_venue"

export type SceneFileRead =
  | { readonly ok: true; readonly venue: TwinVenueJson | null; readonly bundle: TwinSceneBundleJson }
  | { readonly ok: false; readonly problem: SceneFileProblem; readonly detail: string }

/** What a person reads for a refused scene file. */
export function sceneFileProblemWord(problem: SceneFileProblem): string {
  const words: Readonly<Record<SceneFileProblem, string>> = {
    not_json: "这个文件不是 JSON 文本。",
    too_large: "这个文件超过 5 MiB，没有读取。",
    not_a_document: "这个文件不是一个场景文档（一个 JSON 对象）。",
    no_scene: "这个文件里没有可读取的场景（TwinSceneBundle）。",
    bad_timeline_action: "场景时间轴里有一个动作无法读取：动作的编号、类型、时刻或目标不完整。",
    bad_venue: "文件里的场所文档（TwinVenue）无法读取。",
  }
  return words[problem]
}

/** Whether a scene names its venue and its scenario as the contract does. */
function readsAsScene(value: Record<string, unknown>): boolean {
  if (!isText(value["bundle_id"]) || !isText(value["name"]) || !isObject(value["scenario"])) {
    return false
  }
  const venue = value["venue"]
  return isObject(venue) && isText(venue["venue_id"]) && isText(venue["version"]) && isText(venue["sha256"])
}

/** Whether every timed action of a scene can be read: an id, a known kind, a moment and a target. */
function readsAsTimeline(value: unknown): boolean {
  if (value === undefined) {
    return true
  }
  if (!Array.isArray(value)) {
    return false
  }
  return value.every((item: unknown) => {
    if (!isObject(item)) {
      return false
    }
    const params = item["params"]
    return (
      isText(item["action_id"]) &&
      typeof item["kind"] === "string" &&
      ACTION_KINDS.includes(item["kind"]) &&
      isCount(item["at_s"]) &&
      isText(item["target_id"]) &&
      (params === undefined || isObject(params))
    )
  })
}

/**
 * Reads the text of a scene file a person brought in. Nothing of it is trusted: the document is
 * read field by field, and anything that is not a scene document is refused whole before any of
 * it is sent to the gateway — which then holds it to the frozen contract. A key that happens to
 * be `__proto__` stays an ordinary property of the object it was written in: nothing here copies
 * a file's keys onto anything else.
 */
export function readSceneBundleFile(text: string): SceneFileRead {
  if (text.length > MAX_SCENE_FILE_CHARS) {
    return { ok: false, problem: "too_large", detail: `${text.length} characters` }
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(text) as unknown
  } catch {
    return { ok: false, problem: "not_json", detail: "JSON.parse" }
  }
  if (!isObject(parsed)) {
    return { ok: false, problem: "not_a_document", detail: typeof parsed }
  }
  const bundle = parsed["bundle"]
  if (!isObject(bundle) || !readsAsScene(bundle) || !readsAsTimeline(bundle["timeline_actions"])) {
    if (isObject(bundle) && readsAsScene(bundle)) {
      return { ok: false, problem: "bad_timeline_action", detail: "timeline_actions" }
    }
    return { ok: false, problem: "no_scene", detail: "bundle" }
  }
  const venue = parsed["venue"]
  if (venue !== null && venue !== undefined) {
    if (!isObject(venue) || !isText(venue["venue_id"]) || !isText(venue["version"]) || !isText(venue["name"])) {
      return { ok: false, problem: "bad_venue", detail: "venue" }
    }
    return { ok: true, venue: venue as unknown as TwinVenueJson, bundle: bundle as unknown as TwinSceneBundleJson }
  }
  return { ok: true, venue: null, bundle: bundle as unknown as TwinSceneBundleJson }
}

// -- a table the workbench writes as CSV ---------------------------------------------------

/** Text that begins the way a formula does in a spreadsheet: after any whitespace, one of the marks a formula starts with. */
const FORMULA_START = /^\s*[=+\-@]/

/**
 * Text that cannot be taken for a formula when the file is opened in a spreadsheet: one that
 * begins the way a formula does is written with an apostrophe before it, which every spreadsheet
 * reads as "the text that follows". Leading tabs and carriage returns count as whitespace, since
 * a spreadsheet skips them before it reads the mark.
 */
export function spreadsheetSafe(text: string): string {
  return FORMULA_START.test(text) ? `'${text}` : text
}

/** One cell as CSV writes it: quoted when it holds a comma, a quote or a new line. */
function csvCell(value: string | number | boolean | null | undefined): string {
  if (value === null || value === undefined) {
    return ""
  }
  // Only text can be taken for a formula: a negative number is written as the number it is.
  const text = typeof value === "string" ? spreadsheetSafe(value) : String(value)
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text
}

/** The rows as a CSV table: the column names, then one line for each row. Every text cell is kept from being read as a formula. */
export function buildWorkbenchCsv(
  columns: readonly string[],
  rows: ReadonlyArray<Readonly<Record<string, string | number | boolean | null | undefined>>>,
): string {
  return `${[columns.join(","), ...rows.map((row) => columns.map((column) => csvCell(row[column])).join(","))].join("\n")}\n`
}
