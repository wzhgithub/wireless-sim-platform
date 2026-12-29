/**
 * Fixtures of the Twin Workspace's own tests: scenes and gateway answers shaped as the platform's
 * builders and routes make them, for the opening view of a place (the preview of a script, the
 * default run, the policy a scene advertises and the monitor dock).
 *
 * The walking campus's scene is rebuilt here as `presets_examples/venues/campus_walk.py` writes
 * it: a station that grants the uplink by a named order, a pedestrian on a route of the place, and
 * a terminal that stands still.
 */

import { vi } from "vitest"
import type { FakeGateway } from "../../testing/fakeGateway"
import { DIGESTS, playbackFramesPageFixture, playbackMetaFixture, twinRunManifestFixture, venueFixture } from "../api/twinFixtures"
import { fakeWebGLContext } from "../constellation/webglStandIn"
import type { TwinSceneBundleJson, TwinVenueJson, TwinVenueResponseJson } from "../api/types"
import { workbenchBundleFixture } from "../workbench/workbenchFixtures"
import type { TwinJobJson } from "../workbench/workbenchApi"

/** The granted uplink, as the engine names it. */
export const UL_GRANT_MAC = "mac.ul_grant.v1"

/** The walking campus, as its venue ships it: one route the pedestrian walks, closed. */
export const WALK_VENUE_ID = "campus-walk"
export const WALK_STATION = "cw-base-station"
export const WALK_PEDESTRIAN = "pedestrian-a"
export const WALK_FIXED = "fixed-terminal-b"
export const WALK_ROUTE_ID = "pedestrian-a-walk"

/** Where the pedestrian's walk goes: a closed loop of 40 m round a block, from its south-west corner: north, east, south, west. */
const WALK_WAYPOINTS: readonly (readonly [number, number, number])[] = [
  [-40, -80, 1.5],
  [-40, -70, 1.5],
  [-30, -70, 1.5],
  [-30, -80, 1.5],
]

/** The place of the walking campus, with the one route its pedestrian walks. */
export function walkVenueFixture(overrides: Partial<TwinVenueJson> = {}): TwinVenueJson {
  return {
    ...venueFixture(),
    venue_id: WALK_VENUE_ID,
    name: "步行园区",
    kind: "campus_3d",
    bounds_m: [-60, -20, -100, -60, 0, 20],
    routes: [{ route_id: WALK_ROUTE_ID, name: "行人 A 的步行路线", waypoints_m: WALK_WAYPOINTS, closed_loop: true, default_speed_mps: 1.6 }],
    site_boundary: { has_live_site: false, locked_node_ids: [], locked_obstacle_ids: [], boundary_statement: "", factory_default_snapshot_sha256: null },
    ...overrides,
  }
}

/** One radio interface as a scenario document writes it. */
function radioOf(mac: string, macParams: Readonly<Record<string, unknown>>): Record<string, unknown> {
  return {
    interface_id: "rf0",
    band_center_hz: 3_500_000_000,
    bandwidth_hz: 20_000_000,
    tx_power_dbm: 20,
    antenna: { type: "ant.isotropic.v1", version: "1.0.0", params: {} },
    protocol_stack: { type: mac, version: "1.0.0", params: { ...macParams } },
  }
}

/** The fixed turns every interface of the shipped scenes takes. */
const TURNS = radioOf("mac.tdma.v1", { frame_duration_s: 0.05, slots_per_frame: 16 })

/** A node as a scenario document writes it. */
function nodeOf(nodeId: string, profileId: string, position: readonly [number, number, number], metadata: Readonly<Record<string, unknown>>): Record<string, unknown> {
  return { node_id: nodeId, profile_id: profileId, subnet_ids: ["walk-air"], position_m: position, metadata: { ...metadata } }
}

