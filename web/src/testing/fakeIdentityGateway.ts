/**
 * A stateful stand-in for the gateway's identity routes — the user accounts,
 * their access tokens, the audit records, and the host status — for the pages
 * that manage them. `fakeGateway.ts` answers the console's authentication
 * routes; this one adds the routes whose answers depend on state and whose
 * paths name a user or a token (`/api/v1/users/{user_id}`, and so on), which a
 * fixed route table cannot serve. It implements the rules the gateway's own
 * tests pin: an administrator's routes refuse an ordinary user with 403, a
 * user names only their own tokens with anything else 404, a taken username is
 * 422, a short password is 400, an administrator never loses their own role, and
 * a password reset or a deactivation revokes that user's tokens. Mutations append
 * audit records, as the gateway does.
 *
 * It wraps a {@link FakeGateway} and delegates every request it does not serve
 * to it — the session still comes from the stand-in's signed-in user, and its
 * `down` switch and `latencyMs` still apply here. Tests answer its own routes
 * ahead of the built-in behaviour with `answer`, the way `FakeGateway.answer`
 * works:
 *
 *     const identity = new FakeIdentityGateway(gateway)
 *     identity.answer("GET", "/api/v1/audit", () => ({ status: 500, body: { ... } }))
 *     render(<SessionProvider fetch={identity.fetch}>…</SessionProvider>)
 */

import type { FakeAnswer, FakeRequest, FakeRouteHandler } from "./fakeGateway"
import type { FakeGateway } from "./fakeGateway"
import type { SignedInUser } from "../api/gatewayClient"

/** One access token as GET /api/v1/users/{user_id}/access-tokens answers it. */
export interface FakeTokenRecord {
  readonly token_id: string
  readonly user_id: string
  readonly name: string
  readonly created_at: string
  readonly last_used_at: string | null
  revoked_at: string | null
}

/** One audit record as GET /api/v1/audit answers it. */
export interface FakeAuditRecord {
  record_id: number
  occurred_at: string
  user_id: string | null
  action: string
  outcome: string
  detail: Record<string, unknown>
}

/** The shape GET /api/v1/host/status answers with. */
export interface FakeHostStatus {
  readonly host_arch: string
  readonly gpu_model: string | null
  readonly jobs_pending: number
  readonly jobs_running: number
  readonly max_job_workers: number
  readonly gpu_worker_slots: number
  readonly gpu_slots_in_use: number | null
}

export interface FakeIdentitySeed {
  /** The accounts GET /api/v1/users answers with; the signed-in account first when not given. */
  readonly users?: SignedInUser[]
  /** The tokens the stand-in holds at the start. */
  readonly tokens?: FakeTokenRecord[]
  /** The audit records the stand-in holds at the start, in insertion order (oldest first). */
  readonly audit?: FakeAuditRecord[]
  /** What GET /api/v1/host/status answers; tests change this field between polls. */
  readonly hostStatus?: FakeHostStatus
}

const envelope = (status: number, errorCode: string, message: string, details: Record<string, unknown> = {}): FakeAnswer => ({
  status,
  body: { error_code: errorCode, message, details },
})

const unauthenticated = (message: string): FakeAnswer => envelope(401, "UNAUTHENTICATED", message)
const forbidden = (): FakeAnswer => envelope(403, "FORBIDDEN", "this route is an administrator's alone")
const notFound = (message: string, details: Record<string, unknown> = {}): FakeAnswer =>
  envelope(404, "RESOURCE_NOT_FOUND", message, details)
const schemaInvalid = (message: string, details: Record<string, unknown> = {}): FakeAnswer =>
  envelope(400, "SCHEMA_VALIDATION_ERROR", message, details)
const semanticInvalid = (message: string, details: Record<string, unknown> = {}): FakeAnswer =>
  envelope(422, "SEMANTIC_VALIDATION_ERROR", message, details)

const MIN_PASSWORD_LENGTH = 8
const NOW_STAMP = "2026-12-23T09:00:00Z"
const REVOKED_STAMP = "2026-12-23T09:30:00Z"

const DEFAULT_HOST_STATUS: FakeHostStatus = {
  host_arch: "linux/amd64",
  gpu_model: "NVIDIA GeForce RTX 5090",
  jobs_pending: 1,
  jobs_running: 2,
  max_job_workers: 4,
  gpu_worker_slots: 2,
  gpu_slots_in_use: 1,
}

export class FakeIdentityGateway {
  /** Every request this stand-in answered itself, in order. */
  readonly requests: FakeRequest[] = []

  /** The accounts, as GET /api/v1/users answers them. */
  readonly users: SignedInUser[]

