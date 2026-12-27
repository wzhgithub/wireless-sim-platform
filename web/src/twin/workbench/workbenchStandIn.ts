/**
 * A stand-in for the gateway's twin routes that keeps state and holds the workbench to the
 * gateway's own rules. It is the network the workbench's page tests run against.
 *
 * The console's `FakeGateway` answers each route with whatever a test says. That shows what the page
 * makes of an answer, but not whether the page's requests are ones the gateway would take: a page
 * that numbered its edits wrongly, or sent a value the gateway refuses, met a stand-in that made
 * nothing of it. This stand-in keeps what the gateway keeps — the sessions and the edits each has
 * taken, the jobs and how they stand, the coverage fields it still holds, the venues stored — and
 * answers as the gateway does when a request breaks a rule (`wsim/gateway/twin.py`):
 *
 * - an edit numbered with the number of one the session has already taken, or a lower one, is a
 *   422 `superseded_edit`, and the job of the edit it supersedes is cancelled only once the new
 *   edit has been checked and taken;
 * - an edit that would change what belongs to a venue's Live Site is a 403 `SITE_BOUNDARY_LOCKED`;
 * - an edit naming something the scene has not, or a value a field cannot take — a width of zero,
 *   a route of one corner, a jammer switched outside the window in which it emits — is a 400;
 * - an edit that names a run made in another session is a 422, and one naming no run a 404;
 * - a scene or a venue brought by a client is held to the contracts before anything is made of it,
 *   and an appearance model must be a glTF 2.0 document.
 *
 * What is no rule — how long a job takes, which request is refused, which answer is late — is the
 * test's to decide through the options and the hooks.
 */

import { FakeGateway } from "../../testing/fakeGateway"
import type { FakeAnswer, FakeRequest } from "../../testing/fakeGateway"
import type {
  CoverageCalibrationJson,
  CoverageFieldResponseJson,
  LiveEditPatchJson,
  PrecomputedFieldRefJson,
  TwinSceneBundleJson,
  TwinVenueJson,
  TwinVenueRefJson,
  VenueObstacleJson,
  VenueRouteJson,
} from "../api/types"
import type { EstimateJson, TwinRecomputeJson } from "./workbenchApi"
import { sceneBundleProblem, venueDocumentProblem } from "./workbenchApi"
import {
  BASE_RUN_ID,
  biasFitFixture,
  calibrationFixture,
  comparisonFixture,
  coverageFieldFixture,
  estimateFixture,
  labFieldRefsFixture,
  recommendationFixture,
  runSummaryFixture,
  walkRoutesFixture,
  workbenchBundleFixture,
  workbenchFrame,
  workbenchMeta,
  workbenchVenueFixture,
} from "./workbenchFixtures"

/** How many sessions the stand-in has routes ready for. */
const SESSION_POOL = 8
/** How many edits of one session the stand-in has status routes ready for. */
const EDIT_POOL = 12
/** How many coverage fields the gateway keeps before it forgets the oldest. */
const KEPT_FIELDS = 32
/** How many points one coverage grid may hold. */
const MAX_GRID_POINTS = 20000
/** How large an appearance model may be. */
const MAX_GLTF_BYTES = 32 * 1024 * 1024

const SESSIONS = "/api/v1/twin/sessions"
const NOW = "2026-12-25T08:00:00Z"
const SESSION_ID_OF = (opened: number): string => `sess-${opened}`
const SCHEDULERS: readonly string[] = ["rr", "pf", "priority"]

type JobStatus = TwinRecomputeJson["status"]

/** What a test decides that is no rule of the gateway. */
export interface StandInOptions {
  /** The scene the library holds; the laboratory's small workbench scene unless a test says otherwise. */
  readonly bundle?: TwinSceneBundleJson
  readonly venue?: TwinVenueJson
  /** The venue ships the laboratory's eleven ray fields and three walks, made as synthetic reference data. */
  readonly labFields?: boolean
  /** With `labFields`: the walks were recorded by a campaign, as a measured venue's are — a walk's `method` is empty, and a Calibration says its readings are `recorded`. */
  readonly recordedWalks?: boolean
  /** The host has Sionna RT, so a field asked of it is traced by it; without this, asking for it is answered by the built-in caster. */
  readonly sionnaInstalled?: boolean
  /** Other scenes the library holds besides the first. */
  readonly otherScenes?: readonly TwinSceneBundleJson[]
  /** Other versions of the venue the gateway stores, as a store seeded before a place changed keeps its earlier version beside the newest. */
  readonly otherVenues?: readonly TwinVenueJson[]
  /** What the gateway answers when a venue version is read; a status other than 200 is a refusal. */
  readonly venueStatus?: number
  /** What the gateway answers every request for the session's exact run with; the default queues a job. */
  readonly firstRun?: { readonly status: number; readonly body: unknown }
  /** Refuse the edits with these numbers, as a gateway that cannot take them would. */
  readonly refused?: Readonly<Record<number, { readonly status: number; readonly code: string }>>
  /** How the recomputation of an edit stands, by the edit's number; an edit named here is answered as given, every time. */
  readonly recompute?: Readonly<Record<number, Readonly<Record<string, unknown>>>>
  /** The first edit's recomputation waits until the second edit has been sent, and is then cancelled as superseded. */
  readonly supersedeFirst?: boolean
  /** While this answers false, every recomputation is answered as pending: a test holds the engine until it lets it go. */
  readonly hold?: () => boolean
}

/** A request a test names: by its method and by its path, in full or as a pattern. */
export interface RequestMatch {
  readonly method: string
  readonly path: string | RegExp
  /** How many matching requests the match is for, counted from the first; every one when left out. */
  readonly times?: number
}

/** A refusal a test has the gateway answer. */
export interface Refusal {
  readonly status: number
  readonly code: string
  readonly message?: string
  readonly details?: Readonly<Record<string, unknown>>
}

interface SessionRecord {
  readonly id: string
  readonly bundle: TwinSceneBundleJson
  /** The venue as the session's scene names it now, with the edits made to its bodies and routes. */
  venue: TwinVenueJson
  venueRef: TwinVenueRefJson
  latestEditSeq: number | null
  baseRunId: string | null
  venueEdits: number
}

interface JobRecord {
  readonly jobId: string
  readonly sessionId: string
  readonly editSeq: number | null
  status: JobStatus
  runId: string
}

interface FieldRecord {
  readonly field: CoverageFieldResponseJson
  readonly venueId: string
}

/** The scene a coverage field is asked of: its venue by version, and the scene as it stands. */
interface SceneStand {
  readonly venueId: string
  readonly venueVersion: string
  /** What makes the scene the one it is: a session's as it stands — one that has taken an edit is another — or a scene of the library by its id. */
  readonly stands: string
}

interface StoredVenue {
  readonly venue: TwinVenueJson
  readonly sha256: string
  /** A venue the platform ships: only an Administrator may add a version under its id. */
  readonly platform: boolean
}

interface Deferred {
  readonly match: RequestMatch
  seen: number
  readonly waiting: (() => void)[]
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value)
const isNumber = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value)
const isPoint = (value: unknown, positive = false): value is [number, number, number] =>
  Array.isArray(value) && value.length === 3 && value.every((axis) => isNumber(axis) && (!positive || axis > 0))

const bodyOf = (request: FakeRequest): Record<string, unknown> => (isRecord(request.body) ? request.body : {})
const queryOf = (request: FakeRequest): URLSearchParams => new URL(request.path, "https://console.local").searchParams

const refusal = (status: number, code: string, message: string, details: Record<string, unknown> = {}): FakeAnswer => ({
  status,
  body: { error_code: code, message, details },
})
const invalid = (message: string, reason: string, details: Record<string, unknown> = {}): FakeAnswer =>
  refusal(400, "SCHEMA_VALIDATION_ERROR", message, { reason, ...details })
