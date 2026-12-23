import { describe, expect, it } from "vitest"
import { FakeGateway, fakeAdmin, fakeUser } from "../testing/fakeGateway"
import type { FakeRequest } from "../testing/fakeGateway"
import {
  GatewayClient,
  GatewayError,
  GatewayUnreachableError,
  isNotSignedIn,
} from "./gatewayClient"

/** The one request the stand-in received for a path, or the test fails loudly. */
function sent(gateway: FakeGateway, path: string): FakeRequest {
  const request = gateway.requests.find((candidate) => candidate.path === path)
  if (request === undefined) {
    throw new Error(`the console never sent ${path}`)
  }
  return request
}

async function rejectionOf(promise: Promise<unknown>): Promise<unknown> {
  try {
    await promise
  } catch (error) {
    return error
  }
  throw new Error("the promise did not reject")
}

describe("GatewayClient", () => {
  it("sends every request with its credentials included, so the session cookie travels", async () => {
    const gateway = new FakeGateway(fakeUser())
    const client = new GatewayClient({ fetch: gateway.fetch })

    await client.signIn("researcher", "password-123")
    await client.whoAmI()
    await client.health()

    expect(sent(gateway, "/api/v1/auth/sign-in").credentials).toBe("include")
    expect(sent(gateway, "/api/v1/auth/me").credentials).toBe("include")
    expect(sent(gateway, "/api/v1/health").credentials).toBe("include")
  })

  it("sends the CSRF header on a state-changing request and its JSON body", async () => {
    const gateway = new FakeGateway(fakeUser())
    const client = new GatewayClient({ fetch: gateway.fetch })

    await client.signIn("researcher", "password-123")

    const signIn = sent(gateway, "/api/v1/auth/sign-in")
    expect(signIn.method).toBe("POST")
    expect(signIn.headers["X-CSRF-Token"]).toBeTruthy()
    expect(signIn.body).toEqual({ username: "researcher", password: "password-123" })
  })

  it("signs in and answers the signed-in user", async () => {
    const gateway = new FakeGateway(fakeAdmin())
    const client = new GatewayClient({ fetch: gateway.fetch })

    await expect(client.signIn("admin", "password-123")).resolves.toEqual(fakeAdmin())
  })

  it("signs out", async () => {
    const gateway = new FakeGateway(fakeUser())
    const client = new GatewayClient({ fetch: gateway.fetch })
    await client.signIn("researcher", "password-123")

    await expect(client.signOut()).resolves.toBeUndefined()

    expect(sent(gateway, "/api/v1/auth/sign-out").method).toBe("POST")
    expect(sent(gateway, "/api/v1/auth/sign-out").headers["X-CSRF-Token"]).toBeTruthy()
  })

  it("asks the gateway who is signed in, and learns when nobody is", async () => {
    const gateway = new FakeGateway(fakeUser())
    const client = new GatewayClient({ fetch: gateway.fetch })
    await expect(client.whoAmI()).resolves.toEqual(fakeUser())

    gateway.currentUser = null
    const error = await rejectionOf(client.whoAmI())
    expect(isNotSignedIn(error)).toBe(true)
  })

  it("asks the gateway for its health", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.healthResponse = { status: "ok", host_arch: "aarch64", gpu_model: "DGX Spark", gpu_worker_slots: 4 }
    const client = new GatewayClient({ fetch: gateway.fetch })

    await expect(client.health()).resolves.toEqual(gateway.healthResponse)
  })

  it("turns every refusal into one typed error carrying the gateway's error code, message and details", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.answer("GET", "/api/v1/auth/me", () => ({
      status: 423,
      body: { error_code: "ACCOUNT_LOCKED", message: "the account is locked", details: { reason: "locked_out" } },
    }))
    const client = new GatewayClient({ fetch: gateway.fetch })

    const error = await rejectionOf(client.whoAmI())

    expect(error).toBeInstanceOf(GatewayError)
    const refusal = error as GatewayError
    expect(refusal.status).toBe(423)
    expect(refusal.code).toBe("ACCOUNT_LOCKED")
    expect(refusal.message).toBe("the account is locked")
    expect(refusal.details).toEqual({ reason: "locked_out" })
  })

  it("distinguishes not being signed in from every other refusal", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.answer("GET", "/api/v1/users", () => ({
      status: 403,
      body: { error_code: "FORBIDDEN", message: "an administrator's alone", details: {} },
    }))
    const client = new GatewayClient({ fetch: gateway.fetch })

    gateway.currentUser = null
    const notSignedIn = await rejectionOf(client.whoAmI())
    expect(isNotSignedIn(notSignedIn)).toBe(true)

    const forbidden = await rejectionOf(client.request("GET", "/api/v1/users"))
    expect(isNotSignedIn(forbidden)).toBe(false)
    expect(forbidden).toBeInstanceOf(GatewayError)
  })

  it("reports the gateway as unreachable when no answer arrives at all", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.goDown()
    const client = new GatewayClient({ fetch: gateway.fetch })

    const error = await rejectionOf(client.whoAmI())

    expect(error).toBeInstanceOf(GatewayUnreachableError)
    const unreachable = error as GatewayUnreachableError
    expect(unreachable.status).toBe(0)
    expect(unreachable.code).toBe("")
    expect(isNotSignedIn(error)).toBe(false)
  })

  it("carries a refusal whose body is not the gateway's envelope as a typed error all the same", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.answer("GET", "/api/v1/auth/me", () => ({
      status: 502,
      body: "<html>the proxy broke</html>",
    }))
    const client = new GatewayClient({ fetch: gateway.fetch })

    const error = await rejectionOf(client.whoAmI())

    expect(error).toBeInstanceOf(GatewayError)
    const refusal = error as GatewayError
    expect(refusal.status).toBe(502)
    expect(refusal.code).toBe("")
    expect(refusal.message).toContain("502")
  })

  it("carries even a malformed success answer as one typed error", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.answer("GET", "/api/v1/auth/me", () => ({
      status: 200,
      body: "this is not the user shape",
    }))
    const client = new GatewayClient({ fetch: gateway.fetch })

    const error = await rejectionOf(client.whoAmI())

    expect(error).toBeInstanceOf(GatewayError)
    expect((error as GatewayError).status).toBe(200)
    expect(isNotSignedIn(error)).toBe(false)
  })

  it("tells an observer when a request was refused as not signed in or the gateway became unreachable", async () => {
    const gateway = new FakeGateway(fakeUser())
    const client = new GatewayClient({ fetch: gateway.fetch })
    const events: string[] = []
    client.observe((event) => {
      events.push(event.kind)
    })

    gateway.currentUser = null
    await rejectionOf(client.whoAmI())
    gateway.goDown()
    await rejectionOf(client.whoAmI())

    expect(events).toEqual(["unauthorized", "unreachable"])
  })
})
