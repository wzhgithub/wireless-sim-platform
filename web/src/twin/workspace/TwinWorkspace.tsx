/**
 * The Twin Workspace: the one screen of the Digital Twin (ADR-0014, "one place, one screen").
 *
 * What the address names decides what the workspace opens on. Its own address opens the opening
 * view of a place — the Binjiang park first. The addresses of the nine pages the workspace
 * gathered still open what they opened: the workbench's address opens the workspace on its scene
 * library and its edits; a playback address that names a run opens the workspace playing that
 * run; the high-speed corridor's address opens the workspace on the corridor, drawn in its scene;
 * and the addresses of the algorithm engines, the job pipeline, the run data centre, the live data
 * and the demonstrations open the sheet that holds what each page held.
 *
 * Every twin page is wrapped in the providers a twin page keeps, so that the one choice of words
 * holds everywhere and a notice a part of the workspace pushes is shown.
 */

import type { ReactElement } from "react"
import { useLocation, useSearchParams } from "react-router-dom"
import { TwinPageProviders } from "../shared/TwinPageProviders"
import { ToastStack } from "../shared/ToastStack"
import { workspacePartOf } from "./workspaceRoutes"
import type { WorkspacePart } from "./workspaceRoutes"
import { VenueMode } from "./VenueMode"
import { WorkbenchMode } from "./WorkbenchMode"
import { PlaybackMode } from "./PlaybackMode"
import { CorridorMode } from "./CorridorMode"
import { HIGH_SPEED_PRESET_ID } from "../architecture/shippedVenues"
import "./workspace.css"

/** Where a run's id is read from in a playback address. */
export const RUN_ID_PARAMETER = "run_id"

/** What the address names: the part, the run, the scene and the place. */
export interface WorkspaceAddress {
  readonly part: WorkspacePart
  readonly runId: string | null
  readonly bundleId: string | null
  readonly venueId: string | null
}

/** The part of the workspace an address opens, and what else the address names. */
export function workspaceAddressOf(pathname: string, searchParams: URLSearchParams): WorkspaceAddress {
  const part = workspacePartOf(pathname)
  const runId = (searchParams.get(RUN_ID_PARAMETER) ?? "").trim()
  return {
    part,
    runId: runId === "" ? null : runId,
    bundleId: (searchParams.get("bundle_id") ?? "").trim() || null,
    venueId: (searchParams.get("venue") ?? "").trim() || null,
  }
}

export interface TwinWorkspaceProps {
  /** The least time between two readings of how a recomputation stands; short where a test has no time to wait. */
  readonly pollMs?: number
}

/** The Twin Workspace, opened on the part its address names. */
export function TwinWorkspace({ pollMs }: TwinWorkspaceProps = {}): ReactElement {
  const location = useLocation()
  const [searchParams] = useSearchParams()
  const address = workspaceAddressOf(location.pathname, searchParams)
  return (
    <TwinPageProviders>
      <WorkspaceOf address={address} pollMs={pollMs} />
      <ToastStack />
    </TwinPageProviders>
  )
}

/** The part of the workspace the address names. */
function WorkspaceOf({ address, pollMs }: { readonly address: WorkspaceAddress; readonly pollMs?: number }): ReactElement {
  const sheetPart = isSheetPart(address.part) ? address.part : null
  if (address.part === "playback" && address.runId !== null) {
    // A playback address that names a run opens the workspace playing that run.
    return <PlaybackMode runId={address.runId} />
  }
  if (address.part === "workbench") {
    // The workbench address opens the workspace on its scene library and its edits.
    return <WorkbenchMode pollMs={pollMs} bundleId={address.bundleId} venueId={address.venueId} libraryOpen />
  }
  if (address.part === "high-speed" || (address.part === "overview" && address.venueId === HIGH_SPEED_PRESET_ID)) {
    // The corridor's address opens the workspace on the corridor, drawn in its scene with its controls beside it.
    return <CorridorMode />
  }
  return (
    <VenueMode
      venueId={address.venueId}
      sheet={sheetPart}
      playbackAsked={address.part === "playback" && address.runId === null}
    />
  )
}

/** Whether a part is a page the workspace gathered, which opens as a sheet over the scene. */
function isSheetPart(part: WorkspacePart): part is Exclude<WorkspacePart, "overview" | "workbench" | "playback" | "high-speed"> {
  return part !== "overview" && part !== "workbench" && part !== "playback" && part !== "high-speed"
}
