/**
 * The 用户 pages' routes over the gateway client, and one way to read the
 * refusals those routes answer: the page shows its own Chinese sentence and
 * keeps the gateway's English text as detail. The shapes mirror
 * `wsim/contracts/gateway_api.py`: a token's value is answered exactly once,
 * at creation, and never stored.
 */

import { GatewayError } from "../../api/gatewayClient"
import type { GatewayClient, SignedInUser } from "../../api/gatewayClient"

/** One access token as the API answers it: never its digest, never its value. */
export interface AccessTokenRecord {
  readonly token_id: string
  readonly user_id: string
  readonly name: string
  readonly created_at: string
  readonly last_used_at: string | null
  readonly revoked_at: string | null
}

/** A token just created: its record, and the value shown once. */
export interface AccessTokenCreated {
  readonly token: AccessTokenRecord
  readonly value: string
}

/** One refusal, as the page renders it: its own sentence, and the gateway's text. */
export interface Refusal {
  readonly text: string
  readonly detail: string | null
}

/** The `details.reason` a gateway refusal carries, or "" when it names none. */
export function refusalReason(error: GatewayError): string {
  const reason = error.details["reason"]
  return typeof reason === "string" ? reason : ""
}

/** Wraps a caught refusal: the page's own sentence for it, and the gateway's text as detail. */
export function refusalOf(caught: unknown, sentence: (reason: string) => string): Refusal {
  if (caught instanceof GatewayError) {
    const reason = refusalReason(caught)
    return { text: sentence(reason), detail: caught.message === "" ? null : caught.message }
  }
  return { text: sentence(""), detail: null }
}

/** GET /api/v1/users — every account, ordered by username. */
export async function listUsers(client: GatewayClient): Promise<SignedInUser[]> {
  return client.request<SignedInUser[]>("GET", "/api/v1/users")
}

export interface NewUser {
  readonly username: string
  readonly password: string
  readonly isAdmin: boolean
}

/** POST /api/v1/users — an administrator opens an account. */
export async function createUser(client: GatewayClient, input: NewUser): Promise<SignedInUser> {
  return client.request<SignedInUser>("POST", "/api/v1/users", {
    username: input.username,
    password: input.password,
    is_admin: input.isAdmin,
  })
}

export interface UserPatch {
  readonly password?: string
  readonly isActive?: boolean
  readonly isAdmin?: boolean
}

/** PATCH /api/v1/users/{user_id} — one account's password, state, or role. */
export async function patchUser(client: GatewayClient, userId: string, patch: UserPatch): Promise<SignedInUser> {
  const body: Record<string, unknown> = {}
  if (patch.password !== undefined) {
    body["password"] = patch.password
  }
  if (patch.isActive !== undefined) {
    body["is_active"] = patch.isActive
  }
  if (patch.isAdmin !== undefined) {
    body["is_admin"] = patch.isAdmin
  }
  return client.request<SignedInUser>("PATCH", `/api/v1/users/${userId}`, body)
}

/** GET /api/v1/users/{user_id}/access-tokens — a user's tokens, revoked ones included, newest first. */
export async function listAccessTokens(client: GatewayClient, userId: string): Promise<AccessTokenRecord[]> {
  return client.request<AccessTokenRecord[]>("GET", `/api/v1/users/${userId}/access-tokens`)
}

/** POST /api/v1/users/{user_id}/access-tokens — one token; its value is answered once. */
export async function createAccessToken(
  client: GatewayClient,
  userId: string,
  name: string,
): Promise<AccessTokenCreated> {
  return client.request<AccessTokenCreated>("POST", `/api/v1/users/${userId}/access-tokens`, { name })
}

/** DELETE /api/v1/access-tokens/{token_id} — one token stops authenticating at once. */
export async function revokeAccessToken(client: GatewayClient, tokenId: string): Promise<AccessTokenRecord> {
  return client.request<AccessTokenRecord>("DELETE", `/api/v1/access-tokens/${tokenId}`)
}
