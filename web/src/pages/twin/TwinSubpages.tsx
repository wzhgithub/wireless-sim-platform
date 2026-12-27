/**
 * The twin's subpages (features 53, 54, 55, 61 and 71): the comparison of the algorithm engines, the
 * orchestration of the real job pipeline, the Run Data Center, the live data of a Live Site, and the
 * library of the factory's demonstrations. Each is now a part of the Twin Workspace (ADR-0014): its
 * address opens the workspace with a sheet over the scene that holds what the page held. The pages
 * are kept as the way their addresses and their tests reach the workspace; the shell a page of
 * the twin still takes when it is printed as a report is `twin/highspeed/SubpageShell`'s.
 */

import type { ReactElement } from "react"
import { TwinWorkspace } from "../../twin/workspace/TwinWorkspace"

export { SubpageShell } from "../../twin/highspeed/SubpageShell"

/** The comparison of the algorithm engines (feature 53). */
export function TwinAlgorithmsPage(): ReactElement {
  return <TwinWorkspace />
}

/** The orchestration of the real job pipeline (feature 54). */
export function TwinPipelinePage(): ReactElement {
  return <TwinWorkspace />
}

/** The Run Data Center (features 30–33, 55 and 60). */
export function TwinDataCenterPage(): ReactElement {
  return <TwinWorkspace />
}

/** The live data of a Live Site as it reaches the platform (feature 61). */
export function TwinRealtimePage(): ReactElement {
  return <TwinWorkspace />
}

/** The library of the factory's demonstrations (features 48 and 71). */
export function TwinDemosPage(): ReactElement {
  return <TwinWorkspace />
}
