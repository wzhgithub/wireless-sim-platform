/**
 * The playback of a run, which is now a mode of the Twin Workspace (ADR-0014): its address, naming
 * a run, opens the workspace playing that run — the place filling the window with the playback
 * floating over it, and the stations, the terminals and the data of the window at the playhead in
 * the panel docked at the right. The page is kept as the way its address and its tests reach the
 * workspace; the mode itself is `twin/workspace/PlaybackMode`.
 */

import type { ReactElement } from "react"
import { TwinWorkspace } from "../../twin/workspace/TwinWorkspace"

/** The playback of a run, as a mode of the Twin Workspace; the page's address names the run. */
export function TwinPlaybackPage(): ReactElement {
  return <TwinWorkspace />
}
