import { describe, expect, it, vi } from "vitest"
import { GatewayError, GatewayUnreachableError, NotSignedInError } from "../../api/gatewayClient"
import type { GatewayClient } from "../../api/gatewayClient"
import { VENUE_ID, VENUE_VERSION } from "../api/twinFixtures"
import type { TimelineActionJson } from "../api/types"
import { scenarioFixture, withoutKeys, workbenchBundleFixture, workbenchVenueFixture } from "./workbenchFixtures"
import type { TwinSceneBundleJson } from "../api/types"
import {
  BIAS_REGRESSION_PATH,
  COVERAGE_CALIBRATION_PATH,
  COMPARE_PATH,
  COVERAGE_DELTA_PATH,
  COVERAGE_PATH,
  RECOMMEND_STATIONS_PATH,
  RUNS_PATH,
  SCENES_PATH,
  SESSIONS_PATH,
  buildWorkbenchCsv,
  compareRuns,
  computeCoverage,
  coverageCalibration,
  coverageDelta,
  estimateEdit,
  fetchRunHistory,
  fitMeasuredBias,
  gltfDownloadPath,
  gltfUploadProblem,
  jobPath,
  newestSceneOf,
  openSession,
  readSceneBundleFile,
  recomputeEdit,
  recomputeStatus,
  recommendStations,
  restoreSite,
  spreadsheetSafe,
  runSession,
  sceneExportDocument,
  sessionPath,
  twinVenueGltfPath,
  uploadVenueGltf,
  venueSavePath,
  workbenchErrorMessage,
} from "./workbenchApi"

function clientAnswering<T>(answer: T): GatewayClient {
  const request = vi.fn().mockResolvedValue(answer)
  return { request } as unknown as GatewayClient
}

function bundleFixture(): TwinSceneBundleJson {
  return {
    bundle_id: "lab-scene",
    name: "实验室巡检",
    description: "",
    venue: { venue_id: VENUE_ID, version: VENUE_VERSION, sha256: "d".repeat(64) },
    scenario: { scenario_id: "lab-studio", base_seed: 7, duration_s: 60 },
    timeline_actions: [],
    binding_map: { raw_to_node_id: {}, raw_to_interface_id: {}, raw_time_origin_iso: "" },
  }
}

describe("the workbench's paths", () => {
  it("name the gateway's twin routes exactly", () => {
    expect(SCENES_PATH).toBe("/api/v1/twin/scenes")
    expect(SESSIONS_PATH).toBe("/api/v1/twin/sessions")
    expect(COVERAGE_PATH).toBe("/api/v1/twin/coverage")
    expect(COVERAGE_DELTA_PATH).toBe("/api/v1/twin/coverage/delta")
    expect(BIAS_REGRESSION_PATH).toBe("/api/v1/twin/coverage/bias-regression")
    expect(COMPARE_PATH).toBe("/api/v1/twin/compare")
    expect(RECOMMEND_STATIONS_PATH).toBe("/api/v1/twin/recommend-stations")
    expect(RUNS_PATH).toBe("/api/v1/runs")
    expect(venueSavePath()).toBe("/api/v1/twin/venues")
    expect(twinVenueGltfPath("lab-studio", "hall.glb")).toBe(
      "/api/v1/twin/venues/lab-studio/gltf?filename=hall.glb",
    )
    expect(gltfDownloadPath("ab12")).toBe("/api/v1/twin/gltf/ab12")
    expect(sessionPath("s 1")).toBe("/api/v1/twin/sessions/s%201")
    expect(sessionPath("s1", "estimate")).toBe("/api/v1/twin/sessions/s1/estimate")
    expect(sessionPath("s1", "recompute", 4)).toBe("/api/v1/twin/sessions/s1/recompute/4")
    expect(sessionPath("s1", "restore-site")).toBe("/api/v1/twin/sessions/s1/restore-site")
    expect(jobPath("job-9")).toBe("/api/v1/jobs/job-9")
  })
})

