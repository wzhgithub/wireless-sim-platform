/**
 * The Digital Twin's overview, which is now the opening view of the Twin Workspace (ADR-0014,
 * "one place, one screen"): its address opens the workspace on a place — the Binjiang park first —
 * with the architecture, the places and the engines in the panel docked at its right. The page is
 * kept as the way its address and its tests reach the workspace.
 */

import type { ReactElement } from "react"
import { TwinWorkspace } from "../../twin/workspace/TwinWorkspace"

/** The Digital Twin's overview: the opening view of the Twin Workspace. */
export function TwinOverviewPage(): ReactElement {
  return <TwinWorkspace />
}
