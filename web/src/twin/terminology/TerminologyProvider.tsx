/**
 * The one place that knows which words the console labels things with.
 *
 * The console opens with the vocabularies the platform ships (`./builtinProfiles.ts`), so it has
 * words before any request is answered; it opens on the plain one (the record's Q12), and the
 * platform's own words are kept as a choice. {@link TerminologyProvider} then asks the gateway for
 * the vocabularies stored for the signed-in user: one the gateway has with the same id takes the
 * place of the console's copy of it unless it is older, and the others are offered beside them. A
 * refusal, or a gateway that cannot be reached, leaves the platform's vocabularies as they are.
 *
 * A person may also import a vocabulary of their own as a JSON file. {@link Terminology.importCustomProfile}
 * checks it against the contract's rules before any of it is kept — above all that no term but
 * `User` calls something a user — and refuses it whole if it breaks one. An imported vocabulary
 * and the one last chosen are remembered in this browser, as the console remembers the colour
 * scheme.
 */

import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react"
import type { ReactElement, ReactNode } from "react"
import { useGatewayClient } from "../../session/SessionContext"
import { fetchTerminologyProfiles } from "../api/twinClient"
import type { TerminologyProfileJson } from "../api/types"
import { BUILTIN_TERMINOLOGY_PROFILES } from "./builtinProfiles"
import { versionIsOlder } from "../../lib/version"
import { labelOf, profileKey, validateTerminologyProfile } from "./profiles"
import type { TerminologyValidation } from "./profiles"

/** How the gateway's stored vocabularies stand: still being read, read, or not to be had. */
export type TerminologyHydration = "loading" | "ready" | "failed"

/** The terminology's way with a canonical term: its label, else the platform's own word, else the caller's. */
export type Word = (term: string, fallback?: string) => string

export interface Terminology {
  /** The id of the vocabulary in use, as that vocabulary is stored. */
  readonly profileId: string
  /** Every vocabulary offered: the platform's own first, then the stored and the imported ones. */
  readonly profiles: readonly TerminologyProfileJson[]
  readonly hydration: TerminologyHydration
  /**
   * The word a person reads for a canonical term, found however the term is cased, widened or
   * spaced with a character that shows nothing.
   */
  readonly t: Word
  /** Chooses the vocabulary to label things with; an id no offered vocabulary has changes nothing. */
  readonly setProfileId: (profileId: string) => void
  /**
   * Imports a vocabulary from a JSON file's text or from what it was read into. Answers the
   * profile taken, or the one rule it breaks; a vocabulary that breaks one is not kept.
   */
  readonly importCustomProfile: (pack: unknown) => TerminologyValidation
}

const TerminologyContext = createContext<Terminology | null>(null)

/** Where the console keeps the vocabulary chosen last, and the ones imported: settings of this browser. */
const CHOSEN_PROFILE_KEY = "wsim.terminology.profile"
const IMPORTED_PROFILES_KEY = "wsim.terminology.imported"

function recall(key: string): string | null {
  try {
    return window.localStorage.getItem(key)
  } catch {
    // This browser does not let the console remember: the console opens with its own words.
    return null
  }
}

function remember(key: string, text: string | null): void {
  try {
    if (text === null) {
      window.localStorage.removeItem(key)
    } else {
      window.localStorage.setItem(key, text)
    }
  } catch {
    // Nothing is kept for the next visit; the choice holds for this page.
  }
}

/** The vocabularies remembered from an earlier visit, each checked again as it is read back. */
function rememberedImports(): TerminologyProfileJson[] {
  let read: unknown
  try {
    read = JSON.parse(recall(IMPORTED_PROFILES_KEY) ?? "[]")
  } catch {
    return []
  }
  if (!Array.isArray(read)) {
    return []
  }
  return read.flatMap((pack: unknown) => {
    const checked = validateTerminologyProfile(pack)
    return checked.ok ? [checked.profile] : []
  })
}

/**
 * The vocabularies offered, each id once; the plain one is always the first. Of two offered under
 * one id, the one with the greater version stands, and of two of one version the one given last:
 * one that was stored or imported takes the place of the console's copy of it, and an imported one
 * the place of a stored one, as it is what the person chose last — unless it is older. The
 * console's copies of the platform's vocabularies were corrected where they disagreed with the
 * glossary and carry a version of their own (U9), so a gateway seeded before that still answers
 * the earlier words under the same id does not put them back.
 */