describe("the workbench's readers", () => {
  it("open a session with the scene, the engine and the window", async () => {
    const body = { bundle: bundleFixture(), engine_backend: "python_ref" as const, window_ms: 100 }
    const client = clientAnswering({ session_id: "s1" })
    await openSession(client, body)
    expect(client.request).toHaveBeenCalledWith("POST", SESSIONS_PATH, body)
  })

  it("queue the session's exact run, and read a job by its id", async () => {
    const client = clientAnswering({ job_id: "job-1", status: "pending" })
    await runSession(client, "s1")
    expect(client.request).toHaveBeenCalledWith("POST", "/api/v1/twin/sessions/s1/run")
  })

  it("estimate an edit without storing it", async () => {
    const edit = {
      session_id: "s1",
      edit_seq: 1,
      base_run_id: "run-0",
      edit_time_s: 3.5,
      delta_patch: [
        { target_kind: "node" as const, target_id: "rru-5", field: "enabled", op: "set" as const, value: false },
      ],
      engine_backend: "python_ref" as const,
    }
    const client = clientAnswering({ is_estimate: true })
    await estimateEdit(client, "s1", edit)
    expect(client.request).toHaveBeenCalledWith("POST", "/api/v1/twin/sessions/s1/estimate", edit)
  })

  it("recompute an edit, and read how one edit's recomputation stands", async () => {
    const edit = {
      session_id: "s1",
      edit_seq: 2,
      base_run_id: "run-0",
      edit_time_s: 1,
      delta_patch: [
        {
          target_kind: "radio_interface" as const,
          target_id: "rru-5/rf0",
          field: "tx_power_dbm",
          op: "set" as const,
          value: 12,
        },
      ],
      engine_backend: "python_ref" as const,
    }
    const client = clientAnswering({ job_id: "job-2" })
    await recomputeEdit(client, "s1", edit)
    expect(client.request).toHaveBeenCalledWith("POST", "/api/v1/twin/sessions/s1/recompute", edit)
    await recomputeStatus(client, "s1", 2)
    expect(client.request).toHaveBeenCalledWith("GET", "/api/v1/twin/sessions/s1/recompute/2")
  })

  it("put the Live Site back", async () => {
    const client = clientAnswering({ changed: false })
    await restoreSite(client, "s1")
    expect(client.request).toHaveBeenCalledWith("POST", "/api/v1/twin/sessions/s1/restore-site")
  })

  it("compute a coverage field for the session's scene", async () => {
    const grid = { bounds_m: [0, 10, 0, 6] as const, step_m: 1, height_m: 1.5, method: "builtin_ray_caster" as const }
    const client = clientAnswering({ field_id: "coverage-1" })
    await computeCoverage(client, { venue_id: "lab-studio", grid }, { sessionId: "s1" })
    expect(client.request).toHaveBeenCalledWith(
      "POST",
      "/api/v1/twin/coverage?session_id=s1",
      { venue_id: "lab-studio", grid },
    )
    await computeCoverage(client, { venue_id: "lab-studio", grid }, { bundleId: "scene-1" })
    expect(client.request).toHaveBeenCalledWith(
      "POST",
      "/api/v1/twin/coverage?bundle_id=scene-1",
      { venue_id: "lab-studio", grid },
    )
  })

  it("take a delta, fit a walk, compare runs, recommend stations and list runs", async () => {
    const client = clientAnswering({})
    await coverageDelta(client, { current_field_id: "f2", baseline_field_id: "f1" })
    expect(client.request).toHaveBeenCalledWith("POST", COVERAGE_DELTA_PATH, {
      current_field_id: "f2",
      baseline_field_id: "f1",
    })
    const fit = {
      venue_id: "lab-studio",
      field_id: "coverage-1",
      asset_id: "walk-test-1",
      asset_version: "1.0.0",
      binding_map: { raw_to_node_id: {}, raw_to_interface_id: {}, raw_time_origin_iso: "" },
    }
    await fitMeasuredBias(client, fit)
    expect(client.request).toHaveBeenCalledWith("POST", BIAS_REGRESSION_PATH, fit)
    await compareRuns(client, { run_ids: ["run-2", "run-1"], baseline_run_id: "run-1" })
    expect(client.request).toHaveBeenCalledWith("POST", COMPARE_PATH, {
      run_ids: ["run-2", "run-1"],
      baseline_run_id: "run-1",
    })
    const ask = { session_id: "s1", candidate_station_ids: ["rru-5"] }
    await recommendStations(client, ask)
    const sent = vi.mocked(client.request).mock.calls.at(-1)?.[2] as Record<string, unknown>
    expect(vi.mocked(client.request).mock.calls.at(-1)?.slice(0, 2)).toEqual(["POST", RECOMMEND_STATIONS_PATH])
    expect(sent).toMatchObject({
      session_id: "s1",
      candidate_station_ids: ["rru-5"],
      min_rsrp_dbm: -100,
      target_coverage_ratio: 0.95,
      min_effective_throughput_mbps: 0,
      max_combinations: 1024,
    })
    await fetchRunHistory(client)
    expect(client.request).toHaveBeenCalledWith("GET", "/api/v1/runs?limit=50")
  })
})