/**
 * The walking campus's scene, as its builder writes it. Where `scheduler` names one, the station
 * mounts the granted uplink and grants by that order and the terminals wait for its grants; where
 * it is null, every interface takes the fixed turns of the shipped scene. The pedestrian walks the
 * place's route at the speed the builder writes in the node's own metadata.
 */
export function walkBundleFixture(options: { readonly scheduler?: "rr" | "pf" | null } = {}): TwinSceneBundleJson {
  const scheduler = options.scheduler ?? null
  const granted = scheduler !== null
  const stationRadio = granted ? radioOf(UL_GRANT_MAC, { scheduler, total_prbs: 50, slot_duration_s: 0.001 }) : TURNS
  const terminalRadio = granted ? radioOf(UL_GRANT_MAC, {}) : TURNS
  const suffix = granted ? `-granted-${scheduler}` : ""
  const base = workbenchBundleFixture()
  return {
    ...base,
    bundle_id: `campus-walk-scene${suffix}`,
    name: `步行园区${granted ? `：基站调度上行（${scheduler === "rr" ? "等权轮询" : "比例公平"}）` : ""}`,
    venue: { venue_id: WALK_VENUE_ID, version: "1.0.0", sha256: DIGESTS.buildPlan },
    timeline_actions: [],
    scenario: {
      ...base.scenario,
      scenario_id: `campus-walk${suffix}`,
      duration_s: 20,
      node_profiles: {
        [WALK_STATION]: { profile_id: WALK_STATION, role: "gateway", mobility: { type: "mob.static.v1", version: "1.0.0", params: {} }, interfaces: [stationRadio] },
        [WALK_PEDESTRIAN]: {
          profile_id: WALK_PEDESTRIAN,
          role: "terminal",
          mobility: { type: "mob.waypoints.v1", version: "1.0.0", params: { waypoints_m: [[0, 0, 0], [10, 0, 0]], speed_mps: 1.6, closed_loop: true } },
          interfaces: [terminalRadio],
        },
        [WALK_FIXED]: { profile_id: WALK_FIXED, role: "terminal", mobility: { type: "mob.static.v1", version: "1.0.0", params: {} }, interfaces: [terminalRadio] },
      },
      nodes: {
        [WALK_STATION]: nodeOf(WALK_STATION, WALK_STATION, [0, 15, 0], { terminal_type: "base_station" }),
        [WALK_PEDESTRIAN]: nodeOf(WALK_PEDESTRIAN, WALK_PEDESTRIAN, WALK_WAYPOINTS[0] ?? [0, 0, 0], { terminal_type: "pedestrian", route_id: WALK_ROUTE_ID, speed_mps: "1.6" }),
        [WALK_FIXED]: nodeOf(WALK_FIXED, WALK_FIXED, [-48, 1.5, 45], { terminal_type: "fixed" }),
      },
      logical_links: Object.fromEntries(
        [WALK_PEDESTRIAN, WALK_FIXED].map((terminal) => [
          `${terminal}-${WALK_STATION}`,
          { link_id: `${terminal}-${WALK_STATION}`, src_node_id: terminal, src_interface_id: "rf0", dst_node_id: WALK_STATION, dst_interface_id: "rf0", link_role: "access" },
        ]),
      ),
    } as unknown as TwinSceneBundleJson["scenario"],
  }
}

/** The digest the gateway stores the walking campus's scene under. */
export const WALK_SCENE_DIGEST = "f".repeat(64)

/** A scene as `GET /api/v1/twin/scenes/{bundle_id}` answers it. */
export function sceneResponseOf(bundle: TwinSceneBundleJson): { readonly bundle: TwinSceneBundleJson; readonly sha256: string; readonly owner_user_id: string | null; readonly created_at: string } {
  return { bundle, sha256: WALK_SCENE_DIGEST, owner_user_id: null, created_at: "2026-12-29T08:00:00Z" }
}

