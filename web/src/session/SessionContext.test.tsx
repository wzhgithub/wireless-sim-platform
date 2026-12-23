import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { useState } from "react"
import type { ReactElement } from "react"
import { FakeGateway, fakeAdmin, fakeUser } from "../testing/fakeGateway"
import { GatewayClient } from "../api/gatewayClient"
import { SessionProvider, useGatewayClient, useSession } from "./SessionContext"
import type { Session } from "./SessionContext"

/** Renders the session state as text, so a test observes what a page would see. */
function SessionProbe(): ReactElement {
  const session = useSession()
  const [lastError, setLastError] = useState("")
  return (
    <div>
      <p>user: {session.user?.username ?? "none"}</p>
      <p>resolving: {String(session.resolving)}</p>
      <p>unreachable: {String(session.unreachable)}</p>
      <p>error: {lastError}</p>
      <button
        type="button"
        onClick={() => {
          session.signIn("researcher", "password-123").catch((error: unknown) => {
            setLastError(error instanceof Error ? error.name : "unknown")
          })
        }}
      >
        do-sign-in
      </button>
      <button
        type="button"
        onClick={() => {
          void session.signOut()
        }}
      >
        do-sign-out
      </button>
      <button
        type="button"
        onClick={() => {
          void session.retry()
        }}
      >
        do-retry
      </button>
    </div>
  )
}

/** A page that sends one request of its own through the console's client. */
function ClientProbe(): ReactElement {
  const client = useGatewayClient()
  const [outcome, setOutcome] = useState("")
  return (
    <div>
      <p>outcome: {outcome}</p>
      <button
        type="button"
        onClick={() => {
          client.whoAmI().then(
            () => setOutcome("signed-in"),
            (error: unknown) => setOutcome(error instanceof Error ? error.name : "unknown"),
          )
        }}
      >
        call-who-am-i
      </button>
    </div>
  )
}

function renderSession(gateway: FakeGateway): void {
  render(
    <SessionProvider fetch={gateway.fetch}>
      <SessionProbe />
      <ClientProbe />
    </SessionProvider>,
  )
}

describe("SessionProvider", () => {
  it("asks the gateway who is signed in when it mounts, and names the user", async () => {
    renderSession(new FakeGateway(fakeUser()))
    expect(screen.getByText("resolving: true")).toBeDefined()
    expect(screen.getByText("user: none")).toBeDefined()

    await waitFor(() => expect(screen.getByText("resolving: false")).toBeDefined())
    expect(screen.getByText("user: researcher")).toBeDefined()
    expect(screen.getByText("unreachable: false")).toBeDefined()
  })

  it("sees nobody when the gateway says nobody is signed in", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.currentUser = null
    renderSession(gateway)

    await waitFor(() => expect(screen.getByText("resolving: false")).toBeDefined())
    expect(screen.getByText("user: none")).toBeDefined()
    expect(screen.getByText("unreachable: false")).toBeDefined()
  })

  it("signs in and names the user; a refused sign-in leaves nobody signed in and reports the refusal", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    gateway.currentUser = null
    renderSession(gateway)
    await waitFor(() => expect(screen.getByText("resolving: false")).toBeDefined())

    await user.click(screen.getByRole("button", { name: "do-sign-in" }))
    await waitFor(() => expect(screen.getByText("user: researcher")).toBeDefined())

    gateway.refuseSignIn()
    gateway.currentUser = null
    await user.click(screen.getByRole("button", { name: "do-sign-in" }))
    await waitFor(() => expect(screen.getByText("user: none")).toBeDefined())
    expect(screen.getByText("error: NotSignedInError")).toBeDefined()
  })

  it("signs out", async () => {
    const user = userEvent.setup()
    renderSession(new FakeGateway(fakeAdmin()))
    await waitFor(() => expect(screen.getByText("user: admin")).toBeDefined())

    await user.click(screen.getByRole("button", { name: "do-sign-out" }))
    await waitFor(() => expect(screen.getByText("user: none")).toBeDefined())
  })

  it("a 401 from any request the pages send makes the signed-in user none", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    renderSession(gateway)
    await waitFor(() => expect(screen.getByText("user: researcher")).toBeDefined())

    // The session ends behind the console's back (it expired at the gateway, say).
    gateway.currentUser = null
    await user.click(screen.getByRole("button", { name: "call-who-am-i" }))

    await waitFor(() => expect(screen.getByText("user: none")).toBeDefined())
    expect(screen.getByText("outcome: NotSignedInError")).toBeDefined()
  })

  it("reports that the gateway cannot be reached, and retry recovers", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    gateway.goDown()
    renderSession(gateway)
    await waitFor(() => expect(screen.getByText("unreachable: true")).toBeDefined())
    expect(screen.getByText("user: none")).toBeDefined()

    gateway.down = false
    await user.click(screen.getByRole("button", { name: "do-retry" }))

    await waitFor(() => expect(screen.getByText("user: researcher")).toBeDefined())
    expect(screen.getByText("unreachable: false")).toBeDefined()
    expect(screen.getByText("resolving: false")).toBeDefined()
  })

  it("signing in clears the unreachable state, because the gateway answered", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    gateway.currentUser = null
    gateway.goDown()
    renderSession(gateway)
    await waitFor(() => expect(screen.getByText("unreachable: true")).toBeDefined())

    gateway.down = false
    await user.click(screen.getByRole("button", { name: "do-sign-in" }))

    await waitFor(() => expect(screen.getByText("user: researcher")).toBeDefined())
    expect(screen.getByText("unreachable: false")).toBeDefined()
  })

  it("a useSession outside the provider says so", () => {
    expect(() => render(<SessionProbe />)).toThrow(/SessionProvider/)
  })

  it("carries the gateway client for the pages", () => {
    let seen: Session | undefined
    const Carrier = (): ReactElement => {
      const session = useSession()
      seen ??= session
      return <p>client: {String(session.client !== undefined)}</p>
    }
    render(
      <SessionProvider fetch={new FakeGateway(fakeUser()).fetch}>
        <Carrier />
      </SessionProvider>,
    )
    expect(screen.getByText("client: true")).toBeDefined()
    const observed: Session | undefined = seen
    expect(observed?.client).toBeInstanceOf(GatewayClient)
  })
})
