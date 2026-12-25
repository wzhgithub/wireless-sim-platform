/**
 * The factory's five sixty-second demonstrations (features 48 and 71): which scenes of the library
 * are the demonstrations, what each one's script does, and the one disturbance a person may add to
 * a copy of one before running it — a base station taken off the air for a while.
 *
 * A disturbance is added the way the platform itself scripts one: as actions of the scene's
 * timeline, which the gateway turns into writes of a node's `node.enabled` at their moments when
 * the scene is run. Nothing is simulated in the console: the page shows the script it will send,
 * and the run the gateway makes of it is what the person then plays back.
 */

import type { TimelineActionJson, TwinSceneBundleJson, TwinSceneBundleSummaryJson } from "../api/types"
import { nodesOfBundle, roleOf } from "./nodeMix"

/** The venue of the factory hall, whose scenes are the demonstrations. */
export const FACTORY_VENUE_ID = "factory-demo"

/** How long each demonstration runs. */
export const DEMO_DURATION_S = 60

/** The prefix every action a disturbance adds to a scene's script carries. */
export const DISTURBANCE_PREFIX = "disturbance-"

/** The demonstrations among a scene listing: the scenes of the factory hall, in the library's order. */
export function factoryDemosOf(bundles: readonly TwinSceneBundleSummaryJson[]): readonly TwinSceneBundleSummaryJson[] {
  return bundles.filter((bundle) => bundle.venue_id === FACTORY_VENUE_ID)
}

/** The base stations of a scene: the nodes a demonstration may take off the air. */
export function stationsOf(bundle: TwinSceneBundleJson): readonly string[] {
  return nodesOfBundle(bundle)
    .filter((node) => roleOf(bundle, node) === "gateway")
    .map((node) => node["node_id"])
    .filter((id): id is string => typeof id === "string")
    .sort((earlier, later) => earlier.localeCompare(later))
}

/** A station taken off the air for a while: from `atS` for `durationS` seconds. */
export interface StationOutage {
  readonly stationId: string
  readonly atS: number
  readonly durationS: number
}

/** Whether a timeline action is one a disturbance added. */
export const isDisturbance = (action: TimelineActionJson): boolean => action.action_id.startsWith(DISTURBANCE_PREFIX)

/** A copy of a scene without the actions a disturbance added; the script it shipped with is left as it was. */
export function withoutDisturbances(bundle: TwinSceneBundleJson): TwinSceneBundleJson {
  return { ...bundle, timeline_actions: bundle.timeline_actions.filter((action) => !isDisturbance(action)) }
}

/**
 * A copy of a scene with one base station switched off at `atS` and switched on again
 * `durationS` seconds later, as two actions of its script. Any disturbance added before is
 * replaced, so that adding one twice leaves a single pair of actions. The times stay inside the
 * scene's run, as its contract requires.
 */
export function withStationOutage(bundle: TwinSceneBundleJson, outage: StationOutage): TwinSceneBundleJson {
  const latest = bundle.scenario.duration_s
  const atS = Math.min(Math.max(outage.atS, 0), latest)
  const backAtS = Math.min(atS + Math.max(outage.durationS, 0), latest)
  const base = withoutDisturbances(bundle)
  const actions: TimelineActionJson[] = [
    ...base.timeline_actions,
    { action_id: `${DISTURBANCE_PREFIX}${outage.stationId}-off`, kind: "station_switch", at_s: atS, target_id: outage.stationId, params: { on: false } },
    { action_id: `${DISTURBANCE_PREFIX}${outage.stationId}-on`, kind: "station_switch", at_s: backAtS, target_id: outage.stationId, params: { on: true } },
  ]
  return {
    ...base,
    timeline_actions: actions.sort((earlier, later) => earlier.at_s - later.at_s || earlier.action_id.localeCompare(later.action_id)),
  }
}

/** One action of a scene's script, as the page lists it. */
export interface TimelineRow {
  readonly actionId: string
  readonly atS: number
  readonly word: string
  readonly targetId: string
  readonly detail: string
  /** True of an action a person added as a disturbance. */
  readonly disturbance: boolean
}

/** The kind of an action in a word; one the page has no word for is named as it was given. */
export function actionWord(kind: string): string {
  const words: Readonly<Record<string, string>> = { move: "移动", station_switch: "基站启停", interference: "干扰", sample: "采样" }
  return words[kind] ?? kind
}

/** What an action says of what it does, from the parameters it carries. */
function detailOf(action: TimelineActionJson): string {
  const params = action.params
  if (action.kind === "station_switch") {
    return params["on"] === false ? "关闭基站" : "开启基站"
  }
  const route = params["route_id"]
  const metric = params["metric"]
  const waypoint = params["waypoint_index"]
  const parts = [
    typeof route === "string" ? `沿路线 ${route}` : "",
    typeof waypoint === "number" ? `到第 ${waypoint + 1} 个航点` : "",
    typeof metric === "string" ? `采样 ${metric}` : "",
  ]
  return parts.filter((part) => part !== "").join("，")
}

/** The script of a scene in the order it runs, each action named with what it does. */
export function timelineRowsOf(bundle: TwinSceneBundleJson): readonly TimelineRow[] {
  return [...bundle.timeline_actions]
    .sort((earlier, later) => earlier.at_s - later.at_s || earlier.action_id.localeCompare(later.action_id))
    .map((action) => ({
      actionId: action.action_id,
      atS: action.at_s,
      word: actionWord(action.kind),
      targetId: action.target_id,
      detail: detailOf(action),
      disturbance: isDisturbance(action),
    }))
}

/** How long a demonstration runs: the duration of its scenario. */
export function durationOf(bundle: TwinSceneBundleJson): number {
  return bundle.scenario.duration_s
}
