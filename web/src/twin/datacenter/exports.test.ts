import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { csvText, jsonDocument, saveTextFile, spreadsheetSafe } from "./exports"
import { captureSavedFiles } from "./testDownloads"
import type { SavedFiles } from "./testDownloads"

/**
 * A file the console writes in the browser is opened afterwards in a spreadsheet. A cell that
 * begins the way a formula does would be run as one, so every such cell is written as text.
 */

const browserCreateObjectUrl = URL.createObjectURL
const browserRevokeObjectUrl = URL.revokeObjectURL

let capture: SavedFiles | null = null

const captureFiles = (): SavedFiles => {
  capture = captureSavedFiles()
  return capture
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
})

afterEach(() => {
  vi.useRealTimers()
  capture?.restore()
  capture = null
  URL.createObjectURL = browserCreateObjectUrl
  URL.revokeObjectURL = browserRevokeObjectUrl
})

describe("a cell as a spreadsheet may read it", () => {
  it("writes every text a spreadsheet would read as a formula with a leading apostrophe", () => {
    for (const formula of ["=1+1", "+SUM(A1:A9)", "-2+3", "@cmd|' /C calc'!A0", '=HYPERLINK("http://x")']) {
      expect(spreadsheetSafe(formula)).toBe(`'${formula}`)
    }
  })

  it("sees the formula mark behind spaces, tabs and carriage returns too", () => {
    for (const formula of ["  =1+1", "\t+1", "\r-1", "\n @x"]) {
      expect(spreadsheetSafe(formula)).toBe(`'${formula}`)
    }
    // The shared context names a leading tab or carriage return itself, whatever follows it.
    expect(spreadsheetSafe("\tname")).toBe("'\tname")
    expect(spreadsheetSafe("\rname")).toBe("'\rname")
  })

  it("leaves a number, a plain text and an empty cell as they are", () => {
    // A negative number written as a number is not a formula.
    expect(spreadsheetSafe(-5)).toBe(-5)
    expect(spreadsheetSafe(0)).toBe(0)
    expect(spreadsheetSafe("gateway_ingest")).toBe("gateway_ingest")
    expect(spreadsheetSafe("a-b")).toBe("a-b")
    expect(spreadsheetSafe("5 - 3")).toBe("5 - 3")
    expect(spreadsheetSafe("")).toBe("")
    expect(spreadsheetSafe(null)).toBe(null)
    expect(spreadsheetSafe(undefined)).toBe(undefined)
    expect(spreadsheetSafe(true)).toBe(true)
  })
})

describe("a table written as CSV", () => {
  it("quotes a cell that holds a comma, a quote or a new line, and neutralizes a formula", () => {
    const text = csvText(["name", "note", "count"], [
      ["plain", "a,b", 1],
      ["say \"hi\"", "line\nbreak", -2],
      ["=cmd", "  +1", 3],
    ])
    const lines = ["name,note,count", "plain,\"a,b\",1", "\"say \"\"hi\"\"\",\"line\nbreak\",-2", "'=cmd,'  +1,3"]
    expect(text).toBe(`${lines.join("\n")}\n`)
  })

  it("writes nothing as an empty cell, and ends with one new line a row", () => {
    expect(csvText(["a", "b"], [["x", null], [undefined, 0]])).toBe("a,b\nx,\n,0\n")
  })
})

describe("a document written as JSON", () => {
  it("keeps a formula-looking text as it is: JSON is not a spreadsheet", () => {
    expect(jsonDocument({ note: "=1+1" })).toBe("{\n  \"note\": \"=1+1\"\n}\n")
  })
})

describe("a file handed to the person", () => {
  it("is saved under its name from a file the browser holds, and the address is let go after", async () => {
    const saved = captureFiles()
    saveTextFile("dictionary.csv", "a,b\n1,2\n", "text/csv;charset=utf-8")

    expect(saved.names).toEqual(["dictionary.csv"])
    expect(await saved.textOf("dictionary.csv")).toBe("a,b\n1,2\n")
    expect(saved.mimes).toEqual(["text/csv;charset=utf-8"])
    expect(saved.objectUrls).toHaveLength(1)
    expect(saved.addresses).toEqual(saved.objectUrls)
    vi.runAllTimers()
    expect(saved.revoked).toEqual(saved.objectUrls)
  })

  it("falls back to a data address where the browser keeps no file objects", async () => {
    const saved = captureFiles()
    const createObjectUrl = URL.createObjectURL
    URL.createObjectURL = undefined as unknown as typeof URL.createObjectURL
    try {
      saveTextFile("snap.json", "{}", "application/json")
      expect(saved.names).toEqual(["snap.json"])
      expect(saved.addresses).toEqual(["data:application/json,%7B%7D"])
      expect(saved.objectUrls).toHaveLength(0)
      expect(await saved.textOf("snap.json")).toBe("{}")
    } finally {
      URL.createObjectURL = createObjectUrl
    }
  })
})