  /** The tokens, in insertion order; GET answers them newest first. */
  readonly tokens: FakeTokenRecord[]

  /** The audit records, in insertion order; GET answers them newest first. */
  readonly audit: FakeAuditRecord[]

  /** What GET /api/v1/host/status answers; a test changes this between polls. */
  hostStatus: FakeHostStatus

  readonly #gateway: FakeGateway
  readonly #overrides = new Map<string, FakeRouteHandler>()

  constructor(gateway: FakeGateway, seed: FakeIdentitySeed = {}) {
    this.#gateway = gateway
    this.users = (seed.users ?? [gateway.account]).map((user) => ({ ...user }))
    this.tokens = (seed.tokens ?? []).map((token) => ({ ...token }))
    this.audit = (seed.audit ?? []).map((record) => ({ ...record, detail: { ...record.detail } }))
    this.hostStatus = seed.hostStatus ?? { ...DEFAULT_HOST_STATUS }
  }

  /** The function a test hands to the console in place of the browser's fetch. */
  readonly fetch: typeof fetch = (input, init) => this.respond(input, init)

  /** Registers (or replaces) the answer of one route, ahead of the built-in behaviour. */
  answer(method: string, path: string, handler: FakeRouteHandler): void {
    const pathname = new URL(path, "https://console.local").pathname
    this.#overrides.set(`${method.toUpperCase()} ${pathname}`, handler)
  }

  private async respond(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
    if (this.#gateway.down) {
      throw new TypeError("Failed to fetch")
    }
    if (this.#gateway.latencyMs > 0) {
      await new Promise((resolve) => setTimeout(resolve, this.#gateway.latencyMs))
    }
    const method = (
      init?.method ?? (typeof input === "object" && "method" in input ? input.method : "GET")
    ).toUpperCase()
    const path = typeof input === "string" ? input : input instanceof URL ? `${input.pathname}${input.search}` : input.url
    const headers: Record<string, string> = {}
    const given = init?.headers
    if (given instanceof Headers) {
      given.forEach((value, name) => {
        headers[name] = value
      })
    } else if (Array.isArray(given)) {
      for (const [name, value] of given) {
        headers[name] = value
      }
    } else if (given !== undefined) {
      Object.assign(headers, given)
    }
    let body: unknown = undefined
    if (typeof init?.body === "string") {
      try {
        body = JSON.parse(init.body) as unknown
      } catch {
        body = init.body
      }
    }

    const url = new URL(path, "https://console.local")
    const route = `${method} ${url.pathname}`
    if (!this.#serves(route)) {
      return this.#gateway.fetch(input, init)
    }

    const request: FakeRequest = { method, path, credentials: init?.credentials ?? "same-origin", headers, body, status: null }
    this.requests.push(request)
    const override = this.#overrides.get(route)
    const answer = override !== undefined
      ? await override(request)
      : method !== "GET" && (headers["X-CSRF-Token"] ?? "") === ""
        ? unauthenticated(
            `a state-changing request that identifies itself by the wsim_session cookie must carry the X-CSRF-Token header`,
          )
        : await this.#handle(method, url, request)
    request.status = answer.status
    return this.#json(answer)
  }

  /** The paths this stand-in serves itself; everything else goes to the wrapped gateway. */
  readonly #serves = (route: string): boolean => {
    const known = new Set([
      "GET /api/v1/host/status",
      "GET /api/v1/users",
      "POST /api/v1/users",
      "GET /api/v1/audit",
    ])
    if (known.has(route)) {
      return true
    }
    return (
      /^PATCH \/api\/v1\/users\/[^/]+$/.test(route) ||
      /^(GET|POST) \/api\/v1\/users\/[^/]+\/access-tokens$/.test(route) ||
      /^DELETE \/api\/v1\/access-tokens\/[^/]+$/.test(route)
    )
  }

  async #handle(method: string, url: URL, request: FakeRequest): Promise<FakeAnswer> {
    const actor = this.#gateway.currentUser
    if (actor === null) {
      return unauthenticated(
        "this request names no signed-in user: sign in, or present an access token as 'Authorization: Bearer <token>'",
      )
    }
    const path = url.pathname
    switch (`${method} ${path}`) {
      case "GET /api/v1/host/status":
        return { status: 200, body: { ...this.hostStatus } }
      case "GET /api/v1/users":
        return this.#requireAdmin(actor) ?? { status: 200, body: this.#usersSorted() }
      case "POST /api/v1/users":
        return this.#requireAdmin(actor) ?? this.#createUser(request.body, actor)
      case "GET /api/v1/audit":
        return this.#requireAdmin(actor) ?? this.#auditPage(url.searchParams)
    }
    const tokenOwner = /^\/api\/v1\/users\/([^/]+)\/access-tokens$/.exec(path)?.[1]
    if (tokenOwner !== undefined) {
      return this.#tokensOfOwner(tokenOwner, method, request.body, actor)
    }
    if (/^\/api\/v1\/users\/[^/]+$/.test(path)) {
      if (method !== "PATCH") {
        return notFound(`the stand-in gateway serves no ${method} ${path}`)
      }
      return this.#requireAdmin(actor) ?? this.#patchUser(path.split("/")[4] ?? "", request.body, actor)
    }
    const token = /^\/api\/v1\/access-tokens\/([^/]+)$/.exec(path)?.[1]
    if (token !== undefined && method === "DELETE") {
      return this.#revokeToken(token, actor)
    }
    return notFound(`the stand-in gateway serves no ${method} ${path}`)
  }

