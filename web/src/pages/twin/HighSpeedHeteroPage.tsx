/**
 * The High-Speed Heterogeneous Network Simulation (feature 71), which is now a part of the Twin
 * Workspace (ADR-0014): its address opens the workspace on the high-speed corridor, with the
 * corridor's workbench as a sheet over the scene. The page is kept as the way its address and its
 * tests reach the workspace.
 */

import type { ReactElement } from "react"
import { TwinWorkspace } from "../../twin/workspace/TwinWorkspace"

/** The High-Speed Heterogeneous Network workbench, as a part of the Twin Workspace. */
export function HighSpeedHeteroPage(): ReactElement {
  return <TwinWorkspace />
}
