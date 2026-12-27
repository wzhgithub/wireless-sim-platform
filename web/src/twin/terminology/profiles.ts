/**
 * A terminology profile as the console takes one, and the word it gives a term.
 *
 * {@link validateTerminologyProfile} is the guard every vocabulary passes on its way into the
 * console — one the gateway stores, one a person imports, one remembered from an earlier visit.
 * It holds a vocabulary to the contract's own rules (`TerminologyProfile`): a term is kept under
 * one key, a label is kept as the contract keeps it, nothing that names something is blank, and
 * no term but `User` has a label that calls something a user. A vocabulary that breaks one rule
 * is refused as a whole; nothing of it is kept.
 *
 * {@link labelOf} is where a term becomes the word a person reads. It checks the one rule that
 * matters most once more, so that a label that reached the console by another road still cannot
 * call a terminal a user.
 */

import type { TerminologyProfileJson } from "../api/types"
import { BUILTIN_TERMINOLOGY_PROFILES, CANONICAL_PROFILE_ID } from "./builtinProfiles"
import { HUMAN_TERM_KEY, callsSomethingAUser, normalizeLabel, termKey } from "./termKey"

export type TerminologyRejectionCode =
  /** The text is not JSON. */
  | "not_json"
  /** What was offered is not a vocabulary: a field is missing or of the wrong kind. */
  | "not_a_profile"
  /** A name, a term or a label is blank. */
  | "blank"
  /** A term is named under two spellings, which would be kept as one. */
  | "term_spelled_twice"
  /** A term other than `User` has a label that calls something a user. */
  | "user_reserved"

export interface TerminologyRejection {
  readonly code: TerminologyRejectionCode
  /** Where the fault is, when it is in one place: the field, the term or the label, as the vocabulary gave them. */
  readonly detail?: string
}

export type TerminologyValidation =
  | { readonly ok: true; readonly profile: TerminologyProfileJson }
  | { readonly ok: false; readonly rejection: TerminologyRejection }

const refused = (code: TerminologyRejectionCode, detail: string): TerminologyValidation => ({
  ok: false,
  rejection: { code, detail },
})

const FIELDS_OF_A_PROFILE: readonly string[] = ["profile_id", "version", "name"]

/**
 * Reads what was offered as a vocabulary, and answers the profile it is — with its terms under
 * one key and its labels as the contract keeps them — or the one rule it breaks.
 */
export function validateTerminologyProfile(pack: unknown): TerminologyValidation {
  if (typeof pack !== "object" || pack === null || Array.isArray(pack)) {
    return refused("not_a_profile", "vocabulary")
  }
  const record = pack as Readonly<Record<string, unknown>>
  for (const field of FIELDS_OF_A_PROFILE) {
    const value = record[field]
    if (typeof value !== "string") {
      return refused("not_a_profile", field)
    }
    if (value.trim() === "") {
      return refused("blank", field)
    }
  }
  if (record["description"] !== undefined && typeof record["description"] !== "string") {
    return refused("not_a_profile", "description")
  }
  const offered = record["aliases"]
  if (typeof offered !== "object" || offered === null || Array.isArray(offered)) {
    return refused("not_a_profile", "aliases")
  }

  const aliases: (readonly [string, readonly string[]])[] = []
  for (const [term, labels] of Object.entries(offered)) {
    const key = termKey(term)
    if (key === "") {
      return refused("blank", term)
    }
    if (aliases.some(([kept]) => kept === key)) {
      return refused("term_spelled_twice", key)
    }
    if (!Array.isArray(labels)) {
      return refused("not_a_profile", key)
    }
    const kept: string[] = []
    for (const label of labels) {
      if (typeof label !== "string") {
        return refused("not_a_profile", key)
      }
      const normalized = normalizeLabel(label)
      if (normalized.trim() === "") {
        return refused("blank", key)
      }
      // `User` means the person signed in, in every vocabulary. No other term has a label with
      // the word for them, however it is cased or however wide its letters are written.
      if (key !== HUMAN_TERM_KEY && callsSomethingAUser(normalized)) {
        return refused("user_reserved", label)
      }
      kept.push(normalized)
    }
    aliases.push([key, kept])
  }

  return {
    ok: true,
    profile: {
      profile_id: record["profile_id"] as string,
      version: record["version"] as string,
      name: record["name"] as string,
      description: typeof record["description"] === "string" ? record["description"] : "",
      // Built entry by entry, so that a term named `__proto__` is an ordinary property of the
      // table and not the table's prototype.
      aliases: Object.fromEntries(aliases),
    },
  }
}

/** The platform's own vocabulary, which every other falls back on for a term it has no word for. */
const CANONICAL_PROFILE: TerminologyProfileJson =
  BUILTIN_TERMINOLOGY_PROFILES.find((profile) => profile.profile_id === CANONICAL_PROFILE_ID) ?? BUILTIN_TERMINOLOGY_PROFILES[0]

/** The vocabulary's first word for a term, if it has one that keeps the rule of `User`. */
function trustedLabel(profile: TerminologyProfileJson, key: string): string | undefined {
  if (!Object.hasOwn(profile.aliases, key)) {
    return undefined
  }
  const label = profile.aliases[key]?.[0]
  if (label === undefined) {
    return undefined
  }
  return key === HUMAN_TERM_KEY || !callsSomethingAUser(label) ? label : undefined
}

/**
 * The word a person reads for a canonical term: the vocabulary's, else the platform's own, else
 * the caller's `fallback`, else the term as the caller wrote it. The term is found however it is
 * cased, widened or spaced with a character that shows nothing.
 */
export function labelOf(profile: TerminologyProfileJson, term: string, fallback?: string): string {
  const key = termKey(term)
  return trustedLabel(profile, key) ?? trustedLabel(CANONICAL_PROFILE, key) ?? fallback ?? term
}

/**
 * A vocabulary's version as a sequence to compare by: its dot-separated numbers as numbers, so
 * that `1.10.0` follows `1.9.0`; a version that is not all numbers is kept after those, by its text.
 */
export function versionOrder(version: string): readonly [number, readonly number[], string] {
  const parts = version.split(".")
  if (parts.every((part) => /^\d+$/.test(part))) {
    return [0, parts.map(Number), ""]
  }
  return [1, [], version]
}

/** Whether `version` is older than `other`: an earlier sequence of numbers, or a text where the other has numbers. */
export const versionIsOlder = (version: string, other: string): boolean => {
  const [kind, numbers, text] = versionOrder(version)
  const [otherKind, otherNumbers, otherText] = versionOrder(other)
  if (kind !== otherKind) {
    return kind > otherKind
  }
  const least = Math.min(numbers.length, otherNumbers.length)
  for (let index = 0; index < least; index += 1) {
    const mine = numbers[index] ?? 0
    const theirs = otherNumbers[index] ?? 0
    if (mine !== theirs) {
      return mine < theirs
    }
  }
  return numbers.length === otherNumbers.length ? text < otherText : numbers.length < otherNumbers.length
}

/** The key a vocabulary is told apart by: its id without regard to `-` and `_`, or to letter case. */
export function profileKey(profileId: string): string {
  return profileId.toLowerCase().replace(/[-_]/g, "")
}