const notFound = (what: string): FakeAnswer => refusal(404, "RESOURCE_NOT_FOUND", `${what} is not registered`, {})
const answer = (status: number, body: unknown): FakeAnswer => ({ status, body })
const lockedRefusal = (venue: TwinVenueJson, violation: string): FakeAnswer =>
  refusal(403, "SITE_BOUNDARY_LOCKED", "this would change what belongs to the venue's Live Site", {
    venue_id: venue.venue_id,
    reason: "live_site_changed",
    violations: [violation],
  })

/** A walk a campaign recorded, where the laboratory's fixture ships one made as synthetic reference data: nobody computed a recorded walk, so its `method` is empty. */
const recordedWalk = (field: PrecomputedFieldRefJson): PrecomputedFieldRefJson =>
  field.kind === "measured_walk" ? { ...field, method: "", source_note: "实测步行：外场采集记录的一次步行读数。" } : field

/** A digest-shaped word for bytes the stand-in stores: the stand-in computes no digest, and a test reads only its shape. */
function digestOf(bytes: Uint8Array): string {
  let hash = 0x811c9dc5
  for (const byte of bytes) {
    hash = Math.imul(hash ^ byte, 0x01000193) >>> 0
  }
  const word = (seed: number): string => {
    let value = (hash ^ Math.imul(seed, 0x9e3779b1)) >>> 0
    let text = ""
    for (let round = 0; round < 4; round += 1) {
      value = (Math.imul(value, 0x01000193) ^ seed) >>> 0
      text += value.toString(16).padStart(8, "0")
    }
    return text
  }
  return word(1) + word(2)
}

/** Whether a text is a glTF 2.0 document, as the gateway reads one. */
function gltfDocumentProblem(text: string, filename: string): FakeAnswer | null {
  let document: unknown
  try {
    document = JSON.parse(text) as unknown
  } catch {
    return invalid("the document is not JSON", "invalid_gltf_document", { filename })
  }
  const version = isRecord(document) && isRecord(document["asset"]) ? document["asset"]["version"] : undefined
  return version === "2.0" ? null : invalid("the document does not declare glTF 2.0", "invalid_gltf_document", { filename })
}

/** Why the gateway would refuse an appearance model, or null when it would store it. */
export function gltfProblem(data: Uint8Array, filename: string): FakeAnswer | null {
  const lowered = filename.toLowerCase()
  if (!lowered.endsWith(".glb") && !lowered.endsWith(".gltf")) {
    return invalid("an imported appearance model is a .glb or a .gltf file", "unsupported_filename", { filename })
  }
  if (data.byteLength > MAX_GLTF_BYTES) {
    return invalid("a glTF asset holds at most 32 MiB", "too_large", { filename })
  }
  if (lowered.endsWith(".gltf")) {
    return gltfDocumentProblem(new TextDecoder().decode(data), filename)
  }
  // A binary container: a header of twelve bytes, then its chunks, the first of them the glTF JSON.
  if (data.byteLength < 20) {
    return invalid("the binary container is shorter than its header and a first chunk", "invalid_glb", { filename })
  }
  const view = new DataView(data.buffer, data.byteOffset, data.byteLength)
  const magic = String.fromCharCode(data[0] ?? 0, data[1] ?? 0, data[2] ?? 0, data[3] ?? 0)
  const version = view.getUint32(4, true)
  const length = view.getUint32(8, true)
  const jsonLength = view.getUint32(12, true)
  const jsonType = view.getUint32(16, true)
  if (magic !== "glTF" || version !== 2) {
    return invalid("not a glTF 2.0 binary container", "invalid_glb", { filename })
  }
  if (length !== data.byteLength || 20 + jsonLength > data.byteLength) {
    return invalid("the container's lengths do not add up to its bytes", "invalid_glb", { filename })
  }
  if (jsonType !== 0x4e4f534a) {
    return invalid("the first chunk of a binary container is the glTF JSON", "invalid_glb", { filename })
  }
  return gltfDocumentProblem(new TextDecoder().decode(data.subarray(20, 20 + jsonLength)), filename)
}

/** The gateway's twin routes for the workbench's tests, with the state the gateway keeps. */
export class WorkbenchStandIn {
  readonly gateway: FakeGateway
  readonly options: StandInOptions
  readonly library: TwinSceneBundleJson
  private readonly storedVenues = new Map<string, StoredVenue>()
  /** The scene library: what `GET /scenes` lists. */
  private readonly libraryScenes = new Map<string, TwinSceneBundleJson>()
  /** Every scene the gateway may name by id: the library's, and those sessions were opened on. */
  private readonly knownScenes = new Map<string, TwinSceneBundleJson>()
  private readonly sessions = new Map<string, SessionRecord>()
  private readonly jobs = new Map<string, JobRecord>()
  private readonly fields = new Map<string, FieldRecord>()
  /** The id of the field kept for each ask — its scene as it stands and its grid — so that an ask made again is the same field. */
  private readonly fieldOfAsk = new Map<string, string>()
  /** Every run the stand-in made, and the session that made it. */
  private readonly runs = new Map<string, string>()
  private readonly forced: { match: RequestMatch; refusal: Refusal; seen: number }[] = []
  /** Requests that die as they do when the network is down. */
  private readonly dead: RequestMatch[] = []
  private readonly deferred: Deferred[] = []
  /** How many coverage fields the gateway has forgotten, which still count in the names of those it keeps. */
  private forgotten = 0
  private sessionsOpened = 0
  private runsQueued = 0

  constructor(gateway: FakeGateway, options: StandInOptions = {}) {
    this.gateway = gateway
    this.options = options
    this.library = options.bundle ?? workbenchBundleFixture()
    const shipped = options.venue ?? workbenchVenueFixture()
    const labFields = options.recordedWalks === true ? labFieldRefsFixture().map(recordedWalk) : labFieldRefsFixture()
    const venue =
      options.labFields === true
        ? { ...shipped, precomputed_fields: labFields, routes: [...shipped.routes, ...walkRoutesFixture()] }
        : shipped
    this.storedVenues.set(`${venue.venue_id}@${venue.version}`, { venue, sha256: "d".repeat(64), platform: true })
    for (const other of options.otherVenues ?? []) {
      this.storedVenues.set(`${other.venue_id}@${other.version}`, { venue: other, sha256: "d".repeat(64), platform: true })
    }
    this.libraryScenes.set(this.library.bundle_id, this.library)
    this.knownScenes.set(this.library.bundle_id, this.library)
    for (const scene of options.otherScenes ?? []) {
      this.libraryScenes.set(scene.bundle_id, scene)
      this.knownScenes.set(scene.bundle_id, scene)
    }
    this.register()
  }

