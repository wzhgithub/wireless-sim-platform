/**
 * Route answers the 场景 page's tests stand the gateway up with, registered on
 * a {@link FakeGateway} the same way the console's own tests register theirs.
 * The shapes mirror `wsim/contracts/gateway_api.py` — `ValidateResponse`,
 * `JobResponse`, `PresetSummary` — so an assertion written against these
 * answers holds against the gateway itself.
 */

import type { FakeGateway } from "./fakeGateway"

/** The JobResponse shape POST /api/v1/jobs answers with, reduced to what the tests read. */
export interface FakeJob {
  job_id: string
  idempotency_key: string
  job_kind: string
  status: string
  target_ref_id?: string
  submitted_host?: string
  error_code?: string | null
  result?: Record<string, unknown>
  submitted_by_user_id?: string | null
}

export function fakeJob(overrides: Partial<FakeJob> = {}): FakeJob {
  return {
    job_id: "job-123",
    idempotency_key: "idem-123",
    job_kind: "single_run",
    status: "pending",
    target_ref_id: "",
    submitted_host: "dgx-spark",
    error_code: null,
    result: {},
    submitted_by_user_id: "usr-researcher",
    ...overrides,
  }
}

/** One refusal the compiler or the gateway answered, as an ErrorEnvelope carries it. */
export interface FakeRefusal {
  code: string
  message: string
  details?: Record<string, unknown>
  status?: number
}

/** POST /api/v1/validate answers that the scenario compiles, with its confidence level. */
export function answerValidateOk(gateway: FakeGateway, confidenceLevel = "model_assumption"): void {
  gateway.answer("POST", "/api/v1/validate", () => ({
    status: 200,
    body: {
      valid: true,
      build_plan: {
        build_plan_digest: "a".repeat(64),
        scenario_canonical_digest: "b".repeat(64),
        engine_capability_api: ">=1.0.0,<2.0.0",
        confidence_level: confidenceLevel,
      },
      error: null,
    },
  }))
}

/** POST /api/v1/validate answers the compiler's refusal. */
export function answerValidateFailure(gateway: FakeGateway, refusal: FakeRefusal): void {
  gateway.answer("POST", "/api/v1/validate", () => ({
    status: 200,
    body: { valid: false, build_plan: null, error: { error_code: refusal.code, message: refusal.message, details: refusal.details ?? {} } },
  }))
}

/** POST /api/v1/jobs answers 201 with the given job. */
export function answerJobSubmission(gateway: FakeGateway, job: FakeJob = fakeJob()): void {
  gateway.answer("POST", "/api/v1/jobs", () => ({ status: 201, body: job }))
}

/** POST /api/v1/jobs answers a refusal the submission page has to show. */
export function answerSubmissionRefused(gateway: FakeGateway, refusal: FakeRefusal): void {
  gateway.answer("POST", "/api/v1/jobs", () => ({
    status: refusal.status ?? 422,
    body: { error_code: refusal.code, message: refusal.message, details: refusal.details ?? {} },
  }))
}

/** The PresetSummary shape GET/POST /api/v1/presets answer with. */
export interface FakePreset {
  preset_id: string
  version: string
  sha256: string
}

/** GET /api/v1/presets answers the given registered versions. */
/** Answers POST /api/v1/scenarios/generate with the scenario the test names. */
export function answerScenarioGeneration(gateway: FakeGateway, scenario: unknown): void {
  gateway.answer("POST", "/api/v1/scenarios/generate", (request) => ({
    status: 200,
    body: { scenario, parameters: request.body },
  }))
}

/** Answers POST /api/v1/scenarios/generate with a refusal of the gateway's own shape. */
export function answerScenarioGenerationRefused(gateway: FakeGateway, refusal: FakeRefusal): void {
  gateway.answer("POST", "/api/v1/scenarios/generate", () => ({
    status: refusal.status ?? 400,
    body: { error_code: refusal.code, message: refusal.message, details: refusal.details ?? {} },
  }))
}

export function answerPresets(gateway: FakeGateway, presets: readonly FakePreset[]): void {
  gateway.answer("GET", "/api/v1/presets", () => ({ status: 200, body: presets }))
}
