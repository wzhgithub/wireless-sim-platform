/**
 * The one key a terminology profile keeps a canonical term under, and the rule that keeps the
 * person signed in the only thing called a user.
 *
 * Both are the contract's own — `wsim.contracts.term_key` and the validator of
 * `TerminologyProfile` in `wsim/contracts/twin.py` — written once more here, so that the console
 * reads a vocabulary and checks one offered to it exactly as the platform does.
 */

/** The canonical term of the person signed in to the platform. */
export const HUMAN_TERM = "User"

/** The word for that person in Chinese. No other term has it anywhere in a label. */
export const HUMAN_WORD = "用户"

/** `user` or `users` standing on its own, in any letter case: a letter on either side makes it another word. */
const STANDALONE_USER = /(?<![a-z])users?(?![a-z])/

/** `text` without the characters that format it and show nothing, as a zero-width space does. */
function withoutFormatCharacters(text: string): string {
  return text.replace(/\p{Cf}/gu, "")
}

/**
 * The key a profile keeps a term under. The term is taken to the Unicode normal form NFKC, which
 * writes fullwidth letters narrow; its format characters are removed; and what is left is
 * stripped and put in lower case. So `User`, `user`, `User` in fullwidth letters and `User`
 * followed by a zero-width space all give `user`.
 */
export function termKey(term: string): string {
  return withoutFormatCharacters(term.normalize("NFKC")).trim().toLowerCase()
}

/** That term's key. */
export const HUMAN_TERM_KEY: string = termKey(HUMAN_TERM)

/** A label as a profile keeps it: in NFKC and without format characters, and otherwise as written. */
export function normalizeLabel(label: string): string {
  return withoutFormatCharacters(label.normalize("NFKC"))
}

/**
 * Whether a label names the person signed in: it has the Chinese word for them anywhere in it,
 * or the English word standing on its own. It belongs to `User` alone — a simulated terminal is
 * a `Terminal Node`, whatever a subject's document calls it.
 */
export function callsSomethingAUser(label: string): boolean {
  const kept = normalizeLabel(label).toLowerCase()
  return kept.includes(HUMAN_WORD) || STANDALONE_USER.test(kept)
}
