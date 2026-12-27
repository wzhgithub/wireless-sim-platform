import { describe, expect, it } from "vitest"
import builtIndexHtml from "../static/index.html?raw"
import { builtScripts } from "./builtScripts"

/**
 * The file system of the folder the test command runs in — the console's folder, which holds the
 * sources (`src/`) and the committed build (`static/`).
 */
async function fileSystem(): Promise<{
  readdirSync(path: string): string[]
  readFileSync(path: string, encoding: string): string
}> {
  const specifier = ["node", "fs"].join(":")
  return (await import(specifier)) as {
    readdirSync(path: string): string[]
    readFileSync(path: string, encoding: string): string
  }
}

/**
 * The stylesheets the committed build produced, as text. The test runner hands a stylesheet to a
 * test as an empty module, so they are read from the build's folder, where the test command runs.
 */
async function builtStylesheets(): Promise<string[]> {
  const fs = await fileSystem()
  return fs
    .readdirSync("static/assets")
    .filter((name) => name.endsWith(".css"))
    .map((name) => fs.readFileSync(`static/assets/${name}`, "utf8"))
}

/** The declarations of the rule the build gives one class on its own, or nothing if it gives none. */
function ruleOf(stylesheets: readonly string[], className: string): string | undefined {
  const escaped = className.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
  for (const stylesheet of stylesheets) {
    const match = stylesheet.match(new RegExp(`(?:^|[},])\\.${escaped}\\{([^}]*)\\}`))
    if (match !== null) {
      return match[1]
    }
  }
  return undefined
}

/** The text of each block the build wraps in the given at-rule (`@media print`), its braces matched. */
function blocksOf(stylesheet: string, atRule: string): string[] {
  const blocks: string[] = []
  for (let from = stylesheet.indexOf(atRule); from !== -1; from = stylesheet.indexOf(atRule, from + atRule.length)) {
    const open = stylesheet.indexOf("{", from + atRule.length)
    let depth = 0
    for (let index = open; index < stylesheet.length; index += 1) {
      if (stylesheet[index] === "{") {
        depth += 1
      } else if (stylesheet[index] === "}" && (depth -= 1) === 0) {
        blocks.push(stylesheet.slice(from, index + 1))
        break
      }
    }
  }
  return blocks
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

/**
 * The committed build (`static/`) is the stylesheet the browser is given, so it is the build that
 * says what a utility of the design system does. The stylesheet tool turns a token into a utility by
 * the token's namespace, and takes the first namespace a name fits: a step of the type scale whose
 * name a colour also has is drawn as that colour, and sets no size at all.
 */
describe("the console's build draws the design system as its tokens name it", () => {
  it.each(["field", "h1", "h2", "h3", "figure", "figure-lg"])(
    "draws the type scale's %s step as a size, and as no colour",
    async (step) => {
      const rule = ruleOf(await builtStylesheets(), `text-${step}`)
      expect(rule).toBeDefined()
      expect(rule).toMatch(/(?:^|;)font-size:/)
      expect(rule).not.toMatch(/(?:^|;)[a-z-]*color:/)
    },
  )

  it("draws a panel's shadow as a shadow: its step shares its name with a colour (`card`), and is not that colour", async () => {
    const rule = ruleOf(await builtStylesheets(), "shadow-card")
    expect(rule).toBeDefined()
    expect(rule).toMatch(/(?:^|;)box-shadow:/)
    expect(rule).not.toContain("--tw-shadow-color")
  })

  it("does not read its own build, or its README, as a source of class names", async () => {
    // The stylesheet tool scans the project for the class names its sources write. Two files in
    // the project are no source of the page's classes. The build (`static/`, the folder the tests
    // above read) would hand the tool the previous build's script, and a build would keep alive
    // every utility the build before it named — never quite the build of the sources, and still
    // drawing a utility no source writes any more. The README names utilities only to speak of
    // them, and would have each one it names drawn.
    const stylesheet = (await fileSystem()).readFileSync("src/index.css", "utf8")
    expect(stylesheet).toContain('@source not "../static"')
    expect(stylesheet).toContain('@source not "../README.md"')
  })
})

/**
 * Two things the page's own stylesheet must give back, because the stylesheet tool's base reset
 * and the page's own script each take one away: a dialog's place over the middle of the page, and
 * the light scheme on paper.
 */
describe("the console's build stands a dialog over the page, and prints in the light scheme", () => {
  it("stands a dialog over the middle of the page: the browser centres one by a margin of auto, which the tool's base reset sets to none, so the part's own rule gives it back", async () => {
    const rule = ruleOf(await builtStylesheets(), "console-dialog")
    expect(rule).toBeDefined()
    expect(rule).toMatch(/(?:^|;)margin:auto(?:;|$)/)
  })

  it("tells the browser that a page on paper is light, by a rule that wins over the scheme the page's own script writes on the root", async () => {
    // The browser draws its own parts — the arrow of a drop-down, the edge of a box — for the scheme
    // the root says. The page's script sets it as a style on the root, so the rule for paper must
    // carry more weight than a style on the element.
    const printed = (await builtStylesheets()).flatMap((stylesheet) => blocksOf(stylesheet, "@media print"))
    expect(printed.length).toBeGreaterThan(0)
    expect(printed.some((block) => /(?:^|[{},])html\{[^}]*color-scheme:light!important/.test(block))).toBe(true)
  })
})
