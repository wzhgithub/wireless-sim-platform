import { describe, expect, it } from "vitest"
import type { FakeRequest } from "../../testing/fakeGateway"
import { gltfProblem, serveWorkbenchGateway } from "./workbenchStandIn"
import type { WorkbenchStandIn } from "./workbenchStandIn"
import { BASE_RUN_ID, JAMMER_ID, LIVE_STATION, VIRTUAL_STATION, brokenGlbFixture, minimalGlbFixture } from "./workbenchFixtures"
import { withoutKeys, workbenchBundleFixture, workbenchVenueFixture } from "./workbenchFixtures"

/** One request to the stand-in, as the console's client would send it. */
async function call(standIn: WorkbenchStandIn, method: string, path: string, body?: unknown): Promise<{ status: number; body: Record<string, unknown> }> {
  const response = await standIn.fetch(path, {
    method,
    headers: method === "GET" ? {} : { "Content-Type": "application/json", "X-CSRF-Token": "console" },
    credentials: "include",
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  return { status: response.status, body: (await response.json()) as Record<string, unknown> }
}

const CSRF = { "X-CSRF-Token": "console" }

/** Opens the library's scene in a session and lets its first run finish. */
async function openedSession(standIn: WorkbenchStandIn): Promise<string> {
  const session = await call(standIn, "POST", "/api/v1/twin/sessions", { bundle: standIn.library, engine_backend: "python_ref", window_ms: 100 })
  const id = String(session.body["session_id"])
  const job = await call(standIn, "POST", `/api/v1/twin/sessions/${id}/run`)
  await call(standIn, "GET", `/api/v1/jobs/${String(job.body["job_id"])}`)
  return id
}

const editOf = (seq: number, atS: number, ...delta_patch: Record<string, unknown>[]): Record<string, unknown> => ({
  session_id: "sess-1",
  edit_seq: seq,
  base_run_id: BASE_RUN_ID,
  edit_time_s: atS,
  delta_patch,
  engine_backend: "python_ref",
})

const switchOf = (nodeId: string, on: boolean): Record<string, unknown> => ({ target_kind: "node", target_id: nodeId, field: "enabled", op: "set", value: on })

describe("the stand-in holds the workbench to the gateway's rules for edits", () => {
  it("refuses an edit numbered with one the session has already taken, and cancels nothing by it", async () => {
    const standIn = serveWorkbenchGateway()
    const id = await openedSession(standIn)
    const first = await call(standIn, "POST", `/api/v1/twin/sessions/${id}/recompute`, editOf(1, 0, switchOf(VIRTUAL_STATION, false)))
    expect(first.status).toBe(202)
    const again = await call(standIn, "POST", `/api/v1/twin/sessions/${id}/recompute`, editOf(1, 0, switchOf(VIRTUAL_STATION, true)))
    expect(again.status).toBe(422)
    expect(again.body).toMatchObject({ error_code: "SEMANTIC_VALIDATION_ERROR", details: { reason: "superseded_edit", latest_edit_seq: 1 } })
    // The first edit's recomputation is untouched, and still ends in its run.
    const status = await call(standIn, "GET", `/api/v1/twin/sessions/${id}/recompute/1`)
    expect(status.body).toMatchObject({ status: "succeeded", run_id: "run-edit-1" })
    const never = await call(standIn, "GET", `/api/v1/twin/sessions/${id}/recompute/2`)
    expect(never.status).toBe(404)
  })

  it("cancels the edit a later one supersedes only once the later one has been taken", async () => {
    const standIn = serveWorkbenchGateway({ hold: () => false })
    const id = await openedSession(standIn)
    await call(standIn, "POST", `/api/v1/twin/sessions/${id}/recompute`, editOf(1, 0, switchOf(VIRTUAL_STATION, false)))
    // The second edit breaks a rule: the gateway refuses it before it looks at what it would supersede.
    const refused = await call(standIn, "POST", `/api/v1/twin/sessions/${id}/recompute`, editOf(2, 0, switchOf(LIVE_STATION, false)))
    expect(refused.status).toBe(403)
    expect((await call(standIn, "GET", `/api/v1/twin/sessions/${id}/recompute/1`)).body).toMatchObject({ status: "pending" })
    const taken = await call(standIn, "POST", `/api/v1/twin/sessions/${id}/recompute`, editOf(2, 0, switchOf(VIRTUAL_STATION, true)))
    expect(taken.status).toBe(202)
    expect(taken.body).toMatchObject({ superseded_job_ids: ["job-sess-1-edit-1"] })
    expect((await call(standIn, "GET", `/api/v1/twin/sessions/${id}/recompute/1`)).body).toMatchObject({ status: "cancelled" })
    expect((await call(standIn, "GET", `/api/v1/twin/sessions/${id}`)).body).toMatchObject({ latest_edit_seq: 2 })
  })

  it("refuses values a field cannot take, and an edit that names a run of another session", async () => {
    const standIn = serveWorkbenchGateway()
    const id = await openedSession(standIn)
    const cases: readonly [Record<string, unknown>, string][] = [
      [{ target_kind: "radio_interface", target_id: "rru-5/rf0", field: "bandwidth_hz", op: "set", value: 0 }, "invalid_edit"],
      [{ target_kind: "radio_interface", target_id: "rru-5/rf0", field: "tx_power_dbm", op: "set", value: "loud" }, "invalid_edit"],
      [{ target_kind: "obstacle", target_id: "rack-west", field: "size_m", op: "set", value: [4, 0, 2] }, "invalid_edit"],
      [{ target_kind: "obstacle", target_id: "rack-west", field: "height_m", op: "set", value: 0 }, "invalid_edit"],
      [{ target_kind: "route", target_id: "dog-01-patrol", field: "waypoints_m", op: "set", value: [[0, 0, 0]] }, "invalid_edit"],
      [{ target_kind: "route", target_id: "dog-01-patrol", field: "default_speed_mps", op: "set", value: 0 }, "invalid_edit"],
      [{ target_kind: "node", target_id: "no-such-node", field: "enabled", op: "set", value: false }, "unknown_target"],
      [{ target_kind: "traffic_flow", target_id: "dog-01-video", field: "rate_pps", op: "set", value: -5 }, "invalid_edit"],
      [{ target_kind: "jammer", target_id: JAMMER_ID, field: "enabled", op: "set", value: true }, "jammer_not_emitting"],
    ]
    for (const [patch, reason] of cases) {
      const answer = await call(standIn, "POST", `/api/v1/twin/sessions/${id}/recompute`, editOf(1, 10, patch))
      expect(answer.status, JSON.stringify(patch)).toBe(400)
      expect(answer.body).toMatchObject({ details: { reason } })
    }
    const otherSession = await call(standIn, "POST", "/api/v1/twin/sessions", { bundle: standIn.library, engine_backend: "python_ref", window_ms: 100 })
    const baseElsewhere = await call(standIn, "POST", `/api/v1/twin/sessions/${String(otherSession.body["session_id"])}/recompute`, {
      ...editOf(1, 10, switchOf(VIRTUAL_STATION, false)),
      session_id: otherSession.body["session_id"],
    })
    expect(baseElsewhere.status).toBe(422)
    expect(baseElsewhere.body).toMatchObject({ details: { reason: "base_run_not_of_session" } })
    const noRun = await call(standIn, "POST", `/api/v1/twin/sessions/${id}/recompute`, { ...editOf(1, 10, switchOf(VIRTUAL_STATION, false)), base_run_id: "no-such-run" })
    expect(noRun.status).toBe(404)
    expect((await call(standIn, "GET", `/api/v1/twin/sessions/${id}`)).body).toMatchObject({ latest_edit_seq: null })
  })

  it("switches a jammer by a live edit only inside the window in which it emits", async () => {
    const standIn = serveWorkbenchGateway()
    const id = await openedSession(standIn)
    const inside = await call(standIn, "POST", `/api/v1/twin/sessions/${id}/recompute`, editOf(1, 15, { target_kind: "jammer", target_id: JAMMER_ID, field: "enabled", op: "set", value: false }))
    expect(inside.status).toBe(202)
    const outside = await call(standIn, "POST", `/api/v1/twin/sessions/${id}/estimate`, editOf(2, 30, { target_kind: "jammer", target_id: JAMMER_ID, field: "enabled", op: "set", value: true }))
    expect(outside.status).toBe(400)
    expect(outside.body).toMatchObject({ details: { reason: "jammer_not_emitting" } })
  })

  it("refuses a scene or a venue that does not read as the contracts write them", async () => {
    const standIn = serveWorkbenchGateway()
    const withoutScript = withoutKeys(workbenchBundleFixture(), "timeline_actions")
    const scene = await call(standIn, "POST", "/api/v1/twin/sessions", { bundle: withoutScript, engine_backend: "python_ref", window_ms: 100 })
    expect(scene.status).toBe(400)
    // A venue document without its boundary.
    const venue = await call(standIn, "POST", "/api/v1/twin/venues", { venue: withoutKeys(workbenchVenueFixture(), "site_boundary") })
    expect(venue.status).toBe(400)
    expect(venue.body).toMatchObject({ error_code: "SCHEMA_VALIDATION_ERROR", details: { reason: "invalid_venue" } })
    // A version under an id the platform owns is an Administrator's alone to add.
    const platform = await call(standIn, "POST", "/api/v1/twin/venues", { venue: { ...workbenchVenueFixture(), version: "9.9.9" } })
    expect(platform.status).toBe(403)
    expect(platform.body).toMatchObject({ error_code: "FORBIDDEN", details: { reason: "platform_venue" } })
  })
})

describe("what the gateway makes of an appearance model", () => {
  it("takes a well-formed glTF 2.0 binary container and a glTF 2.0 document", () => {
    expect(gltfProblem(minimalGlbFixture(), "hall.glb")).toBeNull()
    const document = new TextEncoder().encode(JSON.stringify({ asset: { version: "2.0" } }))
    expect(gltfProblem(document, "hall.gltf")).toBeNull()
    expect(gltfProblem(document, "hall.glb")).not.toBeNull()
  })

  it("refuses a container whose header, lengths, first chunk or document is not what glTF 2.0 says", () => {
    for (const fault of ["magic", "version", "length", "chunk", "short", "json"] as const) {
      const answer = gltfProblem(brokenGlbFixture(fault), "hall.glb")
      expect(answer, fault).not.toBeNull()
      expect(answer?.status, fault).toBe(400)
    }
    expect(gltfProblem(new Uint8Array(8), "hall.glb")).not.toBeNull()
    expect(gltfProblem(minimalGlbFixture(), "hall.obj")).not.toBeNull()
  })

  it("stores a well-formed model by a digest of its bytes, and refuses a corrupt one", async () => {
    const standIn = serveWorkbenchGateway()
    const stored = await standIn.gateway.fetch("/api/v1/twin/venues/lab-studio/gltf?filename=hall.glb", { method: "POST", headers: CSRF, credentials: "include", body: minimalGlbFixture() })
    expect(stored.status).toBe(201)
    const body = (await stored.json()) as { sha256: string; size_bytes: number }
    expect(body.sha256).toMatch(/^[0-9a-f]{64}$/)
    expect(body.size_bytes).toBe(minimalGlbFixture().byteLength)
    const corrupt = await standIn.gateway.fetch("/api/v1/twin/venues/lab-studio/gltf?filename=hall.glb", { method: "POST", headers: CSRF, credentials: "include", body: brokenGlbFixture("length") })
    expect(corrupt.status).toBe(400)
    const sent = standIn.gateway.requests.filter((request: FakeRequest) => request.path.includes("/gltf"))
    expect(sent.map((request) => request.status)).toEqual([201, 400])
  })
})

describe("what the stand-in keeps", () => {
  it("numbers the sessions it opens, and gives each its own edits and venue copies", async () => {
    const standIn = serveWorkbenchGateway()
    const first = await openedSession(standIn)
    const second = await openedSession(standIn)
    expect([first, second]).toEqual(["sess-1", "sess-2"])
    await call(standIn, "POST", `/api/v1/twin/sessions/${first}/recompute`, editOf(1, 0, { target_kind: "obstacle", target_id: "wall", field: "", op: "add", value: { obstacle_id: "wall", name: "wall", shape: "box", position_m: [2, 2, 1], size_m: [1, 1, 2], rotation_deg: [0, 0, 0], footprint_m: null, material: "concrete", attenuation_db: 12, editable: true, site_locked: false } }))
    expect((await call(standIn, "GET", `/api/v1/twin/sessions/${first}`)).body).toMatchObject({ venue: { venue_id: "lab-studio--copy02", version: "1.0.1" } })
    expect((await call(standIn, "GET", `/api/v1/twin/sessions/${second}`)).body).toMatchObject({ venue: { venue_id: "lab-studio", version: "1.0.0" }, latest_edit_seq: null })
    const misplaced = await call(standIn, "POST", "/api/v1/twin/coverage?session_id=sess-1", { venue_id: "lab-studio", grid: { bounds_m: [0, 40, 0, 24], step_m: 1, height_m: 1.5, method: "builtin_ray_caster" } })
    expect(misplaced.status).toBe(404)
  })

  it("answers a field asked for again, as the scene and the grid stand, with the same field under the same id, as the gateway does", async () => {
    const standIn = serveWorkbenchGateway({ labFields: true })
    const id = await openedSession(standIn)
    const grid = { bounds_m: [0, 40, 0, 24], step_m: 1, height_m: 1.5 }
    const first = await call(standIn, "POST", `/api/v1/twin/coverage?session_id=${id}`, { venue_id: "lab-studio", grid })
    // The gateway's id for a field is the digest of its values and of its grid, so a field asked
    // for a second time — a retrace, a turn of the calibration's switch — is the same field.
    const again = await call(standIn, "POST", `/api/v1/twin/coverage?session_id=${id}`, { venue_id: "lab-studio", grid })
    expect(again.body).toEqual(first.body)
    // The field with its Calibration applied is kept under the plain field's id, as the gateway names it.
    const calibrated = await call(standIn, "POST", `/api/v1/twin/coverage?session_id=${id}&calibrated=true`, { venue_id: "lab-studio", grid })
    expect(calibrated.body["field_id"]).toBe(`${String(first.body["field_id"])}-calibrated`)
    expect(calibrated.body).toMatchObject({ source: "measured_calibrated", confidence_level: "hybrid_calibrated" })
    // A field at another height is another field, and a scene that has taken an edit is another scene.
    const higher = await call(standIn, "POST", `/api/v1/twin/coverage?session_id=${id}`, { venue_id: "lab-studio", grid: { ...grid, height_m: 3 } })
    expect(higher.body["field_id"]).not.toBe(first.body["field_id"])
    await call(standIn, "POST", `/api/v1/twin/sessions/${id}/recompute`, editOf(1, 0, switchOf(VIRTUAL_STATION, false)))
    const edited = await call(standIn, "POST", `/api/v1/twin/coverage?session_id=${id}`, { venue_id: "lab-studio", grid })
    expect(edited.body["field_id"]).not.toBe(first.body["field_id"])
  })

  it("forgets a coverage field no delta or fit may name once it has kept thirty-two others", async () => {
    const standIn = serveWorkbenchGateway()
    const gridAt = (height: number) => ({ bounds_m: [0, 40, 0, 24], step_m: 1, height_m: height, method: "builtin_ray_caster" })
    const ask = (height: number): Promise<{ status: number; body: Record<string, unknown> }> =>
      call(standIn, "POST", "/api/v1/twin/coverage?bundle_id=lab-workbench", { venue_id: "lab-studio", grid: gridAt(height) })
    // Each height is another field: the gateway keeps one id for one field, so the same ask never crowds another out.
    const first = await ask(1.5)
    for (let index = 0; index < 32; index += 1) {
      await ask(2 + index)
    }
    const fresh = await ask(40)
    expect(first.body["field_id"]).toBe("coverage-1")
    expect(fresh.body["field_id"]).toBe("coverage-34")
    const forgotten = await call(standIn, "POST", "/api/v1/twin/coverage/delta", { current_field_id: fresh.body["field_id"], baseline_field_id: first.body["field_id"] })
    expect(forgotten.status).toBe(404)
    const kept = await call(standIn, "POST", "/api/v1/twin/coverage/delta", { current_field_id: fresh.body["field_id"], baseline_field_id: "coverage-3" })
    expect(kept.status).toBe(200)
  })

  it("refuses a comparison or a recommendation that names what it does not hold", async () => {
    const standIn = serveWorkbenchGateway()
    await openedSession(standIn)
    expect((await call(standIn, "POST", "/api/v1/twin/compare", { run_ids: ["run-edit-1"] })).status).toBe(404)
    expect((await call(standIn, "POST", "/api/v1/twin/compare", { run_ids: [BASE_RUN_ID] })).status).toBe(200)
    const locked = await call(standIn, "POST", "/api/v1/twin/recommend-stations", { session_id: "sess-1", candidate_station_ids: [LIVE_STATION] })
    expect(locked.status).toBe(403)
    expect(locked.body).toMatchObject({ error_code: "SITE_BOUNDARY_LOCKED" })
    const unknown = await call(standIn, "POST", "/api/v1/twin/recommend-stations", { session_id: "sess-1", candidate_station_ids: ["dog-01"] })
    expect(unknown.status).toBe(400)
  })

  it("holds a request back until the test lets its answer go", async () => {
    const standIn = serveWorkbenchGateway()
    const id = await openedSession(standIn)
    const release = standIn.defer({ method: "POST", path: `/api/v1/twin/sessions/${id}/estimate`, times: 1 })
    let answered = false
    const estimate = call(standIn, "POST", `/api/v1/twin/sessions/${id}/estimate`, editOf(1, 0, switchOf(VIRTUAL_STATION, false))).then((result) => {
      answered = true
      return result
    })
    await new Promise<void>((resolve) => {
      setTimeout(resolve, 20)
    })
    expect(answered).toBe(false)
    release()
    expect((await estimate).status).toBe(200)
    const second = await call(standIn, "POST", `/api/v1/twin/sessions/${id}/estimate`, editOf(2, 0, switchOf(VIRTUAL_STATION, false)))
    expect(second.status).toBe(200)
  })
})
