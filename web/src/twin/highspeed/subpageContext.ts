/**
 * The way into a twin subpage and back (feature 74). A subpage — the algorithms, the pipeline,
 * the data center, the live data or the demonstrations — is opened from the workbench as a page of
 * its own, and the workbench is left exactly as it was: the run it showed, the session, the moment
 * of its clock and how far down it was scrolled. The subpage carries that context in its address,
 * and the way back is built from it, so that returning restores what the person left.
 *
 * The context is the address's alone: nothing is kept in the browser between the two pages, so a
 * subpage opened from a bookmark or by another person carries only what its address says.
 */

/** The names of the address's parameters that carry the workbench's context. */
export const RETURN_TO_PARAMETER = "return_to"
export const CONTEXT_PARAMETERS = ["run_id", "session_id", "sim_time_s", "scroll_y"] as const

/** The kind of parameter a context parameter is. */
export type ContextParameter = (typeof CONTEXT_PARAMETERS)[number]

/** What a subpage's address says about where it was opened from. */
export interface SubpageContext {
  /** The workbench as it was left, without the context parameters; null when the page was not opened from a twin page. */
  readonly returnTo: string | null
  readonly runId: string | null
  readonly sessionId: string | null
  readonly simTimeS: string | null
  readonly scrollY: string | null
}

/**
 * Whether an address leads to a page of this console's twin: the only place a return may lead.
 *
 * The address is read as a browser reads it, against the console's own origin, before it is judged.
 * Reading it resolves `..` whether it is written in plain letters or encoded as `%2e`, and treats a
 * backslash as a separator. What is left must still be a page under `/twin` of this console: another
 * site, another scheme (a script, say), and a path that climbs out of the twin's pages are not. An
 * encoded dot or backslash is refused as well, whatever a reader would make of it later.
 */
export function isTwinPagePath(path: string): boolean {
  let read: URL
  try {
    // The page's own origin, as the playback's socket helper reads it. Where the page has none that
    // can be named, no address can be read against it, and none is a way back.
    read = new URL(path, window.location.origin)
  } catch {
    return false
  }
  return (
    read.origin === window.location.origin &&
    (read.pathname === "/twin" || read.pathname.startsWith("/twin/")) &&
    !/%2e|%5c/i.test(path)
  )
}

/** A parameter's value, or null where it is absent or blank. */
function valueOf(searchParams: URLSearchParams, name: string): string | null {
  const value = searchParams.get(name)
  return value === null || value.trim() === "" ? null : value
}

/** The context a subpage's address carries. A return that does not lead to a twin page is no return at all. */
export function subpageContextOf(searchParams: URLSearchParams): SubpageContext {
  const declared = valueOf(searchParams, RETURN_TO_PARAMETER)
  return {
    returnTo: declared !== null && isTwinPagePath(declared) ? declared : null,
    runId: valueOf(searchParams, "run_id"),
    sessionId: valueOf(searchParams, "session_id"),
    simTimeS: valueOf(searchParams, "sim_time_s"),
    scrollY: valueOf(searchParams, "scroll_y"),
  }
}

/** The address of a twin page with one parameter set, replaced or — with null — removed. */
function withParameter(path: string, name: string, value: string | null): string {
  const cut = path.indexOf("?")
  const pathname = cut < 0 ? path : path.slice(0, cut)
  const search = new URLSearchParams(cut < 0 ? "" : path.slice(cut + 1))
  if (value === null) {
    search.delete(name)
  } else {
    search.set(name, value)
  }
  const query = search.toString()
  return query === "" ? pathname : `${pathname}?${query}`
}

/**
 * The address the way back leads to: the workbench as it was left, with each piece of context the
 * subpage was opened with, or has been told since, written into it. A `run_id` in the subpage's own
 * address takes the place of the one the workbench had, so that following a run in a subpage and
 * returning shows that run; the rest of the workbench's address — its venue, say — is kept.
 */
export function subpageReturnPath(searchParams: URLSearchParams): string | null {
  const context = subpageContextOf(searchParams)
  if (context.returnTo === null) {
    return null
  }
  const overrides: readonly (readonly [ContextParameter, string | null])[] = [
    ["run_id", context.runId],
    ["session_id", context.sessionId],
    ["sim_time_s", context.simTimeS],
    ["scroll_y", context.scrollY],
  ]
  return overrides.reduce((path, [name, value]) => (value === null ? path : withParameter(path, name, value)), context.returnTo)
}

/** The context a workbench hands to a subpage as it opens it. */
export interface WorkbenchContext {
  /** The workbench's own address, where the subpage returns to. */
  readonly returnTo: string
  readonly runId?: string | number | null
  readonly sessionId?: string | number | null
  readonly simTimeS?: string | number | null
  readonly scrollY?: string | number | null
}

/** The address a subpage is opened at from a workbench: the page's own path, carrying where to come back to. */
export function subpageEntryPath(path: string, context: WorkbenchContext): string {
  const search = new URLSearchParams()
  if (isTwinPagePath(context.returnTo)) {
    search.set(RETURN_TO_PARAMETER, context.returnTo)
  }
  const carried: readonly (readonly [ContextParameter, string | number | null | undefined])[] = [
    ["run_id", context.runId],
    ["session_id", context.sessionId],
    ["sim_time_s", context.simTimeS],
    ["scroll_y", context.scrollY],
  ]
  for (const [name, value] of carried) {
    if (typeof value === "number" ? Number.isFinite(value) : typeof value === "string" && value.trim() !== "") {
      search.set(name, String(value))
    }
  }
  const query = search.toString()
  return query === "" ? path : `${path}?${query}`
}

/** How far down the workbench was when it was left, in pixels; null when the address does not say. */
export function scrollYOf(searchParams: URLSearchParams): number | null {
  const value = valueOf(searchParams, "scroll_y")
  if (value === null) {
    return null
  }
  const pixels = Number(value)
  return Number.isFinite(pixels) && pixels >= 0 ? pixels : null
}

/** What the page's heading says in one line about where its data comes from, for a printed report. */
export function contextSummary(searchParams: URLSearchParams): string {
  const context = subpageContextOf(searchParams)
  const parts = [
    context.runId === null ? null : `运行 ${context.runId}`,
    context.sessionId === null ? null : `会话 ${context.sessionId}`,
    context.simTimeS === null ? null : `仿真时刻 ${context.simTimeS} s`,
  ]
  const said = parts.filter((part): part is string => part !== null)
  return said.length === 0 ? "" : `来自工作台：${said.join(" · ")}`
}
