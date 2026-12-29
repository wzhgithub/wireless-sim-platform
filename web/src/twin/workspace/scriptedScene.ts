/**
 * The cast of a scene as its script places it: the stations and terminals of a scene of the
 * library, at the positions the scene gives them, before any run is made of it.
 *
 * The workspace opens on a place with no run on screen: the scene is drawn from what the scene's
 * document says, so that the place is shown with its stations and terminals as the script sets
 * them out, and the bar says plainly that nothing has been computed. The cast is shaped as a
 * run's playback lists its nodes, so that the viewports and the lists draw it unchanged.
 */

import type { PlaybackNodeInfoJson, TwinSceneBundleJson, TwinVenueJson } from "../api/types"
import { initialDraft } from "../workbench/liveEditModel"

/** A run's shape for a scene that has not been run: its cast and its length, and nothing measured. */
export interface ScriptedScene {
  readonly cast: readonly PlaybackNodeInfoJson[]
  readonly durationS: number
  readonly scenarioId: string
}

/** The cast of a scene's script, in the order of its ids; the stations first, as a run lists them. */
export function scriptedSceneOf(bundle: TwinSceneBundleJson, venue: TwinVenueJson): ScriptedScene {
  const draft = initialDraft(bundle, venue)
  const ids = [...draft.stationIds, ...Object.keys(draft.scenario.nodes).filter((id) => !draft.stationIds.includes(id)).sort()]
  const cast = ids.flatMap((nodeId): PlaybackNodeInfoJson[] => {
    const node = draft.scenario.nodes[nodeId]
    const profile = draft.scenario.node_profiles[node?.profile_id ?? ""]
    if (node === undefined || profile === undefined) {
      return []
    }
    // What kind of terminal a node is lives in the node's own metadata, where every scene the
    // engine runs writes it (`terminal_type`, with the route a mover follows and its speed). A
    // profile says only what a node's role, its mobility and its interfaces are, and has no
    // metadata: it is asked only for a scene that left the type off its nodes.
    const type = terminalTypeOf(node["metadata"]) || terminalTypeOf(profile["metadata"])
    // A node keeps the role its profile gives it: a relay is drawn as the station it stands in for,
    // and is counted among the nodes in support of the terminals, not among the base stations.
    const role = profile.role
    return [
      {
        node_id: nodeId,
        role,
        terminal_type: type,
        position_m: node.position_m,
        serving_node_id: null,
      },
    ]
  })
  return { cast, durationS: draft.scenario.duration_s, scenarioId: draft.scenario.scenario_id }
}

/** The type a node's metadata gives it, as its own word; empty where the metadata is not an object or does not name one. */
function terminalTypeOf(metadata: unknown): string {
  if (typeof metadata !== "object" || metadata === null) {
    return ""
  }
  const type = (metadata as Record<string, unknown>)["terminal_type"]
  return typeof type === "string" ? type : ""
}
