import { describe, expect, it } from "vitest"
import builtIndexHtml from "../static/index.html?raw"
import { builtScripts } from "./builtScripts"

/**
 * The stylesheets the committed build produced, as text. The test runner hands a stylesheet to
 * a test as an empty module, so they are read from the build's folder, where the test command runs.
 */
async function builtStylesheets(): Promise<string[]> {
  const specifier = ["node", "fs"].join(":")
  const fs = (await import(specifier)) as {
    readdirSync(path: string): string[]
    readFileSync(path: string, encoding: string): string
  }
  return fs
    .readdirSync("static/assets")
    .filter((name) => name.endsWith(".css"))
    .map((name) => fs.readFileSync(`static/assets/${name}`, "utf8"))
}

/**
 * The gateway serves the console under a strict Content-Security-Policy
 * (`wsim/gateway/console.py`): scripts only from the console's own files — no
 * inline script, nothing from another site, nothing run through eval — styles
 * only from its own files or set by its own script, and connections only to its
 * own origin. These tests check the committed build products against that
 * policy, so a dependency that breaks it is caught here rather than in a
 * browser.
 */

describe("the console's build keeps the gateway's security policy", () => {
  it("serves no inline script: every script tag loads one of the console's own files", () => {
    const scriptTags = builtIndexHtml.match(/<script\b[^>]*>/g) ?? []
    expect(scriptTags.length).toBeGreaterThan(0)
    for (const tag of scriptTags) {
      expect(tag).toMatch(/\bsrc="/)
    }
  })

  it("names no origin but its own: nothing in the page comes from another site", () => {
    expect(builtIndexHtml).not.toContain("http://")
    expect(builtIndexHtml).not.toContain("https://")
    // Every reference is a path on the gateway's own origin.
    for (const reference of builtIndexHtml.match(/\b(?:src|href)="([^"]*)"/g) ?? []) {
      const url = reference.slice(reference.indexOf('"') + 1, -1)
      expect(url.startsWith("/")).toBe(true)
    }
  })

  it("runs no script the policy would refuse: no eval, no Function constructor", () => {
    const scripts = builtScripts()
    expect(scripts.length).toBeGreaterThan(0)
    for (const script of scripts) {
      expect(script).not.toContain("eval(")
      expect(script).not.toContain("new Function(")
    }
  })

  it("loads no style from another site: its stylesheets import nothing and name no address", async () => {
    const stylesheets = await builtStylesheets()
    expect(stylesheets.length).toBeGreaterThan(0)
    for (const stylesheet of stylesheets) {
      expect(stylesheet).not.toMatch(/@import\b/)
      for (const reference of stylesheet.match(/url\([^)]*\)/g) ?? []) {
        // A picture or a typeface of the console's own is named by a path on this origin.
        expect(reference).not.toMatch(/\burl\(\s*["']?(?:https?:)?\/\//i)
      }
    }
  })

  it("asks the network for nothing by another site's address", () => {
    const scripts = builtScripts()
    expect(scripts.length).toBeGreaterThan(0)
    for (const script of scripts) {
      // Everything the console loads, it loads by a path of its own; an address written out
      // to this day is a namespace of a document format or the help link of an error message.
      expect(script).not.toMatch(/\b(?:import|fetch|Worker|XMLHttpRequest)\(\s*["'`]https?:/i)
      expect(script).not.toMatch(/\bimport\s*\(?\s*["'`]\/\/[a-z0-9]/i)
    }
  })
})
