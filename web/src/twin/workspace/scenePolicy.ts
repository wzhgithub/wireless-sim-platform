/**
 * The scheduling policy a scene advertises, and the scene as it runs another of its schedulers.
 *
 * A station that mounts a Radio Interface scheduling in Physical Resource Blocks grants or
 * schedules them by a named order: `mac.prb_ofdma.v1` by round robin, proportional fairness or
 * priority, and `mac.ul_grant.v1` — the uplink a station grants — by an equal turn or by
 * proportional fairness. The order is a parameter of the MAC, so a scene says which one its stations
 * run, and which ones they may run follows from the MAC they mount. A scene whose stations take
 * fixed turns advertises nothing: it has no order to choose.
 *
 * This is read of the scene itself, so the monitor of any scene shows the choice where there is one
 * and nothing where there is not — never of which place the scene was made in (the record's Q5).
 * The names of the orders are the engine's own (`wsim/engine_ref/capability.py`).
 *
 * A station that belongs to a Live Site is looked at and never changed: its order is its own, and
 * a choice made for the scene reaches the other stations alone.
 */

import type { TwinSceneBundleJson } from "../api/types"
import { PRB_SCHEDULERS } from "../workbench/liveEditModel"

/** The orders a Radio Interface that schedules in blocks runs, by the id of the MAC it mounts, as the engine names them. */
const SCHEDULERS_OF_MAC: Readonly<Record<string, readonly string[]>> = {
  "mac.prb_ofdma.v1": PRB_SCHEDULERS,
  "mac.ul_grant.v1": ["rr", "pf"],
}

/** The orders the console knows, in the words a person reads them. */
const SCHEDULER_WORDS: Readonly<Record<string, string>> = {
  rr: "RR 等权轮询",
  pf: "PF 比例公平",
  priority: "优先级优先",
}

/** The roles of a profile a station mounts, as a scenario document writes them. */
const STATION_ROLES: readonly string[] = ["gateway", "relay"]

/** A value as a record, where it is one — and neither null nor an array; undefined where it is none. */
function recordOf(value: unknown): Record<string, unknown> | undefined {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : undefined
}

/** How a scheduler is named for a person: in the console's own words where it has them, and as the engine names it otherwise. */
export function schedulerWord(scheduler: string): string {
  return SCHEDULER_WORDS[scheduler] ?? scheduler
}

/** What the choice of a policy is for a scene: the MAC that schedules, the order the scene runs and the orders it may run. */
export interface ScenePolicy {
  /** The MAC the scene's stations mount that schedules in blocks, as the engine names it. */
  readonly mac: string
  /** The order the scene's stations run, as the first of them names it. */
  readonly current: string
  /** Every order that MAC runs, in the engine's order. */
  readonly choices: readonly string[]
  /** The stations that mount it and belong to a Live Site, in the order of their ids: they keep the order they run. */
  readonly lockedNodeIds: readonly string[]
}

/** A station of the scene that schedules by a named order. */
interface ScheduledStation {
  readonly nodeId: string
  readonly profileId: string
  readonly mac: string
  readonly scheduler: string
}

/**
 * The stations of the scene that schedule by a named order, in the order of their ids: each with
 * the profile it mounts, the MAC that schedules and the order that MAC runs. The first Radio
 * Interface of a station's profile that schedules is the one read; a MAC that runs no named order
 * is passed over.
 */
function scheduledStationsOf(bundle: TwinSceneBundleJson): readonly ScheduledStation[] {
  const scenario = recordOf(bundle.scenario)
  const profiles = recordOf(scenario?.["node_profiles"]) ?? {}
  const nodes = recordOf(scenario?.["nodes"]) ?? {}
  const stations: ScheduledStation[] = []
  for (const nodeId of Object.keys(nodes).sort()) {
    const node = recordOf(nodes[nodeId])
    const profileId = node?.["profile_id"]
    const profile = typeof profileId === "string" ? recordOf(profiles[profileId]) : undefined
    if (node === undefined || profileId === undefined || profile === undefined || !STATION_ROLES.includes(String(profile["role"]))) {
      continue
    }
    const interfaces = Array.isArray(profile["interfaces"]) ? profile["interfaces"] : []
    for (const mounted of interfaces) {
      const stack = recordOf(recordOf(mounted)?.["protocol_stack"])
      const mac = stack?.["type"]
      if (typeof mac !== "string") {
        continue
      }
      const choices = SCHEDULERS_OF_MAC[mac]
      if (choices === undefined) {
        continue
      }
      const scheduler = recordOf(stack?.["params"])?.["scheduler"]
      stations.push({ nodeId, profileId: String(profileId), mac, scheduler: typeof scheduler === "string" && scheduler !== "" ? scheduler : (choices[0] ?? "") })
      break
    }
  }
  return stations
}