describe("the scene a place is opened with", () => {
  const summary = (bundleId: string, version: string) => ({ bundle_id: bundleId, name: "实验室", venue_id: "lab-studio", venue_version: version, sha256: "a".repeat(64), owner_user_id: null, created_at: "2026-12-25T08:00:00Z" })

  it("is the one that names the place's newest version, and not the one listed first that an earlier build kept under its name", () => {
    // A store seeded before the laboratory's walks were marked holds both scenes; the gateway lists them by id.
    const scenes = [summary("lab-studio-patrol", "1.0.0"), summary("lab-studio-patrol-marked-walks", "1.1.0")]
    expect(newestSceneOf(scenes)?.bundle_id).toBe("lab-studio-patrol-marked-walks")
    // Versions compare as numbers, not as text.
    expect(newestSceneOf([summary("a", "1.10.0"), summary("b", "1.9.0")])?.bundle_id).toBe("a")
    // Of one version, the first listed.
    expect(newestSceneOf([summary("a", "2.0.0"), summary("b", "2.0.0")])?.bundle_id).toBe("a")
    expect(newestSceneOf([])).toBeNull()
  })
})

describe("the calibration of a coverage field", () => {
  it("is asked of the gateway by the venue's id, the venue's version and the field's id", async () => {
    const client = clientAnswering({ calibrated: false })
    await coverageCalibration(client, { venue_id: "lab-studio", venue_version: "1.1.0", field_id: "coverage-1" })
    expect(client.request).toHaveBeenCalledWith("POST", COVERAGE_CALIBRATION_PATH, { venue_id: "lab-studio", venue_version: "1.1.0", field_id: "coverage-1" })
  })

  it("asks a coverage field with its Calibration applied only when asked to", async () => {
    const client = clientAnswering({ field_id: "coverage-1" })
    const body = { venue_id: "lab-studio", grid: { bounds_m: [0, 10, 0, 6] as const, step_m: 1, height_m: 1.5 } }
    await computeCoverage(client, body, { sessionId: "s1" })
    await computeCoverage(client, body, { sessionId: "s1", calibrated: true })
    expect(client.request).toHaveBeenNthCalledWith(1, "POST", "/api/v1/twin/coverage?session_id=s1", body)
    expect(client.request).toHaveBeenNthCalledWith(2, "POST", "/api/v1/twin/coverage?session_id=s1&calibrated=true", body)
  })
})

describe("an appearance model before it is sent", () => {
  const file = (name: string, size = 10): File => new File([new Uint8Array(size)], name)

  it("is taken only as a .gltf or .glb file, in any letter case", () => {
    expect(gltfUploadProblem(file("hall.glb"))).toBeNull()
    expect(gltfUploadProblem(file("hall.GLTFF".replace("FF", "F")))).toBeNull()
    expect(gltfUploadProblem(file("hall.obj"))).toMatch(/glTF/)
    expect(gltfUploadProblem(file("hall.png"))).toMatch(/glTF/)
    expect(gltfUploadProblem(file("hall"))).toMatch(/glTF/)
    expect(gltfUploadProblem(file("hall.glb.txt"))).toMatch(/glTF/)
  })

  it("is refused above the gateway's own limit of 32 MiB, before anything leaves the page", () => {
    expect(gltfUploadProblem(file("hall.glb", 32 * 1024 * 1024 + 1))).toMatch(/32 MiB/)
    expect(gltfUploadProblem(file("hall.glb", 32 * 1024 * 1024))).toBeNull()
  })
})