  /** The function a test hands the console in place of the browser's fetch. */
  readonly fetch: typeof fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const path = typeof input === "string" ? input : input instanceof URL ? `${input.pathname}${input.search}` : input.url
    const playback = /\/api\/v1\/twin\/runs\/([^/]+)\/playback\/(meta|frames|detail)(\?.*)?$/.exec(path)
    const runId = playback === null ? "" : decodeURIComponent(playback[1] ?? "")
    if (playback === null || !this.runs.has(runId)) {
      return this.gateway.fetch(input, init)
    }
    // The playback of a run is answered here: a run's id is not known until the run is made.
    const method = (init?.method ?? "GET").toUpperCase()
    const answered = this.playback(runId, playback[2] ?? "", playback[3] ?? "")
    this.gateway.requests.push({ method, path, credentials: init?.credentials ?? "same-origin", headers: {}, body: undefined, status: answered.status })
    return new Response(JSON.stringify(answered.body), { status: answered.status, headers: { "Content-Type": "application/json" } })
  }

  // -- what a test decides -------------------------------------------------------------------------

  /** Has the gateway answer matching requests with a refusal, whatever its routes would say. */
  refuse(match: RequestMatch, refusal: Refusal): void {
    this.forced.push({ match, refusal, seen: 0 })
  }

  /** Forgets every refusal a test asked for. */
  forgive(): void {
    this.forced.length = 0
  }

  /** Has matching requests die where they stand, as they do when the gateway cannot be reached. */
  cut(match: RequestMatch): void {
    this.dead.push(match)
  }

  /** Forgets every request the network was to drop. */
  mend(): void {
    this.dead.length = 0
  }

  /** Has another client take an edit of a session, so that the page's count of the edits falls behind the gateway's. */
  takeEdit(sessionId: string, seq: number): void {
    const session = this.sessions.get(sessionId)
    if (session !== undefined) {
      session.latestEditSeq = seq
    }
  }

  /**
   * Holds the answer to matching requests until the function it answers is called, so that an
   * answer arrives after a later one. The answer is read when the request arrives, as the gateway
   * would have written it then.
   */
  defer(match: RequestMatch): () => void {
    const deferred: Deferred = { match, seen: 0, waiting: [] }
    this.deferred.push(deferred)
    return () => {
      for (const resolve of deferred.waiting.splice(0)) {
        resolve()
      }
    }
  }

  /** The scene a session was opened on, by the session's id. */
  sceneOf(sessionId: string): TwinSceneBundleJson | null {
    return this.sessions.get(sessionId)?.bundle ?? null
  }

  /** How many sessions have been opened. */
  sessionsCount(): number {
    return this.sessionsOpened
  }

  // -- matching what a test decided -------------------------------------------------------------------

  private matches(match: RequestMatch, request: FakeRequest): boolean {
    if (request.method !== match.method.toUpperCase()) {
      return false
    }
    return typeof match.path === "string"
      ? request.path === match.path || request.path.startsWith(`${match.path}?`)
      : match.path.test(request.path)
  }

  /** The request is one a test holds back: its answer waits until the test lets it go. */
  private held(request: FakeRequest): Promise<void> | null {
    for (const deferred of this.deferred) {
      if (!this.matches(deferred.match, request)) {
        continue
      }
      deferred.seen += 1
      if (deferred.match.times === undefined || deferred.seen <= deferred.match.times) {
        return new Promise<void>((resolve) => {
          deferred.waiting.push(resolve)
        })
      }
    }
    return null
  }

  /** The refusal a test asked for this request, if it is one of those the test named. */
  private forcedRefusal(request: FakeRequest): Refusal | null {
    for (const forced of this.forced) {
      if (!this.matches(forced.match, request)) {
        continue
      }
      forced.seen += 1
      if (forced.match.times === undefined || forced.seen <= forced.match.times) {
        return forced.refusal
      }
    }
    return null
  }

  /** Registers a route: what it answers, behind what the test decided about the request. */
  private route(method: string, path: string, handle: (request: FakeRequest) => FakeAnswer): void {
    this.gateway.answer(method, path, async (request: FakeRequest): Promise<FakeAnswer> => {
      if (this.dead.some((match) => this.matches(match, request))) {
        throw new TypeError("Failed to fetch")
      }
      const gate = this.held(request)
      if (gate !== null) {
        const written = handle(request)
        await gate
        return written
      }
      const forced = this.forcedRefusal(request)
      return forced === null
        ? handle(request)
        : { status: forced.status, body: { error_code: forced.code, message: forced.message ?? "the gateway's own words", details: forced.details ?? {} } }
    })
  }

  private register(): void {
    this.route("GET", "/api/v1/twin/scenes", () =>
      answer(200, {
        bundles: [...this.libraryScenes.values()].map((scene) => ({
          bundle_id: scene.bundle_id,
          name: scene.name,
          venue_id: scene.venue.venue_id,
          venue_version: scene.venue.version,
          sha256: "e".repeat(64),
          owner_user_id: null,
          created_at: NOW,
        })),
      }),
    )
    for (const scene of this.libraryScenes.values()) {
      this.route("GET", `/api/v1/twin/scenes/${scene.bundle_id}`, () =>
        answer(200, { bundle: scene, sha256: "e".repeat(64), owner_user_id: null, created_at: NOW }),
      )
    }
    this.route("POST", "/api/v1/twin/scenes", (request) => this.checkScene(bodyOf(request)["bundle"], true))
    this.route("POST", "/api/v1/twin/venues", (request) => this.storeBroughtVenue(bodyOf(request)["venue"]))
    this.route("POST", SESSIONS, (request) => {
      const checked = this.checkScene(bodyOf(request)["bundle"], false)
      if (checked.status !== 201) {
        return checked
      }
      return answer(201, this.sessionAnswer(this.openSession(bodyOf(request)["bundle"] as TwinSceneBundleJson)))
    })
    this.route("GET", SESSIONS, () => answer(200, []))
    this.route("GET", "/api/v1/runs", () => answer(200, [...this.runs.keys()].reverse().map((runId) => runSummaryFixture(runId))))
    this.route("POST", "/api/v1/twin/coverage", (request) => this.coverage(request))
    this.route("POST", "/api/v1/twin/coverage/calibration", (request) => this.calibration(request))
    this.route("POST", "/api/v1/twin/coverage/delta", (request) => this.delta(request))
    this.route("POST", "/api/v1/twin/coverage/bias-regression", (request) => this.fit(request))
    this.route("POST", "/api/v1/twin/compare", (request) => this.compare(request))
    this.route("POST", "/api/v1/twin/recommend-stations", (request) => this.recommend(request))
    for (const key of this.storedVenues.keys()) {
      const [venueId, version] = key.split("@")
      this.route("GET", `/api/v1/twin/venues/${venueId}/versions/${version}`, () => {
        if (this.options.venueStatus !== undefined && this.options.venueStatus !== 200) {
          return notFound("venue")
        }
        const stored = this.venueStored(venueId ?? "", version ?? "")
        return stored === undefined ? notFound("venue") : answer(200, { venue: stored.venue, sha256: stored.sha256, owner_user_id: null, created_at: NOW })
      })
    }
    this.route("GET", "/api/v1/twin/venues", () =>
      answer(200, {
        venues: [...this.storedVenues.values()].map((stored) => ({
          venue_id: stored.venue.venue_id,
          version: stored.venue.version,
          name: stored.venue.name,
          kind: stored.venue.kind,
          sha256: stored.sha256,
          owner_user_id: null,
          created_at: NOW,
        })),
      }),
    )
    this.route("POST", `/api/v1/twin/venues/${this.library.venue.venue_id}/gltf`, (request) => this.upload(request))
    for (let opened = 1; opened <= SESSION_POOL; opened += 1) {
      const id = SESSION_ID_OF(opened)
      const base = `${SESSIONS}/${id}`
      this.route("GET", base, () => {
        const session = this.sessions.get(id)
        return session === undefined ? notFound("twin session") : answer(200, this.sessionAnswer(session))
      })
      this.route("POST", `${base}/run`, () => this.queueRun(id))
      this.route("POST", `${base}/estimate`, (request) => this.estimate(id, request))
      this.route("POST", `${base}/recompute`, (request) => this.recompute(id, request))
      this.route("POST", `${base}/restore-site`, () => this.restoreSite(id))
      for (let seq = 1; seq <= EDIT_POOL; seq += 1) {
        this.route("GET", `${base}/recompute/${seq}`, () => this.editStatus(id, seq))
        this.route("GET", `/api/v1/jobs/job-${id}-edit-${seq}`, (request) => this.readJob(request))
      }
      this.route("GET", `/api/v1/jobs/job-${id}-run`, (request) => this.readJob(request))
    }
  }

  // -- venues, scenes and sessions -------------------------------------------------------------------

  private venueStored(venueId: string, version: string): StoredVenue | undefined {
    return this.storedVenues.get(`${venueId}@${version}`)
  }

  private sessionAnswer(session: SessionRecord): Record<string, unknown> {
    return {
      session_id: session.id,
      owner_user_id: "usr-researcher",
      engine_backend: "python_ref",
      window_ms: 100,
      venue: session.venueRef,
      latest_edit_seq: session.latestEditSeq,
      base_run_id: session.baseRunId,
      created_at: NOW,
      updated_at: NOW,
    }
  }

  /** A scene brought by a client: held to the contract and to its venue's Live Site before anything is made of it. */
  private checkScene(value: unknown, toLibrary: boolean): FakeAnswer {
    const problem = sceneBundleProblem(value)
    if (problem !== null) {
      return invalid("the scene does not read as a TwinSceneBundle", "invalid_scene", { problem })
    }
    const scene = value as TwinSceneBundleJson
    const stored = this.venueStored(scene.venue.venue_id, scene.venue.version)
    if (stored === undefined) {
      return notFound("venue")
    }
    const aimed = scene.timeline_actions.find((action) => stored.venue.site_boundary.locked_node_ids.includes(action.target_id))
    if (aimed !== undefined) {
      return lockedRefusal(stored.venue, `node ${aimed.target_id}, by a ${aimed.kind} action of the timeline at ${aimed.at_s} s`)
    }
    this.knownScenes.set(scene.bundle_id, scene)
    if (toLibrary) {
      this.libraryScenes.set(scene.bundle_id, scene)
    }
    return answer(201, { bundle: scene, sha256: "9".repeat(64), owner_user_id: "usr-researcher", created_at: NOW })
  }

  /** A venue brought by a client: held to the contract, and to who may store a version under an id. */
  private storeBroughtVenue(value: unknown): FakeAnswer {
    const problem = venueDocumentProblem(value)
    if (problem !== null) {
      return invalid("the venue does not read as a TwinVenue", "invalid_venue", { problem })
    }
    const venue = value as TwinVenueJson
    const stored = this.venueStored(venue.venue_id, venue.version)
    if (stored !== undefined) {
      // A version already stored is never replaced; the same content is the version already there.
      return JSON.stringify(stored.venue) === JSON.stringify(venue)
        ? answer(201, { venue: stored.venue, sha256: stored.sha256, owner_user_id: null, created_at: NOW })
        : refusal(409, "RESOURCE_CONFLICT", "a version already stored with other content is never replaced", { reason: "immutable_conflict" })
    }
    const platformOwns = [...this.storedVenues.values()].some((item) => item.platform && item.venue.venue_id === venue.venue_id)
    if (platformOwns) {
      return refusal(403, "FORBIDDEN", "venue belongs to the platform, and only an Administrator may add a version to it", {
        venue_id: venue.venue_id,
        reason: "platform_venue",
      })
    }
    this.storedVenues.set(`${venue.venue_id}@${venue.version}`, { venue, sha256: "c".repeat(64), platform: false })
    return answer(201, { venue, sha256: "c".repeat(64), owner_user_id: "usr-researcher", created_at: NOW })
  }

  /** Opens a session on a scene the gateway holds; the scene has been checked already. */
  private openSession(scene: TwinSceneBundleJson): SessionRecord {
    this.sessionsOpened += 1
    const record: SessionRecord = {
      id: SESSION_ID_OF(this.sessionsOpened),
      bundle: scene,
      venue: this.venueStored(scene.venue.venue_id, scene.venue.version)?.venue ?? workbenchVenueFixture(),
      venueRef: scene.venue,
      latestEditSeq: null,
      baseRunId: null,
      venueEdits: 0,
    }
    this.sessions.set(record.id, record)
    return record
  }

  private restoreSite(id: string): FakeAnswer {
    const session = this.sessions.get(id)
    if (session === undefined) {
      return notFound("twin session")
    }
    const boundary = session.venue.site_boundary
    if (!boundary.has_live_site) {
      return refusal(422, "SEMANTIC_VALIDATION_ERROR", "venue has no Live Site to restore", { reason: "no_live_site" })
    }
    return answer(200, {
      session_id: id,
      restored_node_ids: boundary.locked_node_ids,
      factory_default_snapshot_sha256: boundary.factory_default_snapshot_sha256,
      live_site_snapshot_sha256: boundary.factory_default_snapshot_sha256 ?? "f".repeat(64),
      at_factory_default: true,
      changed: false,
    })
  }

  // -- runs and jobs ------------------------------------------------------------------------------------

  /** An exact run of a session's scene from the beginning: queued, and succeeded when its job is read. */
  private queueRun(id: string): FakeAnswer {
    const session = this.sessions.get(id)
    if (session === undefined) {
      return notFound("twin session")
    }
    if (this.options.firstRun !== undefined) {
      return this.options.firstRun
    }
    this.runsQueued += 1
    const runId = this.runsQueued === 1 ? BASE_RUN_ID : `run-scene-${this.runsQueued}`
    this.jobs.set(`job-${id}-run`, { jobId: `job-${id}-run`, sessionId: id, editSeq: null, status: "pending", runId })
    return answer(202, { job_id: `job-${id}-run`, status: "pending", target_ref_id: "", error_code: null, result: {} })
  }

  /** A job as the gateway's jobs route answers it; one still pending has succeeded by the time it is read. */
  private readJob(request: FakeRequest): FakeAnswer {
    const job = this.jobs.get(request.path.split("/").at(-1) ?? "")
    if (job === undefined) {
      return notFound("job")
    }
    if (job.status === "pending") {
      this.finish(job)
    }
    return answer(200, { job_id: job.jobId, status: job.status, target_ref_id: "", error_code: null, result: { run_id: job.runId } })
  }

  /** A job that succeeded made its run; the session shows the run of its newest edit. */
  private finish(job: JobRecord): void {
    job.status = "succeeded"
    this.runs.set(job.runId, job.sessionId)
    const session = this.sessions.get(job.sessionId)
    if (session !== undefined && (job.editSeq === null || job.editSeq === session.latestEditSeq)) {
      session.baseRunId = job.runId
    }
  }

  // -- edits ----------------------------------------------------------------------------------------------

  /** The estimate of an edit: nothing is stored, and its patches are checked as a recomputation checks them. */
  private estimate(id: string, request: FakeRequest): FakeAnswer {
    const session = this.sessions.get(id)
    const body = bodyOf(request)
    if (session === undefined) {
      return notFound("twin session")
    }
    const address = this.addressProblem(id, body)
    if (address !== null) {
      return address
    }
    const refused = this.patchProblem(session, body["delta_patch"], body["edit_time_s"])
    return (
      refused ??
      answer(200, {
        session_id: id,
        edit_seq: body["edit_seq"],
        base_run_id: body["base_run_id"],
        edit_time_s: body["edit_time_s"],
        engine_backend: "python_ref",
        is_estimate: true,
        provenance: "estimate",
        // Each edit's estimate reads differently from the last, so that a test can tell whose it is.
        estimate: this.estimateOf(Number(body["edit_seq"])),
      })
    )
  }

  /** An estimate whose reading depends on the edit it answers, and on nothing else. */
  private estimateOf(seq: number): EstimateJson {
    return estimateFixture({ mean_rsrp_dbm: -60 - seq, provenance: `estimate of edit ${seq}` })
  }

  /** What is wrong with the address of an edit before its patches are read. */
  private addressProblem(id: string, body: Record<string, unknown>): FakeAnswer | null {
    if (body["session_id"] !== id) {
      return invalid("the edit names another session in its body than the route it was sent to", "session_mismatch", { session_id: id })
    }
    if (!isNumber(body["edit_seq"]) || !Number.isInteger(body["edit_seq"]) || body["edit_seq"] < 1) {
      return refusal(422, "SCHEMA_VALIDATION_ERROR", "edit_seq is an integer of at least 1", { reason: "invalid_edit" })
    }
    return null
  }

  /** Takes an edit as the gateway takes one: every refusal comes before anything is changed. */
  private recompute(id: string, request: FakeRequest): FakeAnswer {
    const session = this.sessions.get(id)
    if (session === undefined) {
      return notFound("twin session")
    }
    const body = bodyOf(request)
    const address = this.addressProblem(id, body)
    if (address !== null) {
      return address
    }
    const seq = body["edit_seq"] as number
    // An edit a later one superseded is refused before anything else of it is looked at, and cancels nothing.
    if (session.latestEditSeq !== null && seq <= session.latestEditSeq) {
      return refusal(422, "SEMANTIC_VALIDATION_ERROR", "the edit was superseded: the session has already accepted a later edit", {
        session_id: id,
        latest_edit_seq: session.latestEditSeq,
        offered_edit_seq: seq,
        reason: "superseded_edit",
      })
    }
    const base = body["base_run_id"]
    if (typeof base !== "string" || !this.runs.has(base)) {
      return notFound("run")
    }
    if (this.runs.get(base) !== id && session.baseRunId !== base) {
      return refusal(422, "SEMANTIC_VALIDATION_ERROR", "the run was not made in this twin session", { reason: "base_run_not_of_session", run_id: base })
    }
    const refused = this.patchProblem(session, body["delta_patch"], body["edit_time_s"])
    if (refused !== null) {
      return refused
    }
    // What the test decided of this edit, now that the gateway's own rules would take it.
    const decided = this.options.refused?.[seq]
    if (decided !== undefined) {
      return refusal(decided.status, decided.code, "the gateway's own words", { reason: decided.code === "ENGINE_UNAVAILABLE" ? "docker_image_not_found" : "live_site_changed" })
    }
    // Taken: the recomputations it supersedes are cancelled, the scene takes the edit, and one job is queued.
    const superseded = [...this.jobs.values()].filter(
      (job) => job.sessionId === id && job.editSeq !== null && job.editSeq < seq && (job.status === "pending" || job.status === "running"),
    )
    for (const job of superseded) {
      job.status = "cancelled"
    }
    const patches = body["delta_patch"] as LiveEditPatchJson[]
    if (patches.some((patch) => patch.target_kind === "obstacle" || patch.target_kind === "route")) {
      this.editVenueOf(session, patches)
    }
    session.latestEditSeq = seq
    const job: JobRecord = {
      jobId: `job-${id}-edit-${seq}`,
      sessionId: id,
      editSeq: seq,
      status: "pending",
      runId: this.editRunId(id, seq),
    }
    this.jobs.set(job.jobId, job)
    return answer(202, {
      session_id: id,
      edit_seq: seq,
      job_id: job.jobId,
      superseded_job_ids: superseded.map((item) => item.jobId),
      resumed_from_s: null,
      estimate: this.estimateOf(seq),
    })
  }

  private editRunId(id: string, seq: number): string {
    return id === SESSION_ID_OF(1) ? `run-edit-${seq}` : `run-${id}-edit-${seq}`
  }

  /** How the recomputation of one edit stands: an edit the session never took is not found. */
  private editStatus(id: string, seq: number): FakeAnswer {
    const session = this.sessions.get(id)
    const job = this.jobs.get(`job-${id}-edit-${seq}`)
    if (session === undefined || job === undefined || session.latestEditSeq === null || seq > session.latestEditSeq) {
      return notFound(`twin session edit ${seq}`)
    }
    const stand = (status: JobStatus, runId: string | null, message = ""): FakeAnswer => {
      const twin: TwinRecomputeJson = {
        session_id: id,
        edit_seq: seq,
        job_id: job.jobId,
        status,
        run_id: runId,
        base_run_id: session.baseRunId,
        resumed_from_s: null,
        error_code: null,
        error_message: message,
      }
      return answer(200, twin)
    }
    const decided = this.options.recompute?.[seq]
    if (decided !== undefined) {
      return answer(200, decided)
    }
    if (job.status === "cancelled") {
      return stand("cancelled", null)
    }
    if (this.options.supersedeFirst && seq === 1 && session.latestEditSeq < 2) {
      return stand("pending", null)
    }
    if (this.options.hold?.() === false) {
      return stand("pending", null)
    }
    if (job.status === "pending") {
      this.finish(job)
    }
    return stand("succeeded", job.runId)
  }

  /**
   * The gateway's refusals of the patches of an edit. What belongs to a Live Site is never changed;
   * every field takes only the values it can hold.
   */
  private patchProblem(session: SessionRecord, patches: unknown, atS: unknown): FakeAnswer | null {
    if (!Array.isArray(patches) || patches.length === 0) {
      return invalid("an edit changes at least one thing", "empty_edit")
    }
    if (!isNumber(atS) || atS < 0 || atS > session.bundle.scenario.duration_s) {
      return invalid("edit_time_s is a moment inside the run", "invalid_edit")
    }
    const scenario = session.bundle.scenario as unknown as ScenarioTables
    const boundary = session.venue.site_boundary
    for (const item of patches) {
      if (!isRecord(item)) {
        return invalid("a patch is an object", "invalid_edit")
      }
      const patch = item as unknown as LiveEditPatchJson
      const target = patch.target_id
      const value = patch.value
      const field = patch.field
      // A locked station is changed by a patch aimed at it, at one of its Radio Interfaces or at a jammer on it.
      const nodeOf =
        patch.target_kind === "node"
          ? target
          : patch.target_kind === "radio_interface"
            ? (target.split("/")[0] ?? "")
            : patch.target_kind === "jammer"
              ? (scenario.jammers[target]?.node_id ?? "")
              : ""
      if (boundary.locked_node_ids.includes(nodeOf)) {
        return lockedRefusal(session.venue, `node ${nodeOf}`)
      }
      if (patch.target_kind === "obstacle" && boundary.locked_obstacle_ids.includes(target)) {
        return lockedRefusal(session.venue, `obstacle ${target}`)
      }
      const bad = (message: string, extra: Record<string, unknown> = {}): FakeAnswer => invalid(message, "invalid_edit", { target, field, ...extra })
      if (patch.target_kind === "node") {
        const node = scenario.nodes[target]
        if (node === undefined) {
          return invalid(`the scene has no node named ${target}`, "unknown_target", { target })
        }
        if (patch.op !== "set") {
          return bad("a node's position_m, route_id, speed_mps or enabled can be set")
        }
        if (field === "enabled") {
          if (typeof value !== "boolean") {
            return bad("enabled is a switch: true or false")
          }
        } else if (field === "position_m") {
          if (!isPoint(value)) {
            return bad("a position is three coordinates in metres")
          }
        } else if (field === "speed_mps") {
          if (!isNumber(value) || value < 0) {
            return bad("speed_mps is a number at least 0")
          }
        } else if (field === "route_id") {
          if (!session.venue.routes.some((route) => route.route_id === value)) {
            return invalid(`the scene has no route named ${String(value)}`, "unknown_target", { target, field })
          }
        } else {
          return bad("a node's position_m, route_id, speed_mps or enabled can be set")
        }
      } else if (patch.target_kind === "radio_interface") {
        const [nodeId = "", interfaceId = ""] = target.split("/")
        const found = scenario.nodes[nodeId] === undefined ? undefined : scenario.node_profiles[scenario.nodes[nodeId]?.profile_id ?? ""]?.interfaces.find((item) => item.interface_id === interfaceId)
        if (found === undefined) {
          return invalid(`the scene has no Radio Interface named ${target}`, "unknown_target", { target })
        }
        if (patch.op !== "set") {
          return bad("a Radio Interface's fields can be set")
        }
        if (field === "bandwidth_hz" || field === "band_center_hz") {
          if (!isNumber(value) || value <= 0) {
            return bad(`${field} is a number above 0`)
          }
        } else if (field === "tx_power_dbm" || field === "pointing_az_deg") {
          if (!isNumber(value)) {
            return bad(`${field} is a number`)
          }
          if (field === "pointing_az_deg" && found.antenna.type !== "ant.directional.v1") {
            return bad("point an antenna: this interface has no direction to point")
          }
        } else if (field === "prb_scheduler") {
          if (found.protocol_stack.type !== "mac.prb_ofdma.v1") {
            return bad("only an interface scheduled by mac.prb_ofdma.v1 has a PRB scheduler")
          }
          if (!SCHEDULERS.includes(String(value))) {
            return bad("the scheduler is rr, pf or priority")
          }
        } else {
          return bad("a Radio Interface's tx_power_dbm, band_center_hz, bandwidth_hz, pointing_az_deg or prb_scheduler can be set")
        }
      } else if (patch.target_kind === "traffic_flow") {
        const flow = scenario.traffic_flows[target]
        if (flow === undefined) {
          return invalid(`the scene has no traffic flow named ${target}`, "unknown_target", { target })
        }
        if (patch.op !== "set" || !["rate_pps", "packet_size_bytes", "mcs", "start_s", "stop_s"].includes(field)) {
          return bad("a flow's rate_pps, packet_size_bytes, mcs, start_s or stop_s can be set")
        }
        if (field === "rate_pps" && (!isRecord(flow.model?.params) || !isNumber(value) || value <= 0)) {
          return bad("rate_pps is a number above 0")
        }
      } else if (patch.target_kind === "jammer") {
        const jammer = scenario.jammers[target]
        if (jammer === undefined) {
          return invalid(`the scene has no jammer named ${target}`, "unknown_target", { target })
        }
        if (patch.op !== "set" || field !== "enabled" || typeof value !== "boolean") {
          return bad("a jammer's enabled is a switch: true or false")
        }
        // The gateway lets a live edit switch a jammer only while it emits.
        if (atS < jammer.start_s || (jammer.stop_s !== null && atS >= jammer.stop_s)) {
          return invalid(`jammer ${target} does not emit at ${String(atS)} s, so it cannot be switched then`, "jammer_not_emitting", { jammer_id: target })
        }
      } else if (patch.target_kind === "obstacle") {
        const current = session.venue.obstacles.find((obstacle) => obstacle.obstacle_id === target)
        if (patch.op === "add") {
          if (!isRecord(value)) {
            return bad("adding an obstacle gives the obstacle in value")
          }
          if (session.venue.obstacles.some((obstacle) => obstacle.obstacle_id === value["obstacle_id"])) {
            return invalid(`the venue already holds an obstacle named ${String(value["obstacle_id"])}`, "duplicate_obstacle", { obstacle_id: value["obstacle_id"] })
          }
          const fault = venueDocumentProblem({ ...NEUTRAL_VENUE, obstacles: [value] })
          if (fault !== null) {
            return bad("the obstacle does not read as a VenueObstacle")
          }
        } else if (current === undefined) {
          return invalid(`the scene has no obstacle named ${target}`, "unknown_target", { target })
        } else if (patch.op === "remove") {
          // Removing a body the venue holds is always a change the gateway takes.
        } else if (field === "height_m") {
          if (!isNumber(value) || value <= 0) {
            return bad("height_m is a number above 0")
          }
        } else if (field === "attenuation_db") {
          if (!isNumber(value) || value < 0) {
            return bad("attenuation_db is a number at least 0")
          }
        } else if (field === "position_m") {
          if (!isPoint(value)) {
            return bad("a position is three coordinates in metres")
          }
        } else if (field === "size_m") {
          if (!isPoint(value, true)) {
            return bad("size_m is three extents in metres, each above 0")
          }
        } else if (field !== "name") {
          return bad("an obstacle's position_m, size_m, attenuation_db, height_m or name can be set")
        }
      } else if (patch.target_kind === "route") {
        const current = session.venue.routes.find((route) => route.route_id === target)
        if (patch.op === "add") {
          if (!isRecord(value)) {
            return bad("adding a route gives the route in value")
          }
          if (session.venue.routes.some((route) => route.route_id === value["route_id"])) {
            return invalid(`the venue already holds a route named ${String(value["route_id"])}`, "duplicate_route", { route_id: value["route_id"] })
          }
          if (venueDocumentProblem({ ...NEUTRAL_VENUE, routes: [value] }) !== null) {
            return bad("the route does not read as a VenueRoute: at least two corners, and a speed above 0")
          }
        } else if (current === undefined) {
          return invalid(`the scene has no route named ${target}`, "unknown_target", { target })
        } else if (patch.op === "remove") {
          // Removing a route the venue holds is always a change the gateway takes.
        } else if (field === "waypoints_m") {
          if (!Array.isArray(value) || value.length < 2 || !value.every((corner) => isPoint(corner))) {
            return bad("a route has at least two corners, each three coordinates in metres")
          }
        } else if (field === "closed_loop") {
          if (typeof value !== "boolean") {
            return bad("closed_loop is true or false")
          }
        } else if (field === "default_speed_mps") {
          if (!isNumber(value) || value <= 0) {
            return bad("default_speed_mps is a number above 0")
          }
        } else {
          return bad("a route's waypoints_m, closed_loop or default_speed_mps can be set")
        }
      } else {
        return invalid(`no live edit is aimed at a ${String(patch.target_kind)}`, "unknown_target", { target_kind: patch.target_kind })
      }
    }
    return null
  }

  /** An edit to the place gives the session a venue of the user's own for a platform's venue, as the gateway does. */
  private editVenueOf(session: SessionRecord, patches: readonly LiveEditPatchJson[]): void {
    if (session.venueEdits === 0) {
      const first = this.venueStored(this.library.venue.venue_id, this.library.venue.version)
      if (first?.platform === true && session.venue.venue_id === first.venue.venue_id) {
        session.venue = { ...session.venue, venue_id: `${session.venue.venue_id}--copy${String(this.sessionsOpened).padStart(2, "0")}` }
      }
    }
    session.venueEdits += 1
    let obstacles = [...session.venue.obstacles]
    let routes = [...session.venue.routes]
    for (const patch of patches) {
      if (patch.target_kind === "obstacle") {
        if (patch.op === "add" && isRecord(patch.value)) {
          obstacles = [...obstacles, patch.value as unknown as VenueObstacleJson]
        } else if (patch.op === "remove") {
          obstacles = obstacles.filter((obstacle) => obstacle.obstacle_id !== patch.target_id)
        } else {
          obstacles = obstacles.map((obstacle) => (obstacle.obstacle_id === patch.target_id ? obstacleWith(obstacle, patch) : obstacle))
        }
      } else if (patch.target_kind === "route") {
        if (patch.op === "add" && isRecord(patch.value)) {
          routes = [...routes, patch.value as unknown as VenueRouteJson]
        } else if (patch.op === "remove") {
          routes = routes.filter((route) => route.route_id !== patch.target_id)
        } else {
          routes = routes.map((route) => (route.route_id === patch.target_id ? ({ ...route, [patch.field]: patch.value } as VenueRouteJson) : route))
        }
      }
    }
    const version = `1.0.${session.venueEdits}`
    session.venue = { ...session.venue, version, obstacles, routes }
    this.storedVenues.set(`${session.venue.venue_id}@${version}`, { venue: session.venue, sha256: "c".repeat(64), platform: false })
    session.venueRef = { venue_id: session.venue.venue_id, version, sha256: "c".repeat(64) }
  }

  // -- coverage, comparison, recommendation and files -------------------------------------------------

  /** Which scene a coverage field is computed for: a session's by `?session_id=`, else a scene by `?bundle_id=` or the library's first. */
  private sceneFor(request: FakeRequest): SceneStand | FakeAnswer {
    const query = queryOf(request)
    const sessionId = query.get("session_id")
    if (sessionId !== null) {
      const session = this.sessions.get(sessionId)
      if (session === undefined) {
        return notFound("twin session")
      }
      if (bodyOf(request)["venue_id"] !== session.venue.venue_id) {
        return notFound("twin session in this venue")
      }
      // The venue is the version of the scene the request names, and the scene is the session's as it
      // stands: one that has taken an edit is another scene, as it is on the gateway.
      return { venueId: session.venue.venue_id, venueVersion: session.venue.version, stands: `session ${String(session.latestEditSeq)}` }
    }
    const bundleId = query.get("bundle_id")
    const scene = bundleId === null ? this.library : this.knownScenes.get(bundleId)
    return scene === undefined ? notFound("scene") : { venueId: scene.venue.venue_id, venueVersion: scene.venue.version, stands: `scene ${bundleId ?? "first"}` }
  }

  private coverage(request: FakeRequest): FakeAnswer {
    const scene = this.sceneFor(request)
    if ("status" in scene) {
      return scene
    }
    if (queryOf(request).get("calibrated") === "true") {
      return this.calibratedCoverage(request, scene)
    }
    const field = this.computedField(request, scene)
    return "status" in field ? field : answer(200, field)
  }

  /**
   * The field as the gateway computes it for one ask, and keeps under its id. The gateway's id
   * for a field is the digest of its values and of its grid, so an ask made again — a retrace, a
   * turn of the calibration's switch — is answered with the same field. The stand-in takes an
   * ask's identity from what the gateway's values stand on: the scene it is asked of, as that
   * stands, and the grid.
   */
  private computedField(request: FakeRequest, scene: SceneStand): CoverageFieldResponseJson | FakeAnswer {
    const grid = bodyOf(request)["grid"]
    const step = isRecord(grid) ? grid["step_m"] : undefined
    if (!isNumber(step) || step <= 0) {
      return invalid("step_m is a number above 0", "grid_unbounded", { step_m: step })
    }
    const points = (Math.floor(40 / step) + 1) * (Math.floor(24 / step) + 1)
    if (points > MAX_GRID_POINTS) {
      return invalid("the grid holds more points than a coverage field holds", "grid_too_large", { points, max_points: MAX_GRID_POINTS })
    }
    const ask = JSON.stringify({ scene: [scene.venueId, scene.venueVersion, scene.stands], grid })
    const kept = this.fieldOfAsk.get(ask)
    const field = kept === undefined ? undefined : this.fields.get(kept)
    if (field !== undefined) {
      return field.field
    }
    // A grid that names no tracer is traced by the best one the host has; one that names Sionna RT
    // is answered by it where it is installed, and by the built-in caster elsewhere.
    const asked: "sionna_rt" | "builtin_ray_caster" = isRecord(grid) && grid["method"] === "sionna_rt" ? "sionna_rt" : "builtin_ray_caster"
    const method = this.options.sionnaInstalled === true ? asked : "builtin_ray_caster"
    // The first field is `coverage-1`, however many the gateway has forgotten since.
    const index = this.fields.size + 1 + this.forgotten
    const computed = coverageFieldFixture(`coverage-${index}`, 0, method)
    const fresh: CoverageFieldResponseJson = { ...computed, venue_id: scene.venueId, venue_version: scene.venueVersion, grid: { ...computed.grid, method: asked } }
    this.keepField(fresh, scene.venueId)
    this.fieldOfAsk.set(ask, fresh.field_id)
    return fresh
  }

  /** Keeps a field under its id as the gateway does, forgetting the oldest beyond the bound, with the asks that named it. */
  private keepField(field: CoverageFieldResponseJson, venueId: string): void {
    this.fields.set(field.field_id, { field, venueId })
    while (this.fields.size > KEPT_FIELDS) {
      const oldest = this.fields.keys().next().value
      if (oldest === undefined) {
        break
      }
      this.fields.delete(oldest)
      for (const [ask, id] of this.fieldOfAsk) {
        if (id === oldest) {
          this.fieldOfAsk.delete(ask)
        }
      }
      this.forgotten += 1
    }
  }

  /**
   * A field asked for calibrated: the field as computed with the Calibration against the venue's
   * walks applied, kept under the computed field's id as the gateway names it. A venue with no
   * walk is refused.
   */
  private calibratedCoverage(request: FakeRequest, scene: SceneStand): FakeAnswer {
    const { venueId } = scene
    const stored = this.venueStored(venueId, scene.venueVersion)
    if (stored === undefined || !stored.venue.precomputed_fields.some((field) => field.kind === "measured_walk")) {
      return invalid("the venue is not calibrated: it ships no measured walk", "venue_not_calibrated", { venue_id: venueId, cause: "no_measurement" })
    }
    const plain = this.computedField(request, scene)
    if ("status" in plain) {
      return plain
    }
    const computed = coverageFieldFixture(`${plain.field_id}-calibrated`, 3.2, "builtin_ray_caster")
    const field: CoverageFieldResponseJson = { ...computed, venue_id: venueId, venue_version: scene.venueVersion, source: "measured_calibrated", confidence_level: "hybrid_calibrated" }
    this.keepField(field, venueId)
    return answer(200, field)
  }

  /** The Calibration of a field against every walk its venue ships; a venue that ships no walk is answered as not calibrated. */
  private calibration(request: FakeRequest): FakeAnswer {
    const body = bodyOf(request)
    const venueId = typeof body["venue_id"] === "string" ? body["venue_id"] : ""
    const stored = typeof body["venue_version"] === "string" ? this.venueStored(venueId, body["venue_version"]) : undefined
    if (stored === undefined) {
      return notFound("venue")
    }
    const fieldId = String(body["field_id"])
    const walks = stored.venue.precomputed_fields.filter((field) => field.kind === "measured_walk")
    if (walks.length === 0) {
      return answer(200, {
        venue_id: venueId,
        venue_version: stored.venue.version,
        field_id: fieldId,
        calibrated: false,
        reason: "no_measurement",
        walk_count: 0,
        measurement_kind: null,
        field_origin: { kind: "geometry", computed_by: "builtin_ray_caster", asked_of: null, is_estimate: true, note: "" },
        measurement_origin: null,
        fit: null,
      } satisfies CoverageCalibrationJson)
    }
    // As the gateway does: the readings are recorded only when every walk was, and otherwise are synthetic reference data.
    const of = { venue_id: venueId, venue_version: stored.venue.version }
    return answer(
      200,
      walks.every((walk) => walk.method === "")
        ? calibrationFixture(fieldId, { ...of, measurement_kind: "recorded", measurement_origin: { kind: "collected_data", computed_by: "measurement", asked_of: null, is_estimate: false, note: "" } })
        : calibrationFixture(fieldId, { ...of, measurement_kind: "synthetic_reference" }),
    )
  }

  private kept(fieldId: unknown): FieldRecord | FakeAnswer {
    return typeof fieldId === "string" ? (this.fields.get(fieldId) ?? notFound("coverage field")) : notFound("coverage field")
  }

  private delta(request: FakeRequest): FakeAnswer {
    const current = this.kept(bodyOf(request)["current_field_id"])
    if ("status" in current) {
      return current
    }
    const baseline = this.kept(bodyOf(request)["baseline_field_id"])
    if ("status" in baseline) {
      return baseline
    }
    return answer(200, {
      baseline_field_id: baseline.field.field_id,
      field_id: current.field.field_id,
      grid: current.field.grid,
      delta_db: Array.from({ length: 25 }, () => Array.from({ length: 41 }, () => 2.5)),
      mean_delta_db: 2.5,
      min_delta_db: 2.5,
      max_delta_db: 2.5,
      confidence_level: "model_assumption",
    })
  }

  /** A field fitted to a measured walk the venue ships: the field is one computed here or one the venue ships. */
  private fit(request: FakeRequest): FakeAnswer {
    const body = bodyOf(request)
    const stored = typeof body["venue_id"] === "string" ? this.venueStored(body["venue_id"], String(body["asset_version"])) : undefined
    if (stored === undefined) {
      return notFound("venue")
    }
    const fields = stored.venue.precomputed_fields
    const computed = typeof body["field_id"] === "string" && this.fields.has(body["field_id"])
    const shipped = fields.some((field) => field.field_id === body["field_id"] && field.kind === "ray_field")
    if (!computed && !shipped) {
      return notFound("coverage field")
    }
    if (!fields.some((field) => field.field_id === body["asset_id"] && field.kind === "measured_walk")) {
      return notFound("measured walk")
    }
    return answer(200, biasFitFixture(String(body["field_id"]), String(body["asset_id"])))
  }

  private compare(request: FakeRequest): FakeAnswer {
    const ids = bodyOf(request)["run_ids"]
    if (!Array.isArray(ids) || ids.length === 0 || ids.some((runId) => typeof runId !== "string" || !this.runs.has(runId))) {
      return notFound("run of the comparison")
    }
    return answer(200, comparisonFixture(ids as string[]))
  }

  /** Which stations to leave on: a locked station is never offered to be switched off. */
  private recommend(request: FakeRequest): FakeAnswer {
    const body = bodyOf(request)
    const session = typeof body["session_id"] === "string" ? this.sessions.get(body["session_id"]) : undefined
    if (session === undefined) {
      return notFound("twin session")
    }
    const candidates = Array.isArray(body["candidate_station_ids"]) ? body["candidate_station_ids"].map(String) : []
    const namedLocked = candidates.filter((nodeId) => session.venue.site_boundary.locked_node_ids.includes(nodeId))
    if (namedLocked.length > 0) {
      return lockedRefusal(session.venue, namedLocked.map((nodeId) => `node ${nodeId}`).join("; "))
    }
    const tables = session.bundle.scenario as unknown as ScenarioTables
    const stations = Object.keys(tables.nodes).filter((nodeId) =>
      ["gateway", "relay"].includes(tables.node_profiles[tables.nodes[nodeId]?.profile_id ?? ""]?.role ?? ""),
    )
    if (candidates.some((nodeId) => !stations.includes(nodeId))) {
      return invalid("the scene has a base station among the candidates that it does not hold", "unknown_station", { unknown_station_ids: candidates })
    }
    return answer(200, recommendationFixture())
  }

  private upload(request: FakeRequest): FakeAnswer {
    const filename = queryOf(request).get("filename") ?? "model.glb"
    const data = request.body instanceof Uint8Array ? request.body : new Uint8Array()
    const problem = gltfProblem(data, filename)
    return problem ?? answer(201, { uri: `objects/gltf/ab/${filename}`, sha256: digestOf(data), size_bytes: data.byteLength })
  }

  private playback(runId: string, tier: string, search: string): FakeAnswer {
    const meta = workbenchMeta(runId)
    if (tier === "meta") {
      return answer(200, meta)
    }
    if (tier === "detail") {
      return answer(200, { run_id: runId, window_idx: 0, node_id: "dog-01", prb_allocations: [], packets: [] })
    }
    const query = new URLSearchParams(search.replace(/^\?/, ""))
    const fromIdx = Number(query.get("from_idx"))
    const limit = Number(query.get("limit"))
    const count = Math.max(0, Math.min(limit, meta.frame_count - fromIdx))
    return answer(200, {
      run_id: runId,
      from_idx: fromIdx,
      limit,
      total_frames: meta.frame_count,
      frames: Array.from({ length: count }, (_, index) => workbenchFrame("", fromIdx + index)),
      next_from_idx: fromIdx + count < meta.frame_count ? fromIdx + count : null,
    })
  }
}