/**
 * The scheduling policy a scene advertises, read of the stations it mounts: which order they run
 * and which ones they may run. Null where no station of the scene schedules by a named order, so
 * that a page offers no choice there. `lockedNodeIds` names the stations a Live Site owns.
 */
export function scenePolicyOf(bundle: TwinSceneBundleJson, lockedNodeIds: readonly string[] = []): ScenePolicy | null {
  const stations = scheduledStationsOf(bundle)
  const first = stations[0]
  if (first === undefined) {
    return null
  }
  return {
    mac: first.mac,
    current: first.scheduler,
    choices: SCHEDULERS_OF_MAC[first.mac] ?? [first.scheduler],
    lockedNodeIds: stations.filter((station) => station.mac === first.mac && lockedNodeIds.includes(station.nodeId)).map((station) => station.nodeId),
  }
}

/** The interfaces of a profile with every one that mounts `mac` set to run `scheduler`; the others as they were. */
function interfacesUnder(profile: Record<string, unknown>, mac: string, scheduler: string): unknown[] {
  return (Array.isArray(profile["interfaces"]) ? profile["interfaces"] : []).map((mounted) => {
    const item = recordOf(mounted)
    const stack = recordOf(item?.["protocol_stack"])
    return item !== undefined && stack !== undefined && stack["type"] === mac
      ? { ...item, protocol_stack: { ...stack, params: { ...recordOf(stack["params"]), scheduler } } }
      : mounted
  })
}

/** A profile id of a station's own, `after` the one it shared: one no other profile of the scene has. */
function ownProfileIdOf(profiles: Record<string, unknown>, shared: string, scheduler: string): string {
  let candidate = `${shared}-${scheduler}`
  for (let count = 2; profiles[candidate] !== undefined; count += 1) {
    candidate = `${shared}-${scheduler}-${String(count)}`
  }
  return candidate
}

/**
 * The scene as it runs `scheduler` instead of the order its stations run: the same scene, with that
 * one parameter set on every station that mounts the policy's MAC and is not a Live Site's. Nothing
 * else of the scene is touched — not its terminals, its place, its script or its id — and the scene
 * asked of is not changed.
 *
 * Stations that share a profile with one of the Live Site's are given a profile of their own with
 * the new order, so that the station of the Live Site keeps its own profile and its own order.
 *
 * The scene itself is answered where the scheduler is the one every such station already runs, or
 * is not one the MAC runs, or where every station that mounts it belongs to a Live Site.
 */
export function sceneUnderScheduler(bundle: TwinSceneBundleJson, policy: ScenePolicy, scheduler: string): TwinSceneBundleJson {
  if (!policy.choices.includes(scheduler)) {
    return bundle
  }
  // Which stations of each profile change their order, and which keep it.
  const ofProfile = new Map<string, { changed: string[]; kept: number }>()
  let reschedules = false
  for (const station of scheduledStationsOf(bundle)) {
    if (station.mac !== policy.mac) {
      continue
    }
    const group = ofProfile.get(station.profileId) ?? { changed: [], kept: 0 }
    if (policy.lockedNodeIds.includes(station.nodeId)) {
      group.kept += 1
    } else {
      group.changed.push(station.nodeId)
      reschedules = reschedules || station.scheduler !== scheduler
    }
    ofProfile.set(station.profileId, group)
  }
  if (!reschedules) {
    return bundle
  }
  const scenario = recordOf(bundle.scenario) ?? {}
  const nodes: Record<string, unknown> = { ...(recordOf(scenario["nodes"]) ?? {}) }
  const profiles: Record<string, unknown> = { ...(recordOf(scenario["node_profiles"]) ?? {}) }
  for (const [sharedId, group] of ofProfile) {
    const shared = recordOf(profiles[sharedId])
    if (shared === undefined || group.changed.length === 0) {
      continue
    }
    const rescheduled = { ...shared, interfaces: interfacesUnder(shared, policy.mac, scheduler) }
    if (group.kept === 0) {
      profiles[sharedId] = rescheduled
      continue
    }
    // A station of the Live Site keeps the shared profile: the others move to a copy of their own.
    const ownId = ownProfileIdOf(profiles, sharedId, scheduler)
    profiles[ownId] = { ...rescheduled, profile_id: ownId }
    for (const nodeId of group.changed) {
      nodes[nodeId] = { ...recordOf(nodes[nodeId]), profile_id: ownId }
    }
  }
  return { ...bundle, scenario: { ...bundle.scenario, ...scenario, nodes, node_profiles: profiles } as TwinSceneBundleJson["scenario"] }
}
