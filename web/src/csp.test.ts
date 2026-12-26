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
  it("serves no inline script: every script element loads one of the console's own files and holds no script of its own", () => {
    const scriptTags = builtIndexHtml.match(/<script\b[^>]*>/g) ?? []
    expect(scriptTags.length).toBeGreaterThan(0)
    for (const tag of scriptTags) {
      // The tag's own `src` attribute, naming a path of this origin — not `data-src`, which only
      // looks like one.
      expect(tag).toMatch(/(?:^|\s)src="\/[^"]*"/)
    }
    // Whatever a script element holds between its tags runs as a script written inside the page,
    // whatever its `src` says: every script element is closed with nothing in it.
    const scriptElements = builtIndexHtml.match(/<script\b[^>]*>[\s\S]*?<\/script>/g) ?? []
    expect(scriptElements.length).toBe(scriptTags.length)
    for (const element of scriptElements) {
      const body = element.replace(/^<script\b[^>]*>/, "").replace(/<\/script>$/, "")
      expect(body).toBe("")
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

  it("ships its typeface as files of its own: no font is a data: address or another site's", async () => {
    // The policy lets a font come from the console's own origin alone — `font-src 'self'`, with no
    // `data:` — so the typeface (Inter) is shipped with the build, as a file the page names by a
    // path of this origin.
    const stylesheets = await builtStylesheets()
    const faces = stylesheets.flatMap((stylesheet) => stylesheet.match(/@font-face\{[^}]*\}/g) ?? [])
    expect(faces.length).toBeGreaterThan(0)
    expect(faces.some((face) => /font-family:\s*["']?Inter Variable["']?/.test(face))).toBe(true)
    for (const face of faces) {
      const sources = face.match(/url\([^)]*\)/g) ?? []
      expect(sources.length).toBeGreaterThan(0)
      for (const source of sources) {
        expect(source).toMatch(/^url\(\/assets\//)
        expect(source).not.toMatch(/data:/i)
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
      // A request opened on an address written out to another site, and a socket opened to one.
      expect(script).not.toMatch(/\.open\(\s*["'`]https?:/i)
      expect(script).not.toMatch(/\b(?:new\s+)?WebSocket\(\s*["'`](?:wss?:|\/\/)/i)
    }
  })
})