/** A place as `GET /api/v1/twin/venues/{venue_id}/versions/{version}` answers it. */
export function venueResponseOf(venue: TwinVenueJson): TwinVenueResponseJson {
  return { venue, sha256: "e".repeat(64), owner_user_id: null, created_at: "2026-12-29T08:00:00Z" }
}

/** A place as `GET /api/v1/twin/venues` lists it. */
export function venueSummaryOf(venue: TwinVenueJson, ownerUserId: string | null = null): { readonly venue_id: string; readonly version: string; readonly name: string; readonly kind: TwinVenueJson["kind"]; readonly sha256: string; readonly owner_user_id: string | null; readonly created_at: string } {
  return { venue_id: venue.venue_id, version: venue.version, name: venue.name, kind: venue.kind, sha256: "d".repeat(64), owner_user_id: ownerUserId, created_at: "2026-12-29T08:00:00Z" }
}

/** A scene as `GET /api/v1/twin/scenes` lists it. */
export function sceneSummaryOf(bundle: TwinSceneBundleJson): { readonly bundle_id: string; readonly name: string; readonly venue_id: string; readonly venue_version: string; readonly sha256: string; readonly owner_user_id: string | null; readonly created_at: string } {
  return { bundle_id: bundle.bundle_id, name: bundle.name, venue_id: bundle.venue.venue_id, venue_version: bundle.venue.version, sha256: WALK_SCENE_DIGEST, owner_user_id: null, created_at: "2026-12-29T08:00:00Z" }
}

/** The bundle of a session's request, as far as the stand-in reads it: the station's first interface and the order its MAC runs by. */
interface AskedBundle {
  readonly scenario?: {
    readonly node_profiles?: Record<string, { readonly interfaces?: { readonly protocol_stack?: { readonly params?: { readonly scheduler?: unknown } } }[] }>
  }
}

/** The scheduler the scene a session is opened on runs its station by, as the request's bundle names it. */
function schedulerAskedOf(request: { readonly body: unknown }): string {
  const asked = request.body as { readonly bundle?: AskedBundle } | undefined
  const scheduler = asked?.bundle?.scenario?.node_profiles?.[WALK_STATION]?.interfaces?.[0]?.protocol_stack?.params?.scheduler
  return typeof scheduler === "string" ? scheduler : "turns"
}

/** The id of the twin session the stand-in opens on a scene that runs `scheduler`. */
const sessionIdOf = (scheduler: string): string => `sess-default-${scheduler}`
/** The id of the job that computes it. */
const jobIdOf = (scheduler: string): string => `job-default-${scheduler}`
/** The id of the run the job makes. */
export const runIdOf = (scheduler: string): string => `run-default-${scheduler}`
/** The id of the run made of the scene as it was shipped, under round robin. */
export const DEFAULT_RUN_ID = runIdOf("rr")
/** The ids the first tests name, for a scene under round robin. */
export const SESSION_ID = sessionIdOf("rr")
export const JOB_ID = jobIdOf("rr")

/** How the job of a default run stands: still going, or ended one way or the other. */
export type JobStanding = "pending" | "running" | "succeeded" | "failed" | "cancelled"

/** The job of a default run, as the gateway's jobs route answers it. */
export function defaultJobFixture(status: TwinJobJson["status"], runId: string = DEFAULT_RUN_ID): TwinJobJson {
  return {
    job_id: jobIdOf("rr"),
    status,
    target_ref_id: runId,
    error_code: status === "failed" ? "ENGINE_UNAVAILABLE" : null,
    result: status === "succeeded" ? { run_id: runId } : {},
  }
}

/** How many stations and terminals the default run's cast holds, as the walking campus's script sets them out. */
const RUN_SHAPE = { stationCount: 1, terminalCount: 2, durationS: 20 } as const

/** The playback fixtures name their nodes `gnb-01`, `ue-001` and `ue-002`; the walking campus's run names its own. */
const RENAMED: Readonly<Record<string, string>> = { "gnb-01": WALK_STATION, "ue-001": WALK_PEDESTRIAN, "ue-002": WALK_FIXED }

