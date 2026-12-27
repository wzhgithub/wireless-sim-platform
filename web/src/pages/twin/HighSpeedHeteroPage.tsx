/**
 * The High-Speed Heterogeneous Network Simulation (feature 71), which is now a part of the Twin
 * Workspace (ADR-0014): its address opens the workspace on the high-speed corridor, drawn in the
 * workspace's own scene with the corridor's controls in the panel beside it (`CorridorMode`), and
 * no sheet over the scene. The page is kept as the way its address and its tests reach the
 * workspace.
 */

import type { ReactElement } from "react"
import { TwinWorkspace } from "../../twin/workspace/TwinWorkspace"

/** The high-speed corridor's address, which opens the Twin Workspace on the corridor. */
export function HighSpeedHeteroPage(): ReactElement {
  return <TwinWorkspace />
}
