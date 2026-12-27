/**
 * What the console's own bar — the one above every page — offers a page that has something to
 * say in a bar.
 *
 * The bar holds, on every page, the way to the page, the words things are labelled with, the
 * scheme and the way out. A page whose bar names what is on screen — the Twin Workspace, whose
 * bar names the place, the run, the time, the engine and the load of the host (ADR-0014) — claims
 * a place in that bar and draws its lines there, so that the page has one bar above it and not
 * two; the lines stay the page's own, drawn by the page's tree into the place the bar keeps.
 * Where the bar is not there, as when a test mounts the page alone, the page draws them itself.
 */

import { createContext } from "react"
import type { RefObject } from "react"

export interface ConsoleBar {
  /** Whether the console's bar is above the page. */
  readonly present: boolean
  /** The place the bar keeps for a page's lines, once the page has claimed it. */
  readonly slot: RefObject<HTMLDivElement | null>
  /** Claims the place for as long as the page is on screen, and gives it back on leaving. */
  claim(claimed: boolean): void
}

const NO_SLOT: RefObject<HTMLDivElement | null> = { current: null }

/** The bar above the page, as a page finds it: none, where the page is mounted on its own. */
export const ConsoleBarContext = createContext<ConsoleBar>({ present: false, slot: NO_SLOT, claim: () => undefined })
