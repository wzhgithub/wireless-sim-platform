/**
 * A stand-in for the gateway's network: the documented answers of the routes the
 * console talks to, served by a plain function that replaces the browser's `fetch`
 * in tests. No real gateway and no real network take part — the answers mirror
 * `.scratch/web-ui/step1a-interfaces.md` and `step1b-interfaces.md`, so a test
 * written against this stand-in holds against the gateway itself.
 *
 * Later stages fake their own routes the same way:
 *
 *     gateway.answer("GET", "/api/v1/jobs", () => ({ status: 200, body: [job] }))
 *
 * A handler returning a string `body` answers with that text as-is (to simulate a
 * proxy answering HTML, say); any other body is answered as JSON. Like the gateway,
 * the stand-in refuses a state-changing request that carries no `X-CSRF-Token`
 * header, and `GET /api/v1/health` requires a signed-in user.
 */

import type { GatewayHealth, SignedInUser } from "../api/gatewayClient"

/** One request the console sent, as the stand-in received it. */
export interface FakeRequest {
  readonly method: string
  /** The full path as the client gave it, query string included. */
  readonly path: string
  /** What the client asked the browser to do with cookies ("include" from the console). */
  readonly credentials: RequestCredentials
  readonly headers: Readonly<Record<string, string>>
  /** The JSON body the client sent, parsed; undefined when the request carried none. */
  readonly body: unknown
  /** The status the stand-in answered, or null when no answer arrived (network down). */
  status: number | null
}

/** One answer a route handler gives. */
export interface FakeAnswer {
  readonly status: number
  readonly body?: unknown
  /** Response headers the handler answers with — an ETag checksum, say. */
  readonly headers?: Readonly<Record<string, string>>
}

export type FakeRouteHandler = (request: FakeRequest) => FakeAnswer | Promise<FakeAnswer>

export type FakeSignInResult = "success" | "refused"

const UNAUTHENTICATED = (message: string, details: Record<string, unknown> = {}): FakeAnswer => ({
  status: 401,
  body: { error_code: "UNAUTHENTICATED", message, details },
})

const CSRF_HEADER_NAME = "X-CSRF-Token"

/** The account the stand-in signs in: an ordinary researcher unless told otherwise. */
export function fakeUser(overrides: Partial<SignedInUser> = {}): SignedInUser {
  return {
    user_id: "usr-researcher",
    username: "researcher",
    is_admin: false,
    is_active: true,
    created_at: "2026-12-01T08:00:00Z",
    ...overrides,
  }
}

/** The account the stand-in signs in when a test needs an administrator. */
export function fakeAdmin(overrides: Partial<SignedInUser> = {}): SignedInUser {
  return fakeUser({ user_id: "usr-admin", username: "admin", is_admin: true, ...overrides })
}

export class FakeGateway {
  /** Every request the console sent, in order. */
  readonly requests: FakeRequest[] = []

  /** The account POST /api/v1/auth/sign-in admits. */
  readonly account: SignedInUser

  /** Who GET /api/v1/auth/me answers for right now; a sign-in sets it, a sign-out clears it. */
  currentUser: SignedInUser | null

  /** What POST /api/v1/auth/sign-in answers. */
  signInResult: FakeSignInResult = "success"

  /** When true, every request dies the way a browser network failure does. */
  down = false

  /** Every answer waits this many milliseconds first, so tests can observe in-flight states. */
  latencyMs = 0

  /** What GET /api/v1/health answers for a signed-in user. */
  healthResponse: GatewayHealth = {
    status: "ok",
    host_arch: "arm64",
    gpu_model: null,
    gpu_worker_slots: 1,
  }

  readonly #routes = new Map<string, FakeRouteHandler>()

  constructor(account: SignedInUser = fakeUser()) {
    this.account = account
    this.currentUser = account

    this.answer("POST", "/api/v1/auth/sign-in", () => {
      if (this.signInResult === "refused") {
        // The gateway deliberately answers every refusal with this one message.
        return UNAUTHENTICATED("sign-in failed: the username and password do not name an active account")
      }
      this.currentUser = this.account
      return { status: 200, body: { user: this.account } }
    })
    this.answer("POST", "/api/v1/auth/sign-out", () => {
      const user = this.currentUser
      if (user === null) {
        return UNAUTHENTICATED("nobody is signed in")
      }
      this.currentUser = null
      return { status: 200, body: user }
    })
    this.answer("GET", "/api/v1/auth/me", () =>
      this.currentUser === null
        ? UNAUTHENTICATED("nobody is signed in")
        : { status: 200, body: this.currentUser },
    )
    this.answer("GET", "/api/v1/health", () =>
      this.currentUser === null
        ? UNAUTHENTICATED("nobody is signed in")
        : { status: 200, body: this.healthResponse },
    )
  }

  /** The function a test hands to the console in place of the browser's fetch. */
  readonly fetch: typeof fetch = (input, init) => this.respond(input, init)

  /** Registers (or replaces) the answer of one route; `path` is matched without its query. */
  answer(method: string, path: string, handler: FakeRouteHandler): void {
    const pathname = new URL(path, "https://console.local").pathname
    this.#routes.set(`${method.toUpperCase()} ${pathname}`, handler)
  }

  /** Makes POST /api/v1/auth/sign-in refuse, the way a wrong credential does. */
  refuseSignIn(): void {
    this.signInResult = "refused"
  }

  /** Cuts the network the way a browser reports it. */
  goDown(): void {
    this.down = true
  }

  private async respond(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
    const method = (init?.method ?? (typeof input === "object" && "method" in input ? input.method : "GET")).toUpperCase()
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
    } else if (typeof init?.body === "object" && init.body !== null) {
      // A multipart body (the measured-data upload's FormData, say) is kept as
      // it was handed over, so a test can read its parts back.
      body = init.body
    }
    const request: FakeRequest = {
      method,
      path,
      credentials: init?.credentials ?? "same-origin",
      headers,
      body,
      status: null,
    }
    this.requests.push(request)
    if (this.latencyMs > 0) {
      await new Promise((resolve) => setTimeout(resolve, this.latencyMs))
    }
    if (this.down) {
      throw new TypeError("Failed to fetch")
    }
    const csrf = headers[CSRF_HEADER_NAME] ?? ""
    if (method !== "GET" && csrf === "") {
      request.status = 401
      return this.json(
        UNAUTHENTICATED("a state-changing request must carry the X-CSRF-Token header", {
          reason: "csrf_header_missing",
          header: CSRF_HEADER_NAME,
        }),
      )
    }
    const url = new URL(path, "https://console.local")
    const handler = this.#routes.get(`${method} ${url.pathname}`)
    const answer = handler === undefined
      ? { status: 404, body: { error_code: "RESOURCE_NOT_FOUND", message: `the stand-in gateway serves no ${method} ${url.pathname}`, details: {} } }
      : await handler(request)
    request.status = answer.status
    return this.json(answer)
  }

  private json(answer: FakeAnswer): Response {
    if (typeof answer.body === "string") {
      return new Response(answer.body, { status: answer.status, headers: answer.headers })
    }
    return new Response(answer.body === undefined ? undefined : JSON.stringify(answer.body), {
      status: answer.status,
      headers: { "Content-Type": "application/json", ...answer.headers },
    })
  }
}
