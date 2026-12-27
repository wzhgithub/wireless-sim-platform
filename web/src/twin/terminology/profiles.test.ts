import { describe, expect, it } from "vitest"
import type { TerminologyProfileJson } from "../api/types"
import { BUILTIN_TERMINOLOGY_PROFILES, CANONICAL_PROFILE_ID, CANONICAL_TERMS, PLAIN_PROFILE_ID } from "./builtinProfiles"
import { versionIsOlder } from "../../lib/version"
import { labelOf, validateTerminologyProfile } from "./profiles"
import { termKey } from "./termKey"

/** Every vocabulary the console ships, the plain one first; and the five the design's table names after it. */
const SHIPPED_IDS = ["plain-chinese", "canonical", "campus-binjiang", "lab-workbench", "subject-4-3gpp", "high-speed-hetero"]
const shipped = (profileId: string): TerminologyProfileJson => {
  const profile = BUILTIN_TERMINOLOGY_PROFILES.find((candidate) => candidate.profile_id === profileId)
  if (profile === undefined) {
    throw new Error(`no vocabulary shipped as ${profileId}`)
  }
  return profile
}

/** A custom vocabulary that breaks none of the contract's rules. */
function subjectPack(overrides: Partial<Record<string, unknown>> = {}): Record<string, unknown> {
  return {
    profile_id: "subject-seven",
    version: "1.0.0",
    name: "课题七",
    description: "",
    aliases: {
      "terminal node": ["感知节点"],
      "base station": ["汇聚点"],
      run: ["一轮"],
      user: ["值班研究员"],
    },
    ...overrides,
  }
}

describe("the vocabularies the platform ships", () => {
  it("are the plain one, then the five the design names, under the ids the platform stores them", () => {
    expect(BUILTIN_TERMINOLOGY_PROFILES.map((profile) => profile.profile_id)).toEqual(SHIPPED_IDS)
    // The console opens on the plain words, and the platform's own are kept as the other choice.
    expect(BUILTIN_TERMINOLOGY_PROFILES[0]?.profile_id).toBe(PLAIN_PROFILE_ID)
    expect(shipped(CANONICAL_PROFILE_ID).name).toBe("平台规范")
  })

  it("each name all forty canonical terms, under the contract's key", () => {
    const keys = CANONICAL_TERMS.map(termKey)
    expect(keys).toHaveLength(40)
    expect(new Set(keys).size).toBe(40)
    for (const profile of BUILTIN_TERMINOLOGY_PROFILES) {
      expect(Object.keys(profile.aliases).sort()).toEqual([...keys].sort())
      for (const key of keys) {
        expect(profile.aliases[key]?.[0]).toBeTruthy()
      }
    }
  })

  it("each passes the guard that keeps a terminal from being called a user", () => {
    for (const profile of BUILTIN_TERMINOLOGY_PROFILES) {
      expect(validateTerminologyProfile(profile)).toEqual({ ok: true, profile })
    }
  })
})

describe("the label a vocabulary gives a term", () => {
  const canonical = shipped(CANONICAL_PROFILE_ID)
  const campus = shipped("campus-binjiang")

  it("is the vocabulary's first word for the term", () => {
    expect(labelOf(campus, "Terminal Node")).toBe("终端(步行/车载/摄像头)")
    expect(labelOf(canonical, "Ｔｅｒｍｉｎａｌ\u200b \u2060ＮＯＤＥ")).toBe("Terminal Node (终端节点)")
    // A blockage by a building is not a Logical Link, and a station is not a handover: the words
    // the design's table filed under the wrong term are gone from the console's copy of the pack.
    expect(campus.aliases["logical link"]).not.toContain("楼宇遮挡")
    expect(campus.aliases["cell handover"]).not.toContain("服务基站")
    expect(campus.aliases["rx_power_dbm"]).toEqual(["RSRP"])
  })

  it("is the platform's own word where the vocabulary has none for the term", () => {
    const sparse = validateTerminologyProfile({ ...subjectPack(), aliases: { run: ["一轮"] } })
    if (!sparse.ok) {
      throw new Error(sparse.rejection.detail)
    }
    expect(labelOf(sparse.profile, "Terminal Node")).toBe("Terminal Node (终端节点)")
  })

  it("is the caller's own where no vocabulary has the term", () => {
    const profile = shipped(PLAIN_PROFILE_ID)
    expect(labelOf(profile, "a term the platform does not name", "自定义")).toBe("自定义")
    expect(labelOf(profile, "a term the platform does not name")).toBe("a term the platform does not name")
  })

  it("never gives a terminal a word for the person signed in, whatever a vocabulary says", () => {
    // A vocabulary that reached the console without passing the guard still cannot make a
    // terminal a user: the label falls back to the platform's own.
    const smuggled: TerminologyProfileJson = {
      profile_id: "smuggled",
      version: "1",
      name: "Smuggled",
      description: "",
      aliases: { "terminal node": ["步行用户"], "base station": ["User station"], user: ["值班研究员"] },
    }
    expect(labelOf(smuggled, "terminal node")).toBe("Terminal Node (终端节点)")
    expect(labelOf(smuggled, "base station")).toBe("Base Station (基站)")
    // The person signed in keeps the vocabulary's word: it is the one term the word belongs to.
    expect(labelOf(smuggled, "user")).toBe("值班研究员")
  })
})