export function offeredProfiles(
  stored: readonly TerminologyProfileJson[],
  imported: readonly TerminologyProfileJson[],
): readonly TerminologyProfileJson[] {
  const standing = new Map<string, TerminologyProfileJson>()
  for (const profile of [...BUILTIN_TERMINOLOGY_PROFILES, ...stored, ...imported]) {
    const key = profileKey(profile.profile_id)
    const ahead = standing.get(key)
    if (ahead === undefined || !versionIsOlder(profile.version, ahead.version)) {
      standing.set(key, profile)
    }
  }

  // The platform's own come first, in their own order; what replaced one of them stands in its place.
  const offered: TerminologyProfileJson[] = BUILTIN_TERMINOLOGY_PROFILES.map(
    (profile) => standing.get(profileKey(profile.profile_id)) ?? profile,
  )
  const listed = new Set(BUILTIN_TERMINOLOGY_PROFILES.map((profile) => profileKey(profile.profile_id)))
  for (const profile of [...stored, ...imported]) {
    const key = profileKey(profile.profile_id)
    if (!listed.has(key)) {
      offered.push(standing.get(key) ?? profile)
      listed.add(key)
    }
  }
  return offered
}

/** The vocabulary to label things with when none was chosen: the first offered, which is the plain one. */
function firstOffered(profiles: readonly TerminologyProfileJson[]): TerminologyProfileJson {
  return profiles[0] ?? BUILTIN_TERMINOLOGY_PROFILES[0]
}

/** Gives every page the words to label things with, and the way to choose other words. */
export function TerminologyProvider({ children }: { readonly children: ReactNode }): ReactElement {
  const enclosing = useContext(TerminologyContext)
  // Inside another TerminologyProvider — the console's shell may keep one around every page —
  // this one is none: the words chosen in one place are the words used everywhere.
  if (enclosing !== null) {
    return <>{children}</>
  }
  return <VocabularyProvider>{children}</VocabularyProvider>
}

function VocabularyProvider({ children }: { readonly children: ReactNode }): ReactElement {
  const client = useGatewayClient()
  const [chosenId, setChosenId] = useState<string | null>(() => recall(CHOSEN_PROFILE_KEY))
  const [imported, setImported] = useState<TerminologyProfileJson[]>(rememberedImports)
  const [stored, setStored] = useState<TerminologyProfileJson[]>([])
  const [hydration, setHydration] = useState<TerminologyHydration>("loading")

  useEffect(() => {
    let current = true
    fetchTerminologyProfiles(client).then(
      (answer) => {
        if (!current) {
          return
        }
        // Each vocabulary is checked as it arrives, whatever the gateway holds.
        setStored(
          answer.profiles.flatMap((entry) => {
            const checked = validateTerminologyProfile(entry.profile)
            return checked.ok ? [checked.profile] : []
          }),
        )
        setHydration("ready")
      },
      () => {
        if (current) {
          setHydration("failed")
        }
      },
    )
    return () => {
      current = false
    }
  }, [client])

  const profiles = useMemo(() => offeredProfiles(stored, imported), [stored, imported])
  const profile = useMemo(
    () => profiles.find((candidate) => profileKey(candidate.profile_id) === profileKey(chosenId ?? "")) ?? firstOffered(profiles),
    [profiles, chosenId],
  )

  const t = useCallback((term: string, fallback?: string): string => labelOf(profile, term, fallback), [profile])

  const setProfileId = useCallback(
    (profileId: string): void => {
      const chosen = profiles.find((candidate) => profileKey(candidate.profile_id) === profileKey(profileId))
      if (chosen === undefined) {
        return
      }
      setChosenId(chosen.profile_id)
      remember(CHOSEN_PROFILE_KEY, chosen.profile_id)
    },
    [profiles],
  )

  const importCustomProfile = useCallback(
    (pack: unknown): TerminologyValidation => {
      let offered: unknown = pack
      if (typeof pack === "string") {
        try {
          offered = JSON.parse(pack)
        } catch {
          return { ok: false, rejection: { code: "not_json" } }
        }
      }
      const checked = validateTerminologyProfile(offered)
      if (!checked.ok) {
        return checked
      }
      const taken = checked.profile
      const next = [
        ...imported.filter((kept) => profileKey(kept.profile_id) !== profileKey(taken.profile_id)),
        taken,
      ]
      setImported(next)
      setChosenId(taken.profile_id)
      remember(IMPORTED_PROFILES_KEY, JSON.stringify(next))
      remember(CHOSEN_PROFILE_KEY, taken.profile_id)
      return checked
    },
    [imported],
  )

  const terminology = useMemo<Terminology>(
    () => ({ profileId: profile.profile_id, profiles, hydration, t, setProfileId, importCustomProfile }),
    [profile, profiles, hydration, t, setProfileId, importCustomProfile],
  )

  return <TerminologyContext.Provider value={terminology}>{children}</TerminologyContext.Provider>
}

/** The words the console labels things with, and the way to choose other words. */
export function useTerminology(): Terminology {
  const terminology = useContext(TerminologyContext)
  if (terminology === null) {
    throw new Error("useTerminology must be used inside TerminologyProvider")
  }
  return terminology
}
