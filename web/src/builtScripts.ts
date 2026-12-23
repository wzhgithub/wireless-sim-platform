/**
 * The scripts the committed build produced, as raw text — read through Vite's
 * glob import, so this test needs no Node API and runs like any other.
 */

const scriptModules = import.meta.glob<string>("../static/assets/*.js", {
  query: "?raw",
  import: "default",
  eager: true,
})

/** The content of every built script, keyed by its path under `static/`. */
export function builtScripts(): string[] {
  return Object.values(scriptModules)
}
