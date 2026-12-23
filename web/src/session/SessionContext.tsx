/**
 * The one place in the console that knows who is signed in.
 *
 * {@link SessionProvider} asks the gateway who is signed in when the console
 * mounts, holds the answer, and reacts to what every request the pages send
 * through the client meets: a 401 means nobody is signed in any more, and a dead
 * network means every page must say so and offer to try again. Every page asks
 * this one place — {@link useSession} for the user and the actions,
 * {@link useGatewayClient} for the client its own requests go through.
 */

import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react"
import type { ReactElement, ReactNode } from "react"
import { GatewayClient, GatewayUnreachableError } from "../api/gatewayClient"
import type { SignedInUser } from "../api/gatewayClient"

export interface Session {
  /** The gateway client every page sends its own requests through. */
  readonly client: GatewayClient
  /** The signed-in user, or null when nobody is signed in. An administrator is user.is_admin. */
  readonly user: SignedInUser | null
  /** Whether the console is still finding out who is signed in. */
  readonly resolving: boolean
  /** Whether the gateway could not be reached the last time it was asked. */
  readonly unreachable: boolean
  /**
   * Signs the user in. The typed refusal (a GatewayError) reaches the caller,
   * which shows the user one sentence of its own.
   */
  signIn(username: string, password: string): Promise<void>
  /** Signs the user out; succeeds even when the gateway cannot be reached. */
  signOut(): Promise<void>
  /** Asks the gateway again who is signed in — the way back after "unreachable". */
  retry(): Promise<void>
}

const SessionContext = createContext<Session | null>(null)

export interface SessionProviderProps {
  readonly children: ReactNode
  /** Replaces the browser's fetch — the stand-in for the network in tests. */
  readonly fetch?: typeof fetch
}

export function SessionProvider({ children, fetch: fetchImpl }: SessionProviderProps): ReactElement {
  const [user, setUser] = useState<SignedInUser | null>(null)
  const [resolving, setResolving] = useState(true)
  const [unreachable, setUnreachable] = useState(false)

  const client = useMemo(() => new GatewayClient({ fetch: fetchImpl }), [fetchImpl])

  useEffect(
    () =>
      client.observe((event) => {
        if (event.kind === "unauthorized") {
          setUser(null)
        } else {
          setUnreachable(true)
        }
      }),
    [client],
  )

  const check = useCallback(async (): Promise<void> => {
    setResolving(true)
    try {
      setUser(await client.whoAmI())
      setUnreachable(false)
    } catch (error) {
      if (!(error instanceof GatewayUnreachableError)) {
        // The gateway answered but would not name a user: nobody is signed in.
        setUser(null)
      }
    } finally {
      setResolving(false)
    }
  }, [client])

  useEffect(() => {
    void check()
  }, [check])

  const signIn = useCallback(
    async (username: string, password: string): Promise<void> => {
      const signedIn = await client.signIn(username, password)
      setUser(signedIn)
      setUnreachable(false)
    },
    [client],
  )

  const signOut = useCallback(async (): Promise<void> => {
    try {
      await client.signOut()
    } finally {
      setUser(null)
    }
  }, [client])

  const session = useMemo<Session>(
    () => ({ client, user, resolving, unreachable, signIn, signOut, retry: check }),
    [client, user, resolving, unreachable, signIn, signOut, check],
  )

  return <SessionContext.Provider value={session}>{children}</SessionContext.Provider>
}

/** The session every page asks: who is signed in, and the actions around it. */
export function useSession(): Session {
  const session = useContext(SessionContext)
  if (session === null) {
    throw new Error("useSession must be used inside SessionProvider")
  }
  return session
}

/** The client a page sends its own gateway requests through. */
export function useGatewayClient(): GatewayClient {
  return useSession().client
}
