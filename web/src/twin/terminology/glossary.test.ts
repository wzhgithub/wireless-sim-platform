/**
 * Every vocabulary the console ships is read against `GLOSSARY.md` itself: the file is the
 * authority on what a thing is called and what a name belongs to, so the test takes its terms
 * from there rather than from a list of its own.
 *
 * A vocabulary maps a subject's own words onto the canonical terms, so a subject's word for a
 * base station — `服务站`, `接入基站` — belongs under `Base Station`. A name the glossary lists as
 * one to avoid is kept out of every pack, even where a subject uses it for the thing it names:
 * `gNB` and `UE` are filed by none, since the glossary asks the console to avoid them (the
 * record's U9). What makes a vocabulary disagree with the glossary is a word filed under a term
 * whose thing it does not name: a blockage by a building filed as a `Logical Link`, the ratio of
 * signal to interference and noise filed as a received power, or the name of one term filed under
 * another.
 */

import { beforeAll, describe, expect, it } from "vitest"
import { BUILTIN_TERMINOLOGY_PROFILES, CANONICAL_TERMS, PLAIN_PROFILE_ID } from "./builtinProfiles"
import { termKey } from "./termKey"

/** One term of the glossary, as this test reads it. */
interface GlossaryTerm {
  readonly name: string
  /** The term's name in Chinese, where the glossary gives one. */
  readonly chinese: string | null
  /** The names the glossary says to avoid for it, without the words in brackets that say why. */
  readonly avoid: readonly string[]
}

/**
 * The glossary of the repository, read from the folder the test command runs in — the console's
 * folder, whose parent holds `GLOSSARY.md`.
 */
async function glossaryText(): Promise<string> {
  const fs = (await import(["node", "fs"].join(":"))) as { readFileSync(path: string, encoding: string): string }
  return fs.readFileSync("../GLOSSARY.md", "utf8")
}

/** `Heatmap (its drawing)` and `serving cell (for the node)` name the word and then say why: the word alone is what a vocabulary could reach for. */
const withoutReason = (word: string): string => word.replace(/\s*\(.*\)\s*$/, "").trim()

/** Every term of `GLOSSARY.md`: its name, its Chinese name and the names it avoids. */
export function readGlossary(text: string): readonly GlossaryTerm[] {
  const terms: GlossaryTerm[] = []
  const entry = /\*\*([^*\n]+?)\*\*:\n([^\n]*)\n(?:_Avoid_: ([^\n]*)\n)?/g
  for (const match of text.matchAll(entry)) {
    const [, whole] = match
    if (whole === undefined) {
      continue
    }
    const named = /^([A-Za-z][A-Za-z -]*?)(?: \(([^)]+)\))?$/.exec(whole.trim())
    terms.push({
      name: named?.[1]?.trim() ?? whole.trim(),
      chinese: named?.[2] ?? null,
      avoid: (match[3] ?? "").split(",").map(withoutReason).filter((word) => word !== ""),
    })
  }
  return terms
}

const sameWord = (left: string, right: string): boolean => left.trim().toLowerCase() === right.trim().toLowerCase()

/** The words of a few things the glossary distinguishes, which a vocabulary has filed under the wrong term. */
const A_PROPAGATION_PATH_OR_A_BLOCKAGE = ["直视", "视距", "楼宇遮挡", "建筑遮挡", "传播路径", "遮挡路径", "无线传播路径", "无线路径"]
const A_RATIO_OR_A_LOSS = ["SINR", "RSRQ", "信噪比", "信噪干扰比", "传播损耗", "耦合损耗", "路损"]
const A_CELL_OR_A_STATION = ["服务小区", "服务基站"]

/**
 * The names the glossary says to avoid, in the Chinese a pack could reach for them. The glossary's
 * lists are in English and the packs are written in Chinese, so without these readings the
 * comparison cannot see 资源块 filed for a Physical Resource Block, 吞吐量 for an Effective
 * Throughput or a heatmap for a Coverage Field. Each key is the glossary's own name, with the
 * qualifier it gives it: a name read "(alone)" is avoided as the bare word — a subject's compound
 * that says what it is, `NR PRB 资源块`, is not the bare word — and any other is avoided also as
 * the end of a longer word, since Chinese builds a thing's name on the word for the thing.
 */
const AVOIDED_IN_CHINESE: Readonly<Record<string, readonly string[]>> = {
  "Resource block (alone)": ["资源块"],
  "throughput (alone)": ["吞吐量"],
  "Heatmap (its drawing)": ["热图", "热力图"],
  "propagation map": ["传播场"],
  "Load": ["负载"],
}

/** Whether a word a pack files is a name the glossary says to avoid, read in Chinese; the name it refuses, or null. */
function avoidedNameInChinese(alias: string): string | null {
  const word = alias.trim()
  for (const [name, readings] of Object.entries(AVOIDED_IN_CHINESE)) {
    const bare = /\(alone\)$/.test(name)
    if (readings.some((reading) => (bare ? word === reading : word.endsWith(reading)))) {
      return name
    }
  }
  return null
}

