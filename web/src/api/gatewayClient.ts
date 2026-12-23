/**
 * The console's one door to the gateway's HTTP API.
 *
 * Every request goes to the gateway's own origin — the console is served by the
 * gateway, so the addresses here are paths on that origin — and carries its
 * credentials (`credentials: "include"`), which is how the browser's `wsim_session`
 * cookie travels. The cookie is HttpOnly: nothing here reads it or stores a
 * credential of its own. A state-changing request additionally carries the
 * `X-CSRF-Token` header the gateway requires of cookie-driven requests; the gateway
 * checks that the header is present and non-empty, so the value is a fixed marker.
 *
 * Every refusal becomes one typed error: a {@link GatewayError} carries the
 * gateway's error code, message and details, a {@link NotSignedInError} marks the
 * one refusal that means "nobody is signed in" (HTTP 401), and a
 * {@link GatewayUnreachableError} marks the case where no answer arrived at all.
 * Only typed errors leave this module.
 *
 * Later pages send their own routes through {@link GatewayClient.request}, which
 * carries the credentials and the CSRF header for them — for example:
 *
 *     const jobs = await client.request<JobSummary[]>("GET", "/api/v1/jobs?limit=50")
 *
 * and observe the client with {@link GatewayClient.observe} to learn when any
 * request met a 401 or a dead network.
 */

/** The user shape the gateway answers with. */
export interface SignedInUser {
  readonly user_id: string
  readonly username: string
  readonly is_admin: boolean
  readonly is_active: boolean
  readonly created_at: string
}

/** The shape GET /api/v1/health answers with. */
export interface GatewayHealth {
  readonly status: string
  readonly host_arch: string
  readonly gpu_model: string | null
  readonly gpu_worker_slots: number
}

export type HttpMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE"

/** One refusal the gateway answered. */
export class GatewayError extends Error {
  readonly status: number
  readonly code: string
  readonly details: Readonly<Record<string, unknown>>

  constructor(
    status: number,
    code: string,
    message: string,
    details: Readonly<Record<string, unknown>> = {},
  ) {
    super(message)
    this.name = "GatewayError"
    this.status = status
    this.code = code
    this.details = details
  }
}

/** HTTP 401: nobody is signed in, or the session has ended. */
export class NotSignedInError extends GatewayError {
  constructor(
    status: number,
    code: string,
    message: string,
    details: Readonly<Record<string, unknown>> = {},
  ) {
    super(status, code, message, details)
    this.name = "NotSignedInError"
  }
}

/** No answer arrived at all: the gateway cannot be reached. */
export class GatewayUnreachableError extends GatewayError {
  constructor(message = "the gateway could not be reached") {
    super(0, "", message)
    this.name = "GatewayUnreachableError"
  }
}

/** Whether the error is the one that means "not signed in". */
export function isNotSignedIn(error: unknown): boolean {
  return error instanceof NotSignedInError
}

export type GatewayClientEvent =
  | { readonly kind: "unauthorized"; readonly error: NotSignedInError }
  | { readonly kind: "unreachable"; readonly error: GatewayUnreachableError }

export type GatewayClientListener = (event: GatewayClientEvent) => void

export interface GatewayClientOptions {
  /** Replaces the browser's fetch — the stand-in for the network in tests. */
  readonly fetch?: typeof fetch
}

const CSRF_HEADER = "X-CSRF-Token"
// The gateway requires the header's presence on a cookie-driven state-changing
// request, not any particular value; the cookie is HttpOnly, so the console has
// no server-issued value to echo.
const CSRF_TOKEN_VALUE = "wsim-console"

const SIGN_IN_PATH = "/api/v1/auth/sign-in"
const SIGN_OUT_PATH = "/api/v1/auth/sign-out"
const WHO_AM_I_PATH = "/api/v1/auth/me"
const HEALTH_PATH = "/api/v1/health"

export class GatewayClient {
  readonly #fetchImpl: typeof fetch
  readonly #listeners = new Set<GatewayClientListener>()

  constructor(options: GatewayClientOptions = {}) {
    this.#fetchImpl = options.fetch ?? ((input, init) => fetch(input, init))
  }

  /** Watches the client; returns the unsubscribe function. */
  observe(listener: GatewayClientListener): () => void {
    this.#listeners.add(listener)
    return () => {
      this.#listeners.delete(listener)
    }
  }

  /** POST /api/v1/auth/sign-in. The typed refusal reaches the caller for its message. */
  async signIn(username: string, password: string): Promise<SignedInUser> {
    const answer = await this.request<{ readonly user: SignedInUser }>("POST", SIGN_IN_PATH, { username, password })
    return answer.user
  }

  /** POST /api/v1/auth/sign-out: ends the session the cookie names. */
  async signOut(): Promise<void> {
    await this.request("POST", SIGN_OUT_PATH)
  }

  /** GET /api/v1/auth/me: the signed-in user, or a NotSignedInError. */
  async whoAmI(): Promise<SignedInUser> {
    return this.request<SignedInUser>("GET", WHO_AM_I_PATH)
  }

  /** GET /api/v1/health: what the compute host is. Requires a signed-in user. */
  async health(): Promise<GatewayHealth> {
    return this.request<GatewayHealth>("GET", HEALTH_PATH)
  }

  /**
   * Sends one request and answers the gateway's JSON body. Every state-changing
   * method carries the CSRF header; `body` is sent as JSON when given.
   */
  async request<T>(method: HttpMethod, path: string, body?: unknown): Promise<T> {
    const headers: Record<string, string> = { Accept: "application/json" }
    if (body !== undefined) {
      headers["Content-Type"] = "application/json"
    }
    if (method !== "GET") {
      headers[CSRF_HEADER] = CSRF_TOKEN_VALUE
    }
    let response: Response
    try {
      response = await this.#fetchImpl(path, {
        method,
        headers,
        credentials: "include",
        body: body === undefined ? undefined : JSON.stringify(body),
      })
    } catch {
      const error = new GatewayUnreachableError()
      this.#emit({ kind: "unreachable", error })
      throw error
    }
    if (!response.ok) {
      const error = await this.#refusalFrom(response)
      if (error instanceof NotSignedInError) {
        this.#emit({ kind: "unauthorized", error })
      }
      throw error
    }
    try {
      return (await response.json()) as T
    } catch {
      throw new GatewayError(response.status, "", `the gateway answered HTTP ${response.status} with a body that is not JSON`)
    }
  }

  async #refusalFrom(response: Response): Promise<GatewayError> {
    let envelope: Record<string, unknown> | null = null
    try {
      const parsed: unknown = await response.json()
      if (typeof parsed === "object" && parsed !== null) {
        envelope = parsed as Record<string, unknown>
      }
    } catch {
      envelope = null
    }
    const code = typeof envelope?.error_code === "string" ? envelope.error_code : ""
    const message =
      typeof envelope?.message === "string" ? envelope.message : `the gateway answered HTTP ${response.status}`
    const details =
      typeof envelope?.details === "object" && envelope?.details !== null
        ? (envelope.details as Record<string, unknown>)
        : {}
    if (response.status === 401) {
      return new NotSignedInError(response.status, code, message, details)
    }
    return new GatewayError(response.status, code, message, details)
  }

  #emit(event: GatewayClientEvent): void {
    for (const listener of this.#listeners) {
      listener(event)
    }
  }
}
