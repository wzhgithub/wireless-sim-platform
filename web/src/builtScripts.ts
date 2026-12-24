/**
 * The scripts the committed build produced, as raw text — read through Vite's
 * glob import, so this test needs no Node API and runs like any other.
 *
 * Two places hold them: the folder of the build's bundles, and the root of the build, where the
 * file that sets the scheme before the first paint is served from.
 */

const scriptModules = {
  ...import.meta.glob<string>("../static/assets/*.js", {
    query: "?raw",
    import: "default",
    eager: true,
  }),
  ...import.meta.glob<string>("../static/*.js", {
    query: "?raw",
    import: "default",
    eager: true,
  }),
}

/** The content of every built script, keyed by its path under `static/`. */
export function builtScripts(): string[] {
  return Object.values(scriptModules)
}
