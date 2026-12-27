/**
 * The twin workbench, which is now a mode of the Twin Workspace (ADR-0014): its address opens the
 * workspace on its scene library and its edits — the place filling the window, the stations, the
 * terminals, the experiment's parameters and the data in the panel docked at the right, and the
 * laboratory page's workflow as drawers over the scene. The page is kept as the way its address
 * and its tests reach the workspace; the mode itself is `twin/workspace/WorkbenchMode`.
 */

import type { ReactElement } from "react"
import { TwinWorkspace } from "../../twin/workspace/TwinWorkspace"

export interface TwinWorkbenchPageProps {
  /** The least time between two readings of how a recomputation stands; short where a test has no time to wait. */
  readonly pollMs?: number
}

/** The twin workbench, as a mode of the Twin Workspace. */
export function TwinWorkbenchPage({ pollMs }: TwinWorkbenchPageProps = {}): ReactElement {
  return <TwinWorkspace pollMs={pollMs} />
}