/** The answer of a playback route with its nodes named as the walking campus's run names them. */
function namedAsTheCampus<T>(answer: T): T {
  return JSON.parse(JSON.stringify(answer).replaceAll(/"gnb-01"|"ue-001"|"ue-002"/g, (quoted) => `"${RENAMED[quoted.slice(1, -1)] ?? quoted}"`)) as T
}

/** Answers everything the opening view asks of the gateway for the walking campus: its place, its scene and the default run of that scene. */
export function serveWalkingCampus(
  gateway: FakeGateway,
  answers: { readonly scene?: TwinSceneBundleJson; readonly venue?: TwinVenueJson; readonly job?: JobStanding; readonly sessionStatus?: number } = {},
): void {
  const venue = answers.venue ?? walkVenueFixture()
  const bundle = answers.scene ?? walkBundleFixture({ scheduler: "rr" })
  gateway.answer("GET", "/api/v1/twin/venues", () => ({ status: 200, body: { venues: [venueSummaryOf(venue)] } }))
  gateway.answer("GET", `/api/v1/twin/venues/${venue.venue_id}/versions/${venue.version}`, () => ({ status: 200, body: venueResponseOf(venue) }))
  gateway.answer("GET", "/api/v1/twin/scenes", () => ({ status: 200, body: { bundles: [sceneSummaryOf(bundle)] } }))
  gateway.answer("GET", `/api/v1/twin/scenes/${bundle.bundle_id}`, () => ({ status: 200, body: sceneResponseOf(bundle) }))
  serveDefaultRun(gateway, answers)
}

/**
 * Answers the three routes a default run goes through — the session opened on the scene, the run
 * asked of it and the job read until it ends — and the playback of the run the job makes. A scene
 * under another scheduler is another run: the stand-in tells them apart by the scheduler the
 * request's bundle names. A job that is to succeed stands `running` when the run is first asked of it.
 */
export function serveDefaultRun(
  gateway: FakeGateway,
  answers: { readonly job?: JobStanding; readonly sessionStatus?: number } = {},
): void {
  const job: JobStanding = answers.job ?? "succeeded"
  gateway.answer("POST", "/api/v1/twin/sessions", (request) => {
    const scheduler = schedulerAskedOf(request)
    return answers.sessionStatus === undefined
      ? {
          status: 201,
          body: {
            session_id: sessionIdOf(scheduler),
            owner_user_id: "usr-researcher",
            engine_backend: "python_ref",
            window_ms: 100,
            venue: { venue_id: WALK_VENUE_ID, version: "1.0.0", sha256: DIGESTS.buildPlan },
            latest_edit_seq: null,
            base_run_id: null,
            created_at: "2026-12-29T08:00:00Z",
            updated_at: "2026-12-29T08:00:00Z",
          },
        }
      : { status: answers.sessionStatus, body: { error_code: answers.sessionStatus === 403 ? "SITE_BOUNDARY_LOCKED" : "ENGINE_UNAVAILABLE", message: "refused", details: {} } }
  })
  for (const scheduler of ["rr", "pf"]) {
    gateway.answer("POST", `/api/v1/twin/sessions/${sessionIdOf(scheduler)}/run`, () => ({ status: 202, body: { ...defaultJobFixture(job === "succeeded" ? "running" : job, runIdOf(scheduler)), job_id: jobIdOf(scheduler) } }))
    gateway.answer("GET", `/api/v1/jobs/${jobIdOf(scheduler)}`, () => ({ status: 200, body: { ...defaultJobFixture(job, runIdOf(scheduler)), job_id: jobIdOf(scheduler) } }))
    serveRun(gateway, runIdOf(scheduler))
  }
}