describe("uploading an appearance model", () => {
  function fetchAnswering(status: number, body: unknown): { readonly fetch: typeof fetch; readonly calls: RequestInit[] } {
    const calls: RequestInit[] = []
    const impl = (async (_input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
      calls.push(init ?? {})
      return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } })
    }) as typeof fetch
    return { fetch: impl, calls }
  }

  it("is sent as the file's bytes, with the console's credentials and CSRF header", async () => {
    const answer = fetchAnswering(201, { uri: "objects/gltf/ab/hall", sha256: "a".repeat(64), size_bytes: 4 })
    const file = new File([new Uint8Array([103, 108, 84, 70])], "hall.glb")
    const stored = await uploadVenueGltf(answer.fetch, "lab-studio", file)
    expect(stored.sha256).toBe("a".repeat(64))
    const [init] = answer.calls
    expect(init?.method).toBe("POST")
    expect(init?.credentials).toBe("include")
    expect((init?.headers as Record<string, string>)["X-CSRF-Token"]).not.toBe("")
    expect((init?.headers as Record<string, string>)["Content-Type"]).toBe("model/gltf-binary")
    expect(init?.body).toBeInstanceOf(Uint8Array)
  })

  it("names a .gltf document as JSON", async () => {
    const answer = fetchAnswering(201, { uri: "objects/gltf/ab/hall", sha256: "a".repeat(64), size_bytes: 4 })
    await uploadVenueGltf(answer.fetch, "lab-studio", new File(["{}"], "hall.gltf"))
    expect((answer.calls[0]?.headers as Record<string, string>)["Content-Type"]).toBe("model/gltf+json")
  })

  it("answers a refusal as the gateway client's typed errors", async () => {
    const refused = fetchAnswering(400, {
      error_code: "SCHEMA_VALIDATION_ERROR",
      message: "not a glTF 2.0 document",
      details: { reason: "unsupported_filename" },
    })
    await expect(
      uploadVenueGltf(refused.fetch, "lab-studio", new File(["x"], "hall.glb")),
    ).rejects.toBeInstanceOf(GatewayError)
    const signedOut = fetchAnswering(401, { error_code: "UNAUTHENTICATED", message: "nobody", details: {} })
    await expect(
      uploadVenueGltf(signedOut.fetch, "lab-studio", new File(["x"], "hall.glb")),
    ).rejects.toBeInstanceOf(NotSignedInError)
    const dead = (async (): Promise<Response> => {
      throw new TypeError("Failed to fetch")
    }) as typeof fetch
    await expect(uploadVenueGltf(dead, "lab-studio", new File(["x"], "hall.glb"))).rejects.toBeInstanceOf(
      GatewayUnreachableError,
    )
  })

  it("refuses a file that is not a glTF asset before any request is made", async () => {
    const answer = fetchAnswering(201, {})
    await expect(uploadVenueGltf(answer.fetch, "lab-studio", new File(["x"], "hall.obj"))).rejects.toThrow(
      /glTF/,
    )
    expect(answer.calls).toHaveLength(0)
  })
})

describe("how the workbench tells a refusal", () => {
  const refusal = (status: number, code: string, reason?: string): GatewayError =>
    new GatewayError(status, code, "the gateway's own words", reason === undefined ? {} : { reason })

  it("says why the Live Site refused, in the console's own words", () => {
    const message = workbenchErrorMessage(refusal(403, "SITE_BOUNDARY_LOCKED"))
    expect(message).toContain("现场")
    expect(message).toContain("只读")
  })

  it("tells an engine that cannot run, a record that is not there and a session that ended", () => {
    expect(workbenchErrorMessage(refusal(503, "ENGINE_UNAVAILABLE", "docker_image_not_found"))).toContain("引擎")
    expect(workbenchErrorMessage(refusal(404, "RESOURCE_NOT_FOUND"))).toContain("没有这条记录")
    expect(workbenchErrorMessage(new NotSignedInError(401, "UNAUTHENTICATED", "x"))).toContain("重新登录")
    expect(workbenchErrorMessage(refusal(422, "SEMANTIC_VALIDATION_ERROR", "superseded_edit"))).toContain("取代")
  })

  it("leaves a refusal it has no words for to the console's own sentence", () => {
    expect(workbenchErrorMessage(refusal(403, "FORBIDDEN", "platform_venue"))).toContain("权限")
    expect(workbenchErrorMessage(new Error("x"))).toBe("页面出了问题，请重试。")
  })
})