/** The tables of a scenario that a live edit names, read without guards: the scene was held to the contract first. */
interface ScenarioTables {
  readonly nodes: Record<string, { profile_id: string }>
  readonly node_profiles: Record<string, { role: string; interfaces: { interface_id: string; antenna: { type: string }; protocol_stack: { type: string } }[] }>
  readonly traffic_flows: Record<string, { model: { params: unknown } }>
  readonly jammers: Record<string, { node_id: string; start_s: number; stop_s: number | null }>
}

/** A place with nothing locked and nothing else, to hold one body or one route against the contract alone. */
const NEUTRAL_VENUE: TwinVenueJson = workbenchVenueFixture({
  site_boundary: { has_live_site: false, locked_node_ids: [], locked_obstacle_ids: [], boundary_statement: "", factory_default_snapshot_sha256: null },
  obstacles: [],
  routes: [],
})

/** A body with one of its fields set by an edit, as the gateway writes it. */
function obstacleWith(obstacle: VenueObstacleJson, patch: LiveEditPatchJson): VenueObstacleJson {
  if (patch.field === "height_m") {
    return { ...obstacle, size_m: [obstacle.size_m[0], obstacle.size_m[1], Number(patch.value)] }
  }
  if (patch.field === "position_m" || patch.field === "size_m") {
    return { ...obstacle, [patch.field]: patch.value }
  }
  return { ...obstacle, [patch.field]: patch.value }
}