/** Answers a run's manifest and its playback: its shape and every page of its windows. */
export function serveRun(gateway: FakeGateway, runId: string): void {
  gateway.answer("GET", `/api/v1/runs/${runId}`, () => ({ status: 200, body: { manifest: twinRunManifestFixture({ run_id: runId, venue_ref: `${WALK_VENUE_ID}@1.0.0` }) } }))
  gateway.answer("GET", `/api/v1/twin/runs/${runId}/playback/meta`, () => ({ status: 200, body: namedAsTheCampus({ ...playbackMetaFixture(RUN_SHAPE), run_id: runId }) }))
  gateway.answer("GET", `/api/v1/twin/runs/${runId}/playback/frames`, (request) => {
    const url = new URL(request.path, "https://console.local")
    return { status: 200, body: namedAsTheCampus(playbackFramesPageFixture(Number(url.searchParams.get("from_idx")), Number(url.searchParams.get("limit")), RUN_SHAPE)) }
  })
}

/** The paths of the requests the console sent with one method that hold `part`. */
export function requestsTo(gateway: FakeGateway, method: string, part: string): string[] {
  return gateway.requests.filter((request) => request.method === method && request.path.includes(part)).map((request) => request.path)
}

/** Every session the console opened, by the bundle it asked to compute. */
export function sessionsAskedOf(gateway: FakeGateway): string[] {
  return gateway.requests.flatMap((request) => {
    if (request.method !== "POST" || request.path !== "/api/v1/twin/sessions" || typeof request.body !== "object" || request.body === null) {
      return []
    }
    const bundle = (request.body as { readonly bundle?: { readonly bundle_id?: unknown } }).bundle?.bundle_id
    return typeof bundle === "string" ? [bundle] : []
  })
}

/** The scheduler each session the console opened asked the scene's station to run by. */
export const schedulersAskedOf = (gateway: FakeGateway): string[] =>
  gateway.requests.filter((request) => request.method === "POST" && request.path === "/api/v1/twin/sessions").map((request) => schedulerAskedOf(request))

/** How wide and how high the simulated browser says an element is, where a test draws the scene in three dimensions. */
export const STAGE_WIDTH = 800
export const STAGE_HEIGHT = 600

/**
 * A browser that knows WebGL for one test: its classes are defined, each canvas that asks is
 * answered by the stand-in context, and every element is of a known size. The test gives the
 * browser back what it had by calling the answer; it unstubs the globals itself.
 */
export function stubWebGL(): () => void {
  vi.stubGlobal("WebGLRenderingContext", function WebGLRenderingContext() {})
  vi.stubGlobal("WebGL2RenderingContext", function WebGL2RenderingContext() {})
  const browserGetContext = HTMLCanvasElement.prototype.getContext
  const browserRect = Element.prototype.getBoundingClientRect
  const clientWidth = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientWidth")
  const clientHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientHeight")
  Element.prototype.getBoundingClientRect = function getBoundingClientRect(this: Element) {
    return { left: 0, top: 0, right: STAGE_WIDTH, bottom: STAGE_HEIGHT, width: STAGE_WIDTH, height: STAGE_HEIGHT, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
  }
  Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => STAGE_WIDTH })
  Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, get: () => STAGE_HEIGHT })
  HTMLCanvasElement.prototype.getContext = function getContext(this: HTMLCanvasElement, kind: string) {
    return kind === "webgl2" || kind === "webgl" ? fakeWebGLContext({ width: STAGE_WIDTH, height: STAGE_HEIGHT }) : null
  } as unknown as HTMLCanvasElement["getContext"]
  return () => {
    HTMLCanvasElement.prototype.getContext = browserGetContext
    Element.prototype.getBoundingClientRect = browserRect
    for (const [name, described] of [["clientWidth", clientWidth], ["clientHeight", clientHeight]] as const) {
      if (described === undefined) {
        delete (HTMLElement.prototype as unknown as Record<string, unknown>)[name]
      } else {
        Object.defineProperty(HTMLElement.prototype, name, described)
      }
    }
  }
}
