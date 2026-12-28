import { describe, expect, it } from "vitest"
import { GROUND_COLOUR_TOKENS, SHELL_COLOUR_TOKENS } from "./colours"
import { LAND } from "./continents"

interface NodeFs {
  readFileSync(path: string, encoding: string): string
  readdirSync(directory: string): string[]
  statSync(path: string): { isDirectory(): boolean }
}

interface NodePath {
  join(...segments: string[]): string
}

const { readFileSync, readdirSync, statSync } = (await import(["node", "fs"].join(":"))) as NodeFs
const { join } = (await import(["node", "path"].join(":"))) as NodePath

const DIRECTORY = "src/twin/constellation"
/** The stylesheets where the console's design tokens are defined: the tokens themselves, and the
 * names the console's own stylesheet gives some of them. */
const STYLESHEETS_OF_THE_CONSOLE = ["src/ui/tokens.css", "src/index.css"]

/** Every file of the component's directory, by its path from the console's root. */
function filesUnder(directory: string): string[] {
  return readdirSync(directory).flatMap((name) => {
    const path = join(directory, name)
    return statSync(path).isDirectory() ? filesUnder(path) : [path]
  })
}

const files = filesUnder(DIRECTORY)
const sources = files.filter((path) => !path.includes(".test."))
const textOf = (path: string): string => readFileSync(path, "utf8")

/** The design tokens the console defines, by name. */
function tokensOf(stylesheet: string): Set<string> {
  return new Set([...stylesheet.matchAll(/^\s*(--[a-z0-9-]+)\s*:/gm)].map((match) => match[1]!))
}

describe("the Constellation View's directory", () => {
  it("loads nothing from another site: no address, no request and no socket to one", () => {
    expect(sources.length).toBeGreaterThan(5)
    for (const path of sources) {
      const text = textOf(path)
      // No address written out to another site, in code or in a comment.
      expect(text).not.toMatch(/["'`]https?:/i)
      expect(text).not.toMatch(/["'`]\/\/[a-z0-9]/i)
      // A request, a module, a worker or a socket opened on an address of another site.
      expect(text).not.toMatch(/\b(?:import|fetch|Worker|XMLHttpRequest|WebSocket)\(\s*["'`]/i)
      // A style or a picture of another site.
      expect(text).not.toMatch(/url\(\s*["']?(?:https?:)?\/\//i)
      expect(text).not.toMatch(/@import\b/)
    }
  })

  it("depends on nothing but Three.js, React and the router, and reaches into no directory another line is rewriting", () => {
    const allowed = new Set(["three", "react", "react-router-dom"])
    const rewritten = ["viewport3d", "viewport2d", "shared", "architecture", "layout", "ui", "pages"]
    for (const path of sources) {
      for (const [, specifier] of textOf(path).matchAll(/^\s*import\s*(?:[^"']*?\sfrom\s*)?["']([^"']+)["']/gm)) {
        const from = specifier!
        if (from.startsWith(".")) {
          const resolved = join(path, "..", from).replaceAll("\\", "/")
          for (const directory of rewritten) {
            expect(resolved).not.toContain(`/${directory}/`)
          }
          continue
        }
        expect(allowed.has(from) || from.startsWith("three/")).toBe(true)
      }
    }
  })

  it("takes every colour from the console's design tokens by name, and defines no token of its own", () => {
    const tokens = new Set(STYLESHEETS_OF_THE_CONSOLE.flatMap((path) => [...tokensOf(textOf(path))]))
    for (const token of [...SHELL_COLOUR_TOKENS, ...Object.values(GROUND_COLOUR_TOKENS)]) {
      expect(tokens.has(token)).toBe(true)
    }

    const stylesheet = textOf(`${DIRECTORY}/constellation.css`)
    // Every colour the stylesheet uses is a token the console defines.
    const used = [...stylesheet.matchAll(/var\((--[a-z0-9-]+)\)/g)].map((match) => match[1]!)
    expect(used.length).toBeGreaterThan(10)
    for (const token of used) {
      expect(tokens.has(token)).toBe(true)
    }
    // It adds none: no custom property is declared in it.
    expect(stylesheet).not.toMatch(/^\s*--[a-z0-9-]+\s*:/m)
    // And no colour is written as a number anywhere in the directory.
    for (const path of sources.filter((file) => file.endsWith(".ts") || file.endsWith(".tsx"))) {
      expect(textOf(path)).not.toMatch(/#[0-9a-f]{3,8}\b/i)
      expect(textOf(path)).not.toMatch(/\brgba?\(/)
    }
  })

  it("ships the outline of the continents with it, drawn on every side of the globe", () => {
    expect(LAND.length).toBeGreaterThanOrEqual(20)
    for (const outline of LAND) {
      expect(outline.length).toBeGreaterThanOrEqual(6)
      expect(outline.length % 2).toBe(0)
      for (let index = 0; index + 1 < outline.length; index += 2) {
        const [longitude, latitude] = [outline[index]!, outline[index + 1]!]
        expect(Math.abs(longitude)).toBeLessThanOrEqual(360)
        expect(Math.abs(latitude)).toBeLessThanOrEqual(90)
      }
    }
  })
})
