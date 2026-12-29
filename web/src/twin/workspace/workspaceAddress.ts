/**
 * What the address of the Twin Workspace names: the part it opens, and — where it is the address
 * of a run, a scene or a place — how the scene is to be shown.
 *
 * The first four names are the workspace's own: the part, a playback's run, a workbench's scene and
 * the place. The rest are the options a link may carry when it opens a target in the console
 * (`open_in_viewport`): the view to open it with, the node to follow, whether a playback plays at
 * once and starts again at its end, the panel to open beside it, and whether the small view is
 * shown. A link is written by an agent and read by a person, so nothing in it is trusted: a value
 * the console does not know is left out, as if it had not been written, and nothing is thrown.
 *
 * The module keeps nothing and reads nothing but what it is given.
 */

import type { CameraPresetId } from "../shared/cameraPresets"
import { CAMERA_PRESETS } from "../shared/cameraPresets"
import { playbackOptionsFromSearch } from "../playback/usePlaybackController"
import { workspacePartOf } from "./workspaceRoutes"
import type { WorkspacePart } from "./workspaceRoutes"

/** The name in the query string of a playback's run. */
export const RUN_ID_PARAMETER = "run_id"

/** The panels the console opens beside a scene, by the names a link gives them. */
export const WORKSPACE_PANELS = ["open", "collapsed", "monitor", "edit", "analysis"] as const

export type WorkspacePanel = (typeof WORKSPACE_PANELS)[number]

/** The most characters the id of a followed node may have, as a link that carries it allows. */
export const MOST_FOLLOWED_NODE_ID_CHARS = 128

/**
 * How the address asks the workspace to open a scene: the view, the node followed, whether the
 * small view is shown, and the dock beside the scene. What the address does not say is left to the
 * page: a view is undefined, a node null, a switch undefined, and the dock `open`.
 */
export interface WorkspaceView {
  /** The view the address asks for; undefined where it names none, or names one the console does not have. */
  readonly preset: CameraPresetId | undefined
  /** The terminal the address asks the views to follow; null where it names none, or names one a link may not carry. */
  readonly followNodeId: string | null
  /** The dock beside the scene, as the address asks for it. */
  readonly panel: WorkspacePanel
  /** Whether the address asks for the small view; undefined where it says nothing, or says it another way. */
  readonly pip: boolean | undefined
}

/** What the address names: the part, the run, the scene and the place, and how the scene is to be shown. */
export interface WorkspaceAddress extends WorkspaceView {
  readonly part: WorkspacePart
  readonly runId: string | null
  readonly bundleId: string | null
  readonly venueId: string | null
  /** Whether the address asks a playback to play at once, and to start again at its end; undefined where it says nothing. */
  readonly autoplay: boolean | undefined
  readonly loop: boolean | undefined
}

/**
 * Whether a text holds a control character, which a link may not carry in an id: the characters of
 * Unicode's class `Cc` — those below the space, and the delete character with those after it to
 * the application program command ones.
 */
function holdsControlCharacter(text: string): boolean {
  for (const character of text) {
    const code = character.codePointAt(0) ?? 0
    if (code <= 0x1f || (code >= 0x7f && code <= 0x9f)) {
      return true
    }
  }
  return false
}

/** The view the address asks for: a named view's own name, or undefined where the address names none the console has. */
function presetIn(searchParams: URLSearchParams): CameraPresetId | undefined {
  const value = searchParams.get("preset")?.trim() ?? ""
  return CAMERA_PRESETS.find((preset) => preset.id === value)?.id
}

/** The id of the node the address asks the views to follow, or null where it names none a link may carry. */
function followedNodeIn(searchParams: URLSearchParams): string | null {
  const written = searchParams.get("follow_node_id")
  if (written === null) {
    return null
  }
  // The whole id is kept out where it holds a control character anywhere — even one that trimming
  // would take off its ends — as the link that would carry it refuses it: a line break ends a link.
  const value = written.trim()
  if (value === "" || value.length > MOST_FOLLOWED_NODE_ID_CHARS || holdsControlCharacter(written)) {
    return null
  }
  return value
}

/** The dock the address asks for: one of the panels by name, and the dock as it stands where the name is not one of them. */
function panelIn(searchParams: URLSearchParams): WorkspacePanel {
  const value = searchParams.get("panel")
  return value !== null && (WORKSPACE_PANELS as readonly string[]).includes(value) ? (value as WorkspacePanel) : "open"
}

/**
 * Whether the address says yes or no for one switch; undefined where it says nothing, or says it
 * another way. A yes is `1`, `true`, `on` or `yes` in any letter case, or the name on its own; a no
 * is `0`, `false`, `off` or `no`.
 */
function switchIn(searchParams: URLSearchParams, name: string): boolean | undefined {
  const value = searchParams.get(name)
  if (value === null) {
    return undefined
  }
  if (value === "" || /^(?:1|true|on|yes)$/i.test(value)) {
    return true
  }
  return /^(?:0|false|off|no)$/i.test(value) ? false : undefined
}

/** What an address names, read from its path and its query string. Nothing it says wrongly is thrown. */
export function workspaceAddressOf(pathname: string, searchParams: URLSearchParams): WorkspaceAddress {
  const runId = (searchParams.get(RUN_ID_PARAMETER) ?? "").trim()
  const playback = playbackOptionsFromSearch(searchParams.toString())
  return {
    part: workspacePartOf(pathname),
    runId: runId === "" ? null : runId,
    bundleId: (searchParams.get("bundle_id") ?? "").trim() || null,
    venueId: (searchParams.get("venue") ?? "").trim() || null,
    preset: presetIn(searchParams),
    followNodeId: followedNodeIn(searchParams),
    panel: panelIn(searchParams),
    pip: switchIn(searchParams, "pip"),
    autoplay: playback.autoplay,
    loop: playback.loop,
  }
}