describe("a scene file brought in by a person", () => {
  const good = (): string =>
    JSON.stringify(sceneExportDocument(workbenchVenueFixture(), workbenchBundleFixture()))

  it("is read as the venue and the scene it carries", () => {
    const read = readSceneBundleFile(good())
    expect(read.ok).toBe(true)
    if (read.ok) {
      expect(read.bundle.bundle_id).toBe("lab-workbench")
      expect(read.venue?.venue_id).toBe(VENUE_ID)
    }
  })

  it("is refused whole when it is not a scene document", () => {
    expect(readSceneBundleFile("not json at all")).toMatchObject({ ok: false, problem: "not_json" })
    expect(readSceneBundleFile("[1,2,3]")).toMatchObject({ ok: false, problem: "not_a_document" })
    expect(readSceneBundleFile(JSON.stringify({ hello: "world" }))).toMatchObject({ ok: false })
    expect(readSceneBundleFile(`${" ".repeat(6 * 1024 * 1024)}{}`)).toMatchObject({ ok: false, problem: "too_large" })
  })

  it("is refused when its scene names an action that cannot be read", () => {
    const broken = {
      ...workbenchBundleFixture(),
      timeline_actions: [{ action_id: "a", kind: "explode", at_s: -1, target_id: "", params: {} }],
    }
    const read = readSceneBundleFile(JSON.stringify({ format: "wsim.twin.scene-bundle", version: 1, bundle: broken }))
    expect(read).toMatchObject({ ok: false, problem: "bad_timeline_action" })
  })

  it("keeps a hostile key as an ordinary property and puts nothing of it on a prototype", () => {
    const text = '{"__proto__":{"polluted":true},"format":"wsim.twin.scene-bundle","version":1,"bundle":'
      .concat(JSON.stringify(workbenchBundleFixture()))
      .concat("}")
    const read = readSceneBundleFile(text)
    expect(read.ok).toBe(true)
    expect(Object.prototype).not.toHaveProperty("polluted")
    expect(({} as Record<string, unknown>)["polluted"]).toBeUndefined()
  })
})