  #requireAdmin(actor: SignedInUser): FakeAnswer | null {
    return actor.is_admin ? null : forbidden()
  }

  #usersSorted(): SignedInUser[] {
    return [...this.users].sort((a, b) => a.username.localeCompare(b.username, "en", { sensitivity: "base" }))
  }

  #byId(userId: string): SignedInUser | null {
    return this.users.find((user) => user.user_id === userId) ?? null
  }

  /** The next free numeric suffix for ids like "tok-3": one past the largest the state holds. */
  #nextId(prefix: string, ids: Iterable<string>): number {
    let largest = 0
    for (const id of ids) {
      if (!id.startsWith(prefix)) {
        continue
      }
      const numeric = Number(id.slice(prefix.length))
      if (Number.isInteger(numeric) && numeric > largest) {
        largest = numeric
      }
    }
    return largest + 1
  }

  #createUser(body: unknown, actor: SignedInUser): FakeAnswer {
    const given = (body ?? {}) as { username?: unknown; password?: unknown; is_admin?: unknown }
    const username = typeof given.username === "string" ? given.username : ""
    if (username.trim() === "") {
      return schemaInvalid("the POST /api/v1/users request is not valid: a username is required", { reason: "username_blank" })
    }
    const password = typeof given.password === "string" ? given.password : ""
    if (password.length < MIN_PASSWORD_LENGTH) {
      return schemaInvalid(`a password must be at least ${MIN_PASSWORD_LENGTH} characters long`, {
        reason: "password_too_short",
        minimum: MIN_PASSWORD_LENGTH,
      })
    }
    const taken = this.users.some((user) => user.username.toLowerCase() === username.toLowerCase())
    if (taken) {
      return semanticInvalid("the username is already taken", { reason: "username_taken" })
    }
    const user: SignedInUser = {
      user_id: `usr-new-${this.#nextId("usr-new-", this.users.map((account) => account.user_id))}`,
      username,
      is_admin: given.is_admin === true,
      is_active: true,
      created_at: NOW_STAMP,
    }
    this.users.push(user)
    this.#appendAudit(actor.user_id, "create_user", { user_id: user.user_id, username, is_admin: user.is_admin })
    return { status: 201, body: user }
  }

  #patchUser(userId: string, body: unknown, actor: SignedInUser): FakeAnswer {
    const user = this.#byId(userId)
    if (user === null) {
      return notFound(`user user_id=${userId} is not registered`, { user_id: userId })
    }
    const patch = (body ?? {}) as { password?: unknown; is_active?: unknown; is_admin?: unknown }
    if (typeof patch.password === "string") {
      if (patch.password.length < MIN_PASSWORD_LENGTH) {
        return schemaInvalid(`a password must be at least ${MIN_PASSWORD_LENGTH} characters long`, {
          reason: "password_too_short",
          minimum: MIN_PASSWORD_LENGTH,
        })
      }
      this.#revokeTokensOf(userId)
      this.#appendAudit(actor.user_id, "set_user_password", { user_id: userId })
    }
    if (typeof patch.is_active === "boolean") {
      if (!patch.is_active && userId === actor.user_id) {
        // The gateway's rule: an administrator who deactivated themselves would be locked out
        // for good, and the last one would leave the host with nobody to administer it.
        return semanticInvalid(
          "an administrator cannot deactivate their own account: another administrator must do it",
          { reason: "cannot_deactivate_own_account", user_id: userId },
        )
      }
      ;(user as { is_active: boolean }).is_active = patch.is_active
      if (!patch.is_active) {
        this.#revokeTokensOf(userId)
      }
      this.#appendAudit(actor.user_id, "set_user_active", { user_id: userId, is_active: patch.is_active })
    }
    if (typeof patch.is_admin === "boolean") {
      if (!patch.is_admin && userId === actor.user_id) {
        return semanticInvalid(
          "an administrator cannot remove their own administrator role: the host must always have one",
          { reason: "cannot_remove_own_administrator_role", user_id: userId },
        )
      }
      ;(user as { is_admin: boolean }).is_admin = patch.is_admin
      this.#appendAudit(actor.user_id, "set_user_admin", { user_id: userId, is_admin: patch.is_admin })
    }
    return { status: 200, body: { ...user } }
  }

  #tokensOfOwner(userId: string, method: string, body: unknown, actor: SignedInUser): FakeAnswer {
    const owner = this.#byId(userId)
    if (owner === null) {
      return notFound(`user user_id=${userId} is not registered`, { user_id: userId })
    }
    if (!actor.is_admin && actor.user_id !== userId) {
      // Another user's tokens are 404 to an ordinary user, exactly as an unknown user's are.
      return notFound(`user user_id=${userId} is not registered`, { user_id: userId })
    }
    if (method === "GET") {
      const newestFirst = [...this.tokens].reverse().filter((token) => token.user_id === userId)
      return { status: 200, body: newestFirst }
    }
    const given = (body ?? {}) as { name?: unknown }
    const name = typeof given.name === "string" ? given.name.trim() : ""
    if (name === "") {
      return schemaInvalid(
        `the POST ${"/api/v1/users/{user_id}/access-tokens"} request is not valid: a token name is required`,
        { reason: "token_name_blank" },
      )
    }
    const token: FakeTokenRecord = {
      token_id: `tok-${this.#nextId("tok-", this.tokens.map((candidate) => candidate.token_id))}`,
      user_id: userId,
      name,
      created_at: NOW_STAMP,
      last_used_at: null,
      revoked_at: null,
    }
    this.tokens.push(token)
    const value = `wsim-token-${token.token_id.slice(4)}`
    this.#appendAudit(actor.user_id, "create_access_token", { token_id: token.token_id, user_id: userId, name })
    return { status: 201, body: { token, value } }
  }

  #revokeToken(tokenId: string, actor: SignedInUser): FakeAnswer {
    const token = this.tokens.find((candidate) => candidate.token_id === tokenId)
    if (token === undefined || (!actor.is_admin && token.user_id !== actor.user_id)) {
      return notFound(`access token token_id=${tokenId} is not registered`, { token_id: tokenId })
    }
    if (token.revoked_at === null) {
      token.revoked_at = REVOKED_STAMP
      this.#appendAudit(actor.user_id, "revoke_access_token", { token_id: token.token_id, user_id: token.user_id })
    }
    return { status: 200, body: { ...token } }
  }

  #revokeTokensOf(userId: string): void {
    for (const token of this.tokens) {
      if (token.user_id === userId && token.revoked_at === null) {
        token.revoked_at = REVOKED_STAMP
      }
    }
  }

  #auditPage(params: URLSearchParams): FakeAnswer {
    const userId = params.get("user_id")
    const action = params.get("action")
    const limitGiven = params.get("limit")
    const limit = limitGiven === null ? 100 : Number(limitGiven)
    if (!Number.isInteger(limit) || limit < 1 || limit > 1000) {
      return schemaInvalid(`the GET /api/v1/audit request is not valid: limit must be between 1 and 1000`, {
        reason: "limit_out_of_range",
      })
    }
    const beforeGiven = params.get("before")
    const before = beforeGiven === null ? null : Number(beforeGiven)
    if (before !== null && (!Number.isInteger(before) || before < 0)) {
      return schemaInvalid(`the GET /api/v1/audit request is not valid: before must be a record id`, {
        reason: "before_invalid",
      })
    }
    const matching = this.audit
      .filter((record) => (userId === null || userId === "" ? true : record.user_id === userId))
      .filter((record) => (action === null || action === "" ? true : record.action === action))
      .filter((record) => (before === null ? true : record.record_id < before))
      .sort((a, b) => b.record_id - a.record_id)
      .slice(0, limit)
    return { status: 200, body: matching.map((record) => ({ ...record, detail: { ...record.detail } })) }
  }

  #appendAudit(actorId: string | null, action: string, detail: Record<string, unknown>): void {
    const nextId = this.audit.reduce((largest, record) => Math.max(largest, record.record_id), 0) + 1
    this.audit.push({
      record_id: nextId,
      occurred_at: NOW_STAMP,
      user_id: actorId,
      action,
      outcome: "success",
      detail,
    })
  }

  #json(answer: FakeAnswer): Response {
    if (typeof answer.body === "string") {
      return new Response(answer.body, { status: answer.status })
    }
    return new Response(answer.body === undefined ? undefined : JSON.stringify(answer.body), {
      status: answer.status,
      headers: { "Content-Type": "application/json" },
    })
  }
}
