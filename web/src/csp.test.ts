import { describe, expect, it } from "vitest"
import builtIndexHtml from "../static/index.html?raw"
import { builtScripts } from "./builtScripts"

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
})