describe("a vocabulary offered to the console", () => {
  it("is taken with its terms under one key and its labels as the contract keeps them", () => {
    const result = validateTerminologyProfile({
      ...subjectPack(),
      aliases: { "Ｔｅｒｍｉｎａｌ\u200b \u2060ＮＯＤＥ": ["感知节点\u200b"], "Base Station": ["汇聚点"] },
    })

    expect(result).toEqual({
      ok: true,
      profile: {
        profile_id: "subject-seven",
        version: "1.0.0",
        name: "课题七",
        description: "",
        aliases: { "terminal node": ["感知节点"], "base station": ["汇聚点"] },
      },
    })
  })

  it("may name a term of its own, and may give the person signed in another word", () => {
    const result = validateTerminologyProfile(subjectPack({ aliases: { user: ["值班研究员"], "femtocell": ["家庭基站"] } }))

    expect(result.ok).toBe(true)
  })

  it("cannot change what reads it through a key of its own naming", () => {
    const result = validateTerminologyProfile(
      subjectPack({ aliases: JSON.parse('{"__proto__": ["x"], "constructor": ["y"]}') as unknown }),
    )

    // The vocabulary is read, and whatever reads it is still an ordinary object.
    expect(result.ok).toBe(true)
    if (result.ok) {
      expect(Object.getPrototypeOf(result.profile.aliases)).toBe(Object.prototype)
      expect(labelOf(result.profile, "constructor")).toBe("y")
    }
  })

  const refused: readonly [string, unknown, string, string][] = [
    ["is not a vocabulary at all", { profile_id: "x" }, "not_a_profile", "version"],
    ["has no table of aliases", { profile_id: "x", version: "1", name: "X", aliases: "none" }, "not_a_profile", "aliases"],
    ["gives its name as a number", { profile_id: "x", version: "1", name: 7 }, "not_a_profile", "name"],
    ["is not an object", "a pack", "not_a_profile", "vocabulary"],
    ["gives a label as one word instead of a list", subjectPack({ aliases: { run: "一轮" } }), "not_a_profile", "run"],
    ["has a blank name", subjectPack({ name: "  " }), "blank", "name"],
    ["has no id", subjectPack({ profile_id: "" }), "blank", "profile_id"],
    ["gives a term with a blank label", subjectPack({ aliases: { run: ["  "] } }), "blank", "run"],
    ["names one term under two spellings", subjectPack({ aliases: { "Terminal Node": ["感知节点"], "terminal node": ["探头"] } }), "term_spelled_twice", "terminal node"],
    ["calls a terminal a user in English", subjectPack({ aliases: { "terminal node": ["User"] } }), "user_reserved", "User"],
    ["calls a terminal a user in Chinese", subjectPack({ aliases: { "terminal node": ["步行用户"] } }), "user_reserved", "步行用户"],
    ["calls a terminal a user through a hyphen", subjectPack({ aliases: { "base station": ["end-user node"] } }), "user_reserved", "end-user node"],
    ["calls a terminal a user in wide letters", subjectPack({ aliases: { "base station": ["Ｕｓｅｒ"] } }), "user_reserved", "Ｕｓｅｒ"],
  ]

  for (const [what, pack, code, detail] of refused) {
    it(`is refused when it ${what}`, () => {
      const result = validateTerminologyProfile(pack)

      expect(result).toEqual({ ok: false, rejection: expect.objectContaining({ code, detail }) })
    })
  }

  it("is refused as a whole when one of its labels is refused: nothing of it is kept", () => {
    const result = validateTerminologyProfile(subjectPack({ aliases: { run: ["一轮"], "terminal node": ["感知节点", "用户"] } }))

    expect(result.ok).toBe(false)
  })
})

describe("the order of two versions of a vocabulary", () => {
  it("puts the earlier numbers first, however many digits they have", () => {
    expect(versionIsOlder("1.0.0", "1.1.0")).toBe(true)
    expect(versionIsOlder("1.9.0", "1.10.0")).toBe(true)
    expect(versionIsOlder("1.1.0", "1.1.0")).toBe(false)
    expect(versionIsOlder("2.0.0", "1.9.9")).toBe(false)
    expect(versionIsOlder("1.0", "1.0.0")).toBe(true)
  })

  it("keeps a version that is not all numbers after those that are, so that two are always compared", () => {
    expect(versionIsOlder("draft", "0.0.1")).toBe(true)
    expect(versionIsOlder("0.0.1", "draft")).toBe(false)
    expect(versionIsOlder("alpha", "beta")).toBe(true)
  })
})
