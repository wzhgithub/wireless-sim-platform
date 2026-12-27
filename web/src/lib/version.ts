/**
 * How a version compares with another. A venue, a scene or a vocabulary is stored under a
 * version, and the newest of several is the one to open — the store lists a venue's versions as
 * text, where `1.10.0` would come before `1.9.0`, and a scene kept under an earlier name names
 * an earlier version than the one the platform ships now.
 */

/** A version as a sequence to compare by: its dot-separated numbers as numbers; a version that is not all numbers is kept after those, by its text. */
export function versionOrder(version: string): readonly [number, readonly number[], string] {
  const parts = version.split(".")
  if (parts.every((part) => /^\d+$/.test(part))) {
    return [0, parts.map(Number), ""]
  }
  return [1, [], version]
}

/** Whether `version` is older than `other`: an earlier sequence of numbers, or a text where the other has numbers. */
export function versionIsOlder(version: string, other: string): boolean {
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

/** The newest of the versions a list of versioned things carries: the one whose version no other's is newer than; the first listed where two share a version. */
export function newestOf<T>(items: readonly T[], versionOf: (item: T) => string): T | null {
  let newest: T | null = null
  for (const item of items) {
    if (newest === null || versionIsOlder(versionOf(newest), versionOf(item))) {
      newest = item
    }
  }
  return newest
}
