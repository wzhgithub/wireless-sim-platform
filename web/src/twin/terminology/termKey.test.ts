import { describe, expect, it } from "vitest"
import { HUMAN_TERM, HUMAN_TERM_KEY, HUMAN_WORD, callsSomethingAUser, normalizeLabel, termKey } from "./termKey"

describe("the key a term is kept under", () => {
  it("takes a term to NFKC, without format characters, stripped and in lower case, as the contract's term_key does", () => {
    expect(termKey("Terminal Node")).toBe("terminal node")
    expect(termKey("  mob.waypoints.v1 ")).toBe("mob.waypoints.v1")
    // Fullwidth letters are written narrow, and a format character shows nothing — here one
    // sits between two terms and inside the second, where a reader would see a space and none.
    expect(termKey("Ｔｅｒｍｉｎａｌ\u200b \u2060ＮＯＤＥ")).toBe("terminal node")
    // A format character is removed, not read as a space.
    expect(termKey("Cell\u2060Handover")).toBe("cellhandover")
  })

  it("keeps the person signed in under one key however the term is written", () => {
    expect(termKey(HUMAN_TERM)).toBe(HUMAN_TERM_KEY)
    expect(termKey("ＵＳＥＲ ")).toBe(HUMAN_TERM_KEY)
  })

  it("tells two spellings of one term apart from two terms", () => {
    expect(termKey("Twin Scene Bundle")).toBe(termKey("twin scene bundle"))
    expect(termKey("Twin Scene Bundle")).not.toBe(termKey("Twin Venue"))
  })
})

describe("the word for the person signed in", () => {
  it("is the Chinese word alone, and the English word standing on its own", () => {
    expect(HUMAN_WORD).toBe("用户")
    expect(callsSomethingAUser("用户")).toBe(true)
    expect(callsSomethingAUser("步行用户")).toBe(true)
    expect(callsSomethingAUser("User")).toBe(true)
    expect(callsSomethingAUser("Users")).toBe(true)
    expect(callsSomethingAUser("USER equipment")).toBe(true)
    // A letter on either side makes it another word.
    expect(callsSomethingAUser("Username")).toBe(false)
    expect(callsSomethingAUser("enduser")).toBe(false)
    expect(callsSomethingAUser("终端节点")).toBe(false)
  })

  it("is seen however wide its letters are written, or through a format character", () => {
    // The label is taken to NFKC and stripped of format characters before it is read.
    expect(callsSomethingAUser("Ｕｓｅｒ")).toBe(true)
    expect(callsSomethingAUser("us\u200ber")).toBe(true)
    // The Chinese word with a space that shows nothing in the middle of it is still that word.
    expect(callsSomethingAUser("用\u200b户")).toBe(true)
  })
})

describe("a label as a profile keeps it", () => {
  it("is taken to NFKC and loses its format characters, and is otherwise as it was written", () => {
    // The contract's `_label`: no trimming and no change of case, so a subject's own words stay its own.
    expect(normalizeLabel("终端（步行/车载/摄像头）")).toBe("终端(步行/车载/摄像头)")
    expect(normalizeLabel("Cell\u200b Handover")).toBe("Cell Handover")
    expect(normalizeLabel("  RRU ")).toBe("  RRU ")
  })
})