describe("the vocabularies the console ships, read against GLOSSARY.md", () => {
  let glossary: readonly GlossaryTerm[] = []
  beforeAll(async () => {
    glossary = readGlossary(await glossaryText())
  })

  it("finds the glossary, and its terms with the names they avoid", () => {
    expect(glossary.length).toBeGreaterThan(40)
    const link = glossary.find((term) => term.name === "Logical Link")
    const station = glossary.find((term) => term.name === "Base Station")
    const serving = glossary.find((term) => term.name === "Serving Base Station")
    expect(link?.chinese).toBe("逻辑链路")
    expect(station?.avoid).toContain("gNB")
    // The reason in brackets is left out of the name: the word is what a vocabulary could reach for.
    expect(serving?.avoid).toEqual(["Parent node", "anchor", "attached station", "serving cell"])
  })

  it.each(BUILTIN_TERMINOLOGY_PROFILES.map((profile) => [profile.profile_id, profile] as const))(
    "%s files no word under a term whose thing it does not name",
    (_id, profile) => {
      for (const term of CANONICAL_TERMS) {
        const key = termKey(term)
        const own = glossary.find((item) => termKey(item.name) === key)
        for (const alias of profile.aliases[key] ?? []) {
          // The name of one term is never filed under another: a Serving Base Station is not a Cell
          // Handover, and a Realtime Event is not a Realtime Ingest.
          const elsewhere = glossary.filter(
            (item) => item !== own && ((item.chinese !== null && sameWord(alias, item.chinese)) || sameWord(alias, item.name)),
          )
          expect(elsewhere.map((item) => item.name), `${profile.profile_id} files "${alias}" under ${term}`).toEqual([])
          if (key === "logical link") {
            // A Logical Link is a communication relationship between two radio interfaces; whether a
            // wave reaches a terminal directly or a building stands on its way is a property of the
            // propagation, and the glossary keeps the link apart from what is physical.
            expect(A_PROPAGATION_PATH_OR_A_BLOCKAGE, `${profile.profile_id} files "${alias}" under ${term}`).not.toContain(alias)
          }
          if (key === "rx_power_dbm") {
            // The received power is a quantity of its own: the ratio of the signal to the interference
            // and the noise, and the loss on the way, are other quantities, and neither is a power.
            expect(A_RATIO_OR_A_LOSS, `${profile.profile_id} files "${alias}" under ${term}`).not.toContain(alias)
          }
          if (key === "cell handover") {
            // A handover moves a terminal from the cell one station carries to another; the cell and
            // the station are what it moves between, and not the move.
            expect(A_CELL_OR_A_STATION, `${profile.profile_id} files "${alias}" under ${term}`).not.toContain(alias)
          }
        }
      }
    },
  )

  it.each(BUILTIN_TERMINOLOGY_PROFILES.map((profile) => [profile.profile_id, profile] as const))(
    "%s files no name the glossary says to avoid, under any term",
    (_id, profile) => {
      // A subject's own word for a thing is kept where it names the thing, but not when it is a
      // name the glossary says to avoid: `gNB` and `UE` are not filed by any pack, whatever a
      // subject calls a base station or a terminal. The glossary's lists are in English, and the
      // words the packs are written in are read against it in Chinese as well.
      const avoided = new Set(glossary.flatMap((term) => term.avoid.map((word) => word.trim().toLowerCase())))
      const filed = Object.values(profile.aliases).flatMap((aliases) => aliases.map((alias) => alias.trim()))
      expect(filed.filter((alias) => avoided.has(alias.toLowerCase()))).toEqual([])
      expect(filed.filter((alias) => avoidedNameInChinese(alias) !== null)).toEqual([])
    },
  )

  it("reads the Chinese names to avoid off the glossary: each is the reading of a name the glossary lists", () => {
    const listed = new Set(glossary.flatMap((term) => term.avoid.map((word) => word.trim().toLowerCase())))
    // A key keeps the glossary's qualifier, which the reading of the name depends on.
    expect(Object.keys(AVOIDED_IN_CHINESE).filter((name) => !listed.has(withoutReason(name).toLowerCase()))).toEqual([])
  })

  it("names each thing in the plain words of the record's Q12: a base station, a terminal, a pedestrian, a vehicle, a robot dog", () => {
    const plain = BUILTIN_TERMINOLOGY_PROFILES.find((profile) => profile.profile_id === PLAIN_PROFILE_ID)
    expect(plain?.aliases[termKey("Base Station")]).toEqual(["基站"])
    expect(plain?.aliases[termKey("Terminal Node")]).toEqual(["终端"])
    // Where the glossary gives a term a name in Chinese, the plain words use it, so that the two
    // choices of the terminology differ in plainness and never in what a thing is called.
    for (const term of CANONICAL_TERMS) {
      const chinese = glossary.find((item) => termKey(item.name) === termKey(term))?.chinese
      const word = plain?.aliases[termKey(term)]?.[0]
      if (chinese !== undefined && chinese !== null && word !== undefined && GLOSSARY_WORDS_PLAIN_ENOUGH.has(term)) {
        expect(word).toBe(chinese)
      }
    }
  })
})

/** The terms whose Chinese name in the glossary is already a plain word, which the plain vocabulary keeps as it is. */
const GLOSSARY_WORDS_PLAIN_ENOUGH = new Set([
  "Digital Twin",
  "Live Site",
  "Cell Handover",
  "Interference Coupling",
  "Effective Throughput",
  "Physical Resource Block",
  "Coverage Field",
  "Twin Snapshot",
  "ConfidenceLevel",
])
