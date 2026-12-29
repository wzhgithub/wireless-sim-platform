/**
 * The Twin Workspace: the one screen of the Digital Twin (ADR-0014, "one place, one screen").
 *
 * What the address names decides what the workspace opens on. Its own address opens the opening
 * view of a place — the walking campus first. The addresses of the nine pages the workspace
 * gathered still open what they opened: the workbench's address opens the workspace on its scene
 * library and its edits; a playback address that names a run opens the workspace playing that
 * run; the high-speed corridor's address opens the workspace on the corridor, drawn in its scene;
 * and the addresses of the algorithm engines, the job pipeline, the run data centre, the live data
 * and the demonstrations open the sheet that holds what each page held.
 *
 * What else the address says — the view to open the scene with, the node to follow, whether the
 * playback plays at once, the panel to open beside the scene and whether the small view is shown —
 * reaches every mode, as a link carries these when it opens a scene, a run or a place in the console
 * (`./workspaceAddress`). How the dock stands is the address's to say, and stays the address's when a
 * person opens or closes it, so that the address of what is on screen names what is on screen.
 *
 * Every twin page is wrapped in the providers a twin page keeps, so that the one choice of words
 * holds everywhere and a notice a part of the workspace pushes is shown.
 */

import type { ReactElement } from "react"
import { useLocation, useNavigate, useSearchParams } from "react-router-dom"
import { TwinPageProviders } from "../shared/TwinPageProviders"
import { ToastStack } from "../shared/ToastStack"
import { isCorridorPlace } from "./workspaceRoutes"
import type { WorkspacePart } from "./workspaceRoutes"
import { workspaceAddressOf } from "./workspaceAddress"
import type { WorkspaceAddress, WorkspacePanel, WorkspaceView } from "./workspaceAddress"
import { VenueMode } from "./VenueMode"
import { WorkbenchMode } from "./WorkbenchMode"
import { PlaybackMode } from "./PlaybackMode"
import { CorridorMode } from "./CorridorMode"
import "./workspace.css"

/** What a mode of the workspace is handed besides the part it opens: the address's view, and the page's ways of answering it. */
interface ModeHanded {
  /** How the address asks the scene to be shown and the dock beside it to stand. */
  readonly view: WorkspaceView
  /** Asks for the dock another way: opened again where it was collapsed, or open where it named a page. */
  readonly onPanelChange: (panel: WorkspacePanel) => void
  /** The least time between two readings of how a job stands; short where a test has no time to wait. */
  readonly pollMs?: number
}

export interface TwinWorkspaceProps {
  /** The least time between two readings of how a recomputation stands; short where a test has no time to wait. */
  readonly pollMs?: number
}

/** The Twin Workspace, opened on the part its address names. */
export function TwinWorkspace({ pollMs }: TwinWorkspaceProps = {}): ReactElement {
  const location = useLocation()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const address = workspaceAddressOf(location.pathname, searchParams)
  const view: WorkspaceView = { preset: address.preset, followNodeId: address.followNodeId, panel: address.panel, pip: address.pip }
  // The dock's standing is written into the address, where the address may already name it; opened
  // simply, it is no longer named there.
  const onPanelChange = (panel: WorkspacePanel): void => {
    const next = new URLSearchParams(searchParams)
    if (panel === "open") {
      next.delete("panel")
    } else {
      next.set("panel", panel)
    }
    const search = next.toString()
    void navigate({ pathname: location.pathname, search: search === "" ? "" : `?${search}` })
  }
  const mode: ModeHanded = { view, onPanelChange, pollMs }
  return (
    <TwinPageProviders>
      <WorkspaceOf address={address} mode={mode} />
      <ToastStack />
    </TwinPageProviders>
  )
}

/** The part of the workspace the address names. */
function WorkspaceOf({ address, mode }: { readonly address: WorkspaceAddress; readonly mode: ModeHanded }): ReactElement {
  const sheetPart = isSheetPart(address.part) ? address.part : null
  if (address.part === "playback" && address.runId !== null) {
    // A playback address that names a run opens the workspace playing that run.
    return <PlaybackMode runId={address.runId} {...mode} />
  }
  if (address.part === "workbench") {
    // The workbench address opens the workspace on its scene library and its edits.
    return <WorkbenchMode pollMs={mode.pollMs} bundleId={address.bundleId} venueId={address.venueId} view={mode.view} onPanelChange={mode.onPanelChange} libraryOpen />
  }
  if (address.part === "high-speed" || isCorridorPlace(address.venueId)) {
    // The corridor's address opens the workspace on the corridor, drawn in its scene with its controls beside it.
    return <CorridorMode {...mode} />
  }
  return (
    <VenueMode venueId={address.venueId} sheet={sheetPart} playbackAsked={address.part === "playback" && address.runId === null} autoplay={address.autoplay} {...mode} />
  )
}

/** Whether a part is a page the workspace gathered, which opens as a sheet over the scene. */
function isSheetPart(part: WorkspacePart): part is Exclude<WorkspacePart, "overview" | "workbench" | "playback" | "high-speed"> {
  return part !== "overview" && part !== "workbench" && part !== "playback" && part !== "high-speed"
}