describe("a table the workbench writes as CSV", () => {
  it("neutralizes a cell that begins the way a spreadsheet formula does", () => {
    const csv = buildWorkbenchCsv(["name", "value"], [
      { name: "=1+1", value: 1 },
      { name: "+SUM(A1)", value: 2 },
      { name: "-2+3", value: 3 },
      { name: "@cmd", value: 4 },
      { name: "\t=cmd", value: 5 },
      { name: "\r=cmd", value: 6 },
      { name: "  =cmd", value: 7 },
    ])
    const lines = csv.trimEnd().split("\n")
    expect(lines[0]).toBe("name,value")
    expect(lines).toHaveLength(8)
    for (const line of lines.slice(1)) {
      // Every name is written with an apostrophe before the mark a formula starts with.
      expect(line).toMatch(/'[\t\r ]*[=+\-@]/)
    }
  })

  it("writes a negative number as the number it is, and quotes a comma", () => {
    const csv = buildWorkbenchCsv(["delta_db", "note"], [{ delta_db: -3.5, note: "a,b" }])
    expect(csv).toContain("-3.5,\"a,b\"")
    expect(csv).not.toContain("'-3.5")
  })
})

describe("a scene document read before any of it is trusted", () => {
  const refused = (document: unknown): { readonly ok: false; readonly problem: string } | null => {
    const read = readSceneBundleFile(JSON.stringify(document))
    return read.ok ? null : { ok: false, problem: read.problem }
  }
  const venueOf = (change: Record<string, unknown>): Record<string, unknown> => ({ ...workbenchVenueFixture(), ...change })

  it("is refused when its script is missing, or is not a list", () => {
    const withoutScript = withoutKeys(workbenchBundleFixture(), "timeline_actions")
    expect(refused({ bundle: withoutScript })).toMatchObject({ problem: "no_scene" })
    expect(refused({ bundle: { ...workbenchBundleFixture(), timeline_actions: "none" } })).toMatchObject({ problem: "no_scene" })
  })

  it("is refused when its scenario does not read as one", () => {
    const bad = (scenario: Record<string, unknown>): ReturnType<typeof refused> =>
      refused({ bundle: { ...workbenchBundleFixture(), scenario: { ...scenarioFixture(), ...scenario } } })
    expect(bad({ duration_s: "sixty" })).toMatchObject({ problem: "no_scene" })
    expect(bad({ base_seed: -1 })).toMatchObject({ problem: "no_scene" })
    expect(bad({ nodes: { "rru-1": { node_id: "rru-1", profile_id: "branch", position_m: ["1", 2, 3] } } })).toMatchObject({ problem: "no_scene" })
    expect(bad({ nodes: { "rru-1": { node_id: "rru-1", profile_id: "no-such-profile", position_m: [1, 2, 3] } } })).toMatchObject({ problem: "no_scene" })
    expect(bad({ node_profiles: { branch: { profile_id: "branch", role: "gateway", interfaces: [{ interface_id: "rf0", band_center_hz: 2.4e9, bandwidth_hz: 0, tx_power_dbm: 10 }] } } })).toMatchObject({
      problem: "no_scene",
    })
    expect(bad({ traffic_flows: { "flow-1": { flow_id: "flow-1", src_node_id: "rru-1", dst_node_id: "rru-2", model: { params: { rate_pps: "fast" } } } } })).toMatchObject({
      problem: "no_scene",
    })
    expect(bad({ jammers: { "jammer-1": { jammer_id: "jammer-1", node_id: "rru-1", interface_id: "rf0", waveform: {}, start_s: 15, stop_s: 10 } } })).toMatchObject({
      problem: "no_scene",
    })
  })

  it("is refused when an action of its script is aimed at a node the scenario has not, or after the run ends", () => {
    const aimed = workbenchBundleFixture({
      timeline_actions: [{ action_id: "a", kind: "move", at_s: 1, target_id: "no-such-node", params: {} }],
    })
    expect(refused({ bundle: aimed })).toMatchObject({ problem: "bad_timeline_action" })
    const late = workbenchBundleFixture({
      timeline_actions: [{ action_id: "a", kind: "sample", at_s: 61, target_id: "rru-live-1", params: {} }],
    })
    expect(refused({ bundle: late })).toMatchObject({ problem: "bad_timeline_action" })
  })

  it("is refused when an action of its script carries no parameters", () => {
    // A switch with nothing that says whether it switches the station on or off cannot be read.
    const bareAction = { action_id: "act-np", kind: "station_switch", at_s: 1, target_id: "rru-live-1" } as unknown as TimelineActionJson
    expect(refused({ bundle: workbenchBundleFixture({ timeline_actions: [bareAction] }) })).toMatchObject({
      problem: "bad_timeline_action",
    })
    const withParameters = workbenchBundleFixture({ timeline_actions: [{ action_id: "act-1", kind: "station_switch", at_s: 1, target_id: "rru-5", params: {} }] })
    expect(refused({ bundle: withParameters })).toBeNull()
  })

  it("is refused when its venue has no boundary, or bounds that do not enclose a place", () => {
    const withoutBoundary = withoutKeys(workbenchVenueFixture(), "site_boundary")
    expect(refused({ ...sceneExportDocument(workbenchVenueFixture(), workbenchBundleFixture()), venue: withoutBoundary })).toMatchObject({ problem: "bad_venue" })
    expect(refused({ bundle: workbenchBundleFixture(), venue: venueOf({ bounds_m: [0, 40, 0, 24, 0] }) })).toMatchObject({ problem: "bad_venue" })
    expect(refused({ bundle: workbenchBundleFixture(), venue: venueOf({ bounds_m: [40, 0, 0, 24, 0, 4] }) })).toMatchObject({ problem: "bad_venue" })
    expect(refused({ bundle: workbenchBundleFixture(), venue: venueOf({ site_boundary: { ...workbenchVenueFixture().site_boundary, locked_node_ids: "rru-live-1" } }) })).toMatchObject({
      problem: "bad_venue",
    })
    expect(refused({ bundle: workbenchBundleFixture(), venue: venueOf({ site_boundary: { ...workbenchVenueFixture().site_boundary, factory_default_snapshot_sha256: "not-a-digest" } }) })).toMatchObject({
      problem: "bad_venue",
    })
  })

  it("is refused when a body or a route of its venue cannot stand", () => {
    expect(refused({ bundle: workbenchBundleFixture(), venue: venueOf({ obstacles: "a wall" }) })).toMatchObject({ problem: "bad_venue" })
    expect(refused({ bundle: workbenchBundleFixture(), venue: venueOf({ obstacles: [{ ...workbenchVenueFixture().obstacles[0], size_m: [8, 6, 0] }] }) })).toMatchObject({ problem: "bad_venue" })
    expect(refused({ bundle: workbenchBundleFixture(), venue: venueOf({ obstacles: [{ ...workbenchVenueFixture().obstacles[0], size_m: [8, 6, "tall"] }] }) })).toMatchObject({ problem: "bad_venue" })
    expect(refused({ bundle: workbenchBundleFixture(), venue: venueOf({ obstacles: [{ ...workbenchVenueFixture().obstacles[0], attenuation_db: -1 }] }) })).toMatchObject({ problem: "bad_venue" })
    expect(refused({ bundle: workbenchBundleFixture(), venue: venueOf({ obstacles: [{ ...workbenchVenueFixture().obstacles[0], editable: true }] }) })).toMatchObject({ problem: "bad_venue" })
    expect(refused({ bundle: workbenchBundleFixture(), venue: venueOf({ obstacles: [workbenchVenueFixture().obstacles[0], workbenchVenueFixture().obstacles[0]] }) })).toMatchObject({ problem: "bad_venue" })
    expect(refused({ bundle: workbenchBundleFixture(), venue: venueOf({ routes: "a path" }) })).toMatchObject({ problem: "bad_venue" })
    const route = { route_id: "r", name: "", waypoints_m: [[0, 0, 0]], closed_loop: false, default_speed_mps: 1 }
    expect(refused({ bundle: workbenchBundleFixture(), venue: venueOf({ routes: [route] }) })).toMatchObject({ problem: "bad_venue" })
    expect(refused({ bundle: workbenchBundleFixture(), venue: venueOf({ routes: [{ ...route, waypoints_m: [[0, 0, 0], [1, 1]], default_speed_mps: 1 }] }) })).toMatchObject({ problem: "bad_venue" })
    expect(refused({ bundle: workbenchBundleFixture(), venue: venueOf({ routes: [{ ...route, waypoints_m: [[0, 0, 0], [1, 1, 1]], default_speed_mps: 0 }] }) })).toMatchObject({ problem: "bad_venue" })
  })

  it("is taken when every part of it reads as the contracts say", () => {
    const read = readSceneBundleFile(JSON.stringify(sceneExportDocument(workbenchVenueFixture(), workbenchBundleFixture())))
    expect(read.ok).toBe(true)
  })
})

describe("a cell that begins with a tab or a carriage return", () => {
  it("is kept from being read as a formula, and quoted for the comma it rides in", () => {
    expect(spreadsheetSafe("\t=cmd")).toBe("'\t=cmd")
    expect(spreadsheetSafe("\rcmd")).toBe("'\rcmd")
    expect(spreadsheetSafe("a\tb")).toBe("a\tb")
    const csv = buildWorkbenchCsv(["name"], [{ name: "\t=1+1" }])
    expect(csv).toContain("\"'\t=1+1\"")
  })
})