/** Watches for rejections nothing awaited. The test browser announces them only through the JavaScript runtime. */
export function watchUnhandledRejections(): { readonly count: () => number; readonly stop: () => void } {
  const seen: unknown[] = []
  const runtime = (globalThis as unknown as { process?: { on(event: string, listener: (reason: unknown) => void): void; off(event: string, listener: (reason: unknown) => void): void } }).process
  const onRuntime = (reason: unknown): void => {
    seen.push(reason)
  }
  const onWindow = (event: PromiseRejectionEvent): void => {
    seen.push(event.reason)
  }
  runtime?.on("unhandledRejection", onRuntime)
  window.addEventListener("unhandledrejection", onWindow)
  return {
    count: () => seen.length,
    stop: () => {
      runtime?.off("unhandledRejection", onRuntime)
      window.removeEventListener("unhandledrejection", onWindow)
    },
  }
}

/** Lets a rejection nothing awaited reach the runtime that announces it. */
export async function letRejectionsSurface(): Promise<void> {
  for (let turn = 0; turn < 4; turn += 1) {
    await new Promise<void>((resolve) => {
      window.setTimeout(resolve, 0)
    })
  }
}

/** A stand-in gateway for the workbench's tests: the scene library, the small laboratory, and the routes its sessions use. */
export function serveWorkbenchGateway(options: StandInOptions = {}): WorkbenchStandIn {
  return new WorkbenchStandIn(new FakeGateway(), options)
}
