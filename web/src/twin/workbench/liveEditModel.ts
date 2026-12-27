/**
 * The scene of a twin session as the workbench holds and changes it, and the live edits it sends
 * to the gateway.
 *
 * The gateway keeps the scene of a session itself, and answers an edit twice: with an estimate,
 * and with a run. It never hands the edited scene back, so the workbench keeps a copy of its own:
 * a *draft*, made of the scenario, the venue and the timeline. Every edit the person makes is
 * written into the draft here and sent to the gateway as the patches of a live edit, in the same
 * words the gateway's own `wsim.twin.live` uses — so that the two stay one scene.
 *
 * An edit is written so that it can be undone. As a patch is applied to the draft, the value it
 * replaced is kept: those values, in the opposite order, are what the gateway is asked to set
 * again to undo the edit. An edit that changes nothing until its moment (a station switched, a
 * jammer started) is a timed action of the timeline from that moment on, so its opposite is the
 * state the station had at that moment.
 *
 * Some changes are no live edit: a parameter of a control policy, the way a terminal moves, a
 * timed move or a reading of the timeline. Those are written into the draft alone, and a session
 * is opened on the draft as a scene — which is also how they are undone.
 *
 * Nothing here asks the gateway anything, and nothing here reads a clock.
 */

import type {
  BindingMapJson,
  CoverageGridRequestJson,
  LiveEditPatchJson,
  NodeRole,
  TimelineActionJson,
  TwinSceneBundleJson,
  TwinVenueJson,
  TwinVenueRefJson,
  Vec3,
  VenueObstacleJson,
  VenueRouteJson,
} from "../api/types"

// -- the scenario as a document ------------------------------------------------------

/** A reference to an engine primitive with its parameters, as a scenario document writes it. */
export interface ModelRefDocument {
  readonly type: string
  readonly version: string
  readonly params: Record<string, unknown>
  readonly [key: string]: unknown
}

/** One Radio Interface of a node profile. */
export interface RadioInterfaceDocument {
  readonly interface_id: string
  readonly band_center_hz: number
  readonly bandwidth_hz: number
  readonly tx_power_dbm: number
  readonly antenna: ModelRefDocument
  readonly protocol_stack: ModelRefDocument
  readonly [key: string]: unknown
}

/** One node profile: a role, a way of moving, and the Radio Interfaces it mounts. */
export interface NodeProfileDocument {
  readonly profile_id: string
  readonly role: NodeRole
  readonly mobility: ModelRefDocument
  readonly interfaces: readonly RadioInterfaceDocument[]
  readonly [key: string]: unknown
}

/** One node of the scenario. */
export interface NodeDocument {
  readonly node_id: string
  readonly profile_id: string
  readonly position_m: Vec3
  readonly subnet_ids: readonly string[]
  readonly [key: string]: unknown
}

/** One traffic flow. */
export interface TrafficFlowDocument {
  readonly flow_id: string
  readonly src_node_id: string
  readonly dst_node_id: string
  readonly model: ModelRefDocument
  readonly start_s: number
  readonly stop_s: number | null
  readonly packet_size_bytes: number
  readonly mcs: number
  readonly [key: string]: unknown
}

/** One jammer: the node and Radio Interface that emit, and when. */
export interface JammerDocument {
  readonly jammer_id: string
  readonly node_id: string
  readonly interface_id: string
  readonly start_s: number
  readonly stop_s: number | null
  readonly [key: string]: unknown
}

/** One fault rule and what it covers. */
export interface FaultDocument {
  readonly fault_id: string
  readonly rule: ModelRefDocument
  readonly target_scope: {
    readonly node_ids?: readonly string[]
    readonly interface_refs?: readonly { readonly node_id: string }[]
    readonly subnet_ids?: readonly string[]
    readonly roles?: readonly string[]
    readonly all_nodes?: boolean
  }
  readonly [key: string]: unknown
}

/** One binding of a control policy plugin. */
export interface PluginBindingDocument {
  readonly instance_id: string
  readonly plugin_id: string
  readonly plugin_version: string
  readonly params: Record<string, unknown>
  readonly [key: string]: unknown
}

/** The scenario, in the words `ScenarioSpec` is written in; only what the workbench edits is named. */
export interface ScenarioDocument {
  readonly scenario_id: string
  readonly duration_s: number
  readonly base_seed: number
  readonly nodes: Readonly<Record<string, NodeDocument>>
  readonly node_profiles: Readonly<Record<string, NodeProfileDocument>>
  readonly traffic_flows: Readonly<Record<string, TrafficFlowDocument>>
  readonly jammers: Readonly<Record<string, JammerDocument>>
  readonly faults: Readonly<Record<string, FaultDocument>>
  readonly plugin_bindings: Readonly<Record<string, PluginBindingDocument>>
  readonly [key: string]: unknown
}

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value)

/** The scenario document, with each of its tables there even when a scene left one out. */
function readScenario(value: unknown): ScenarioDocument {
  const source = isRecord(value) ? value : {}
  const table = (key: string): Record<string, never> => (isRecord(source[key]) ? source[key] : {}) as Record<string, never>
  return {
    ...source,
    scenario_id: String(source["scenario_id"] ?? ""),
    duration_s: typeof source["duration_s"] === "number" ? source["duration_s"] : 0,
    base_seed: typeof source["base_seed"] === "number" ? source["base_seed"] : 0,
    nodes: table("nodes") as unknown as Record<string, NodeDocument>,
    node_profiles: table("node_profiles") as unknown as Record<string, NodeProfileDocument>,
    traffic_flows: table("traffic_flows") as unknown as Record<string, TrafficFlowDocument>,
    jammers: table("jammers") as unknown as Record<string, JammerDocument>,
    faults: table("faults") as unknown as Record<string, FaultDocument>,
    plugin_bindings: table("plugin_bindings") as unknown as Record<string, PluginBindingDocument>,
  } as ScenarioDocument
}

const STATION_ROLES: readonly string[] = ["gateway", "relay"]

/** The draft of a session's scene: what the workbench shows and changes. */
export interface WorkbenchDraft {
  readonly scenario: ScenarioDocument
  readonly venue: TwinVenueJson
  /** The scene's script: the actions it was made with, and those the session's edits added. */
  readonly timeline: readonly TimelineActionJson[]
  readonly bindingMap: BindingMapJson
  /** Every Base Station of the scenario, in id order. */
  readonly stationIds: readonly string[]
  /** Every Terminal Node of the scenario, in id order. */
  readonly terminalIds: readonly string[]
  /** The nodes the venue's Live Site owns: looked at, never changed. */
  readonly lockedNodeIds: readonly string[]
  /** The bodies the venue's Live Site owns. */
  readonly lockedObstacleIds: readonly string[]
}

/** The draft a session opens on: the scene as it was saved, in its venue. */
export function initialDraft(bundle: TwinSceneBundleJson, venue: TwinVenueJson): WorkbenchDraft {
  const scenario = readScenario(bundle.scenario)
  const roleOf = (nodeId: string): string => {
    const node = scenario.nodes[nodeId]
    return node === undefined ? "" : (scenario.node_profiles[node.profile_id]?.role ?? "")
  }
  const ids = Object.keys(scenario.nodes).sort()
  const stations = ids.filter((nodeId) => STATION_ROLES.includes(roleOf(nodeId)))
  const terminals = ids.filter((nodeId) => roleOf(nodeId) === "terminal")
  const bindingMap: BindingMapJson = isRecord(bundle.binding_map)
    ? (bundle.binding_map as BindingMapJson)
    : { raw_to_node_id: {}, raw_to_interface_id: {}, raw_time_origin_iso: "" }
  return {
    scenario,
    venue,
    timeline: [...bundle.timeline_actions],
    bindingMap,
    stationIds: stations,
    terminalIds: terminals,
    lockedNodeIds: [...venue.site_boundary.locked_node_ids],
    lockedObstacleIds: [...venue.site_boundary.locked_obstacle_ids],
  }
}

/** The same draft with its scenario, its venue or its timeline replaced. */
function withParts(
  draft: WorkbenchDraft,
  parts: { readonly scenario?: ScenarioDocument; readonly venue?: TwinVenueJson; readonly timeline?: readonly TimelineActionJson[] },
): WorkbenchDraft {
  return { ...draft, ...parts }
}

/** The profile a node mounts. */
export function profileOf(draft: WorkbenchDraft, nodeId: string): NodeProfileDocument | undefined {
  const node = draft.scenario.nodes[nodeId]
  return node === undefined ? undefined : draft.scenario.node_profiles[node.profile_id]
}

/** The role a node's profile gives it, as a scenario writes it. */
function roleOfNode(scenario: ScenarioDocument, nodeId: string): string {
  const node = scenario.nodes[nodeId]
  return node === undefined ? "" : (scenario.node_profiles[node.profile_id]?.role ?? "")
}

/** Whether a control scope covers a node. */
function scopeCovers(scope: FaultDocument["target_scope"], scenario: ScenarioDocument, nodeId: string): boolean {
  if (scope.all_nodes === true) {
    return true
  }
  if (scope.node_ids?.includes(nodeId) || scope.interface_refs?.some((ref) => ref.node_id === nodeId)) {
    return true
  }
  if (scope.roles?.includes(roleOfNode(scenario, nodeId))) {
    return true
  }
  const subnets = scenario.nodes[nodeId]?.subnet_ids ?? []
  return scope.subnet_ids?.some((subnet) => subnets.includes(subnet)) ?? false
}

/**
 * Whether a station is in service at a virtual time, as the gateway's estimator reads it: a fault
 * rule may take it out of service over a window, and a timed switch of the timeline — the scene's
 * own or one the session's edits added — sets it from its moment on.
 */
export function stationInService(draft: WorkbenchDraft, nodeId: string, atS: number): boolean {
  let inService = true
  for (const fault of Object.values(draft.scenario.faults)) {
    if (fault.rule.type !== "fault.node_outage.v1" || !scopeCovers(fault.target_scope, draft.scenario, nodeId)) {
      continue
    }
    const start = typeof fault.rule.params["start_s"] === "number" ? fault.rule.params["start_s"] : 0
    const end = fault.rule.params["end_s"]
    if (atS >= start && (typeof end !== "number" || atS < end)) {
      inService = false
    }
  }
  const switches = draft.timeline
    .map((action, index) => ({ action, index }))
    .filter(({ action }) => action.kind === "station_switch" && action.target_id === nodeId && action.at_s <= atS)
    .sort((left, right) => left.action.at_s - right.action.at_s || left.index - right.index)
  const last = switches.at(-1)?.action
  if (last !== undefined) {
    inService = paramsOf(last)["on"] !== false
  }
  return inService
}

/**
 * Whether a jammer is emitting at a virtual time. It emits only inside the window the scenario
 * gives it, `[start_s, stop_s)`, and within that window a timed action of the scene's timeline —
 * the scene's own or one the session's edits added — switches it off or on from its moment on.
 * The gateway refuses a live edit that switches a jammer outside its window, so an action outside
 * it is written into the scene's script instead.
 */
export function jammerIsEmittingAt(draft: WorkbenchDraft, jammerId: string, atS: number): boolean {
  const jammer = draft.scenario.jammers[jammerId]
  if (jammer === undefined || atS < jammer.start_s || (jammer.stop_s !== null && atS >= jammer.stop_s)) {
    return false
  }
  let on = true
  for (const action of draft.timeline) {
    if (action.kind === "interference" && paramsOf(action)["jammer_id"] === jammerId && action.at_s <= atS) {
      on = paramsOf(action)["on"] !== false
    }
  }
  return on
}

/** The jammer nearest to a point of the place, by its id; null when the scene has none. */
export function nearestJammerOf(draft: WorkbenchDraft, where: ReadonlyArray<number> | null): string | null {
  const distance = (jammer: JammerDocument): number => {
    const at = draft.scenario.nodes[jammer.node_id]?.position_m ?? [0, 0, 0]
    return where === null ? 0 : Math.hypot((at[0] ?? 0) - (where[0] ?? 0), (at[1] ?? 0) - (where[1] ?? 0))
  }
  const nearest = Object.values(draft.scenario.jammers).sort((left, right) => distance(left) - distance(right))[0]
  return nearest === undefined ? null : nearest.jammer_id
}

/**
 * The scenario with a jammer set to emit at a moment the scene's script switches it on at. The
 * gateway applies a timed switch to a run only while the jammer emits, so an action outside the
 * jammer's window would change nothing: the window is moved to begin at the action's moment, and
 * lasts as long as it did. An action inside the window leaves it where it is.
 */
export function jammerEmitsAt(scenario: ScenarioDocument, jammerId: string, atS: number): ScenarioDocument {
  const jammer = scenario.jammers[jammerId]
  if (jammer === undefined || atS < 0 || (atS >= jammer.start_s && (jammer.stop_s === null || atS < jammer.stop_s))) {
    return scenario
  }
  const stop = jammer.stop_s === null ? null : atS + (jammer.stop_s - jammer.start_s)
  return { ...scenario, jammers: { ...scenario.jammers, [jammerId]: { ...jammer, start_s: atS, stop_s: stop } } }
}

// -- locks ------------------------------------------------------------------------------

/** Whether the venue's Live Site owns a node. */
export const isLockedNode = (draft: WorkbenchDraft, nodeId: string): boolean => draft.lockedNodeIds.includes(nodeId)

/** Whether the venue's Live Site owns a body. */
export const isLockedObstacle = (draft: WorkbenchDraft, obstacleId: string): boolean => draft.lockedObstacleIds.includes(obstacleId)

/** Whether a body may be changed: not the site's, and not one the venue marks as not editable. */
export function obstacleIsEditable(draft: WorkbenchDraft, obstacleId: string): boolean {
  const obstacle = draft.venue.obstacles.find((item) => item.obstacle_id === obstacleId)
  return obstacle !== undefined && !obstacle.site_locked && obstacle.editable && !isLockedObstacle(draft, obstacleId)
}

/**
 * The first thing a set of patches would change although it belongs to the Live Site, as the
 * gateway's own `locked_violations` finds it: a locked station, through a patch aimed at it, at
 * one of its Radio Interfaces or at a jammer on it, or a locked body. Null when nothing is.
 */
export function lockedViolation(draft: WorkbenchDraft, patches: readonly LiveEditPatchJson[]): string | null {
  for (const patch of patches) {
    if (patch.target_kind === "obstacle") {
      if (isLockedObstacle(draft, patch.target_id)) {
        return patch.target_id
      }
      continue
    }
    let nodeId: string | null = null
    if (patch.target_kind === "node") {
      nodeId = patch.target_id
    } else if (patch.target_kind === "radio_interface") {
      nodeId = patch.target_id.split("/")[0] ?? null
    } else if (patch.target_kind === "jammer") {
      nodeId = draft.scenario.jammers[patch.target_id]?.node_id ?? null
    }
    if (nodeId !== null && isLockedNode(draft, nodeId)) {
      return nodeId
    }
  }
  return null
}

// -- patches ------------------------------------------------------------------------------

/** One moment's patches of an edit: what the gateway takes as one `TwinLiveEditRequest`. */
export interface EditGroup {
  /** The virtual time the edit is made at. */
  readonly atS: number
  readonly patches: readonly LiveEditPatchJson[]
}

const keyOf = (patch: LiveEditPatchJson): string =>
  `${patch.target_kind}|${patch.target_id}|${patch.op === "set" ? `set:${patch.field}` : patch.op}`

/**
 * The patches with those repeated — the same field of the same thing — kept once, the last of
 * them: a gateway edit may switch a station only once, and a field set twice takes the second.
 */
export function coalescePatches(patches: readonly LiveEditPatchJson[]): LiveEditPatchJson[] {
  const kept = new Map<string, LiveEditPatchJson>()
  for (const patch of patches) {
    kept.set(keyOf(patch), patch)
  }
  // A patch keeps its place among those it does not repeat: the first place any of its kind had.
  const order: LiveEditPatchJson[] = []
  const seen = new Set<string>()
  for (const patch of patches) {
    const key = keyOf(patch)
    if (seen.has(key)) {
      continue
    }
    seen.add(key)
    order.push(kept.get(key) ?? patch)
  }
  return order
}

/** Gives a node a profile of its own, a copy of the one it shares; an edit to one node must not reach another. */
function ownProfile(scenario: ScenarioDocument, nodeId: string): { scenario: ScenarioDocument; profile: NodeProfileDocument } {
  const node = scenario.nodes[nodeId]
  if (node === undefined) {
    return { scenario, profile: undefined as unknown as NodeProfileDocument }
  }
  const sharedId = node.profile_id
  const ownId = `${sharedId}#${nodeId}`
  if (scenario.node_profiles[ownId] !== undefined) {
    return { scenario, profile: scenario.node_profiles[ownId] as NodeProfileDocument }
  }
  const shared = scenario.node_profiles[sharedId]
  if (shared === undefined) {
    return { scenario, profile: undefined as unknown as NodeProfileDocument }
  }
  const profile: NodeProfileDocument = { ...shared, profile_id: ownId, interfaces: shared.interfaces.map((item) => ({ ...item })) }
  return {
    scenario: { ...scenario, node_profiles: { ...scenario.node_profiles, [ownId]: profile }, nodes: { ...scenario.nodes, [nodeId]: { ...node, profile_id: ownId } } },
    profile,
  }
}

/** The profile written back into the scenario. */
function withProfile(scenario: ScenarioDocument, profile: NodeProfileDocument, nodeId: string): ScenarioDocument {
  const node = scenario.nodes[nodeId]
  const profiles = { ...scenario.node_profiles, [profile.profile_id]: profile }
  const nodes = node === undefined ? scenario.nodes : { ...scenario.nodes, [nodeId]: { ...node, profile_id: profile.profile_id } }
  return { ...scenario, node_profiles: profiles, nodes }
}

/** The interface with a field of its transmitter or its band set. */
function interfaceWith(interface_: RadioInterfaceDocument, field: string, value: unknown): RadioInterfaceDocument {
  if (field === "pointing_az_deg") {
    return { ...interface_, antenna: { ...interface_.antenna, params: { ...interface_.antenna.params, pointing_az_deg: value } } }
  }
  if (field === "prb_scheduler") {
    return {
      ...interface_,
      protocol_stack: { ...interface_.protocol_stack, params: { ...interface_.protocol_stack.params, scheduler: value } },
    }
  }
  return { ...interface_, [field]: value }
}

/** What a field of a Radio Interface holds now. */
function interfaceField(interface_: RadioInterfaceDocument, field: string): unknown {
  if (field === "pointing_az_deg") {
    return interface_.antenna.params["pointing_az_deg"]
  }
  if (field === "prb_scheduler") {
    return interface_.protocol_stack.params["scheduler"]
  }
  return (interface_ as unknown as Record<string, unknown>)[field]
}

/** The corners of a route as the mobility primitive names them: offsets from where the node sets out. */
function waypointsOf(route: VenueRouteJson, origin: readonly number[]): Record<string, unknown> {
  return {
    waypoints_m: route.waypoints_m.map((corner) => corner.map((value, axis) => value - (origin[axis] ?? 0))),
    speed_mps: route.default_speed_mps,
    closed_loop: route.closed_loop,
  }
}

export interface AppliedPatches {
  readonly draft: WorkbenchDraft
  /** What sets the scene back as it was, in the order that does so: the last patch's opposite first. */
  readonly inverses: readonly LiveEditPatchJson[]
}

/**
 * Writes an edit's patches into the draft as the gateway writes them into a session's scene
 * (`apply_live_edit` of `wsim.twin.live`), at the virtual time `atS`, under the edit's number
 * `editId`. A switch is a timed action of the timeline from `atS` on. What each patch replaced is
 * answered beside the draft, as the patches that undo the edit.
 */
export function applyPatches(draft: WorkbenchDraft, patches: readonly LiveEditPatchJson[], atS: number, editId: number): AppliedPatches {
  let scenario = draft.scenario
  let venue = draft.venue
  let timeline = draft.timeline
  const inverses: LiveEditPatchJson[] = []
  const opposite = (patch: LiveEditPatchJson, value: unknown): void => {
    inverses.push({ target_kind: patch.target_kind, target_id: patch.target_id, field: patch.field, op: "set", value })
  }

  for (const patch of coalescePatches(patches)) {
    if (patch.target_kind === "node") {
      const node = scenario.nodes[patch.target_id]
      if (node === undefined) {
        continue
      }
      if (patch.field === "enabled") {
        // What the station was is read before the switch is written into the timeline.
        const wasOn = stationInService({ ...draft, scenario, timeline }, patch.target_id, atS)
        timeline = [
          ...timeline,
          { action_id: `edit-${editId}-${patch.target_id}`, kind: "station_switch", at_s: atS, target_id: patch.target_id, params: { on: patch.value === true } },
        ]
        opposite(patch, wasOn)
      } else if (patch.field === "position_m") {
        scenario = { ...scenario, nodes: { ...scenario.nodes, [patch.target_id]: { ...node, position_m: patch.value as Vec3 } } }
        opposite(patch, node.position_m)
      } else if (patch.field === "speed_mps") {
        const own = ownProfile(scenario, patch.target_id)
        const speed = own.profile.mobility.params["speed_mps"]
        const profile: NodeProfileDocument = {
          ...own.profile,
          mobility: { ...own.profile.mobility, params: { ...own.profile.mobility.params, speed_mps: patch.value } },
        }
        scenario = withProfile(own.scenario, profile, patch.target_id)
        opposite(patch, speed)
      }
    } else if (patch.target_kind === "radio_interface") {
      const [nodeId = "", interfaceId = ""] = patch.target_id.split("/")
      const own = ownProfile(scenario, nodeId)
      const current = own.profile.interfaces?.find((item) => item.interface_id === interfaceId)
      if (current === undefined) {
        continue
      }
      opposite(patch, interfaceField(current, patch.field))
      const profile: NodeProfileDocument = {
        ...own.profile,
        interfaces: own.profile.interfaces.map((item) => (item.interface_id === interfaceId ? interfaceWith(item, patch.field, patch.value) : item)),
      }
      scenario = withProfile(own.scenario, profile, nodeId)
    } else if (patch.target_kind === "traffic_flow") {
      const flow = scenario.traffic_flows[patch.target_id]
      if (flow === undefined) {
        continue
      }
      const before = patch.field === "rate_pps" ? flow.model.params["rate_pps"] : (flow as unknown as Record<string, unknown>)[patch.field]
      const next =
        patch.field === "rate_pps"
          ? { ...flow, model: { ...flow.model, params: { ...flow.model.params, rate_pps: patch.value } } }
          : { ...flow, [patch.field]: patch.value }
      scenario = { ...scenario, traffic_flows: { ...scenario.traffic_flows, [patch.target_id]: next } }
      opposite(patch, before)
    } else if (patch.target_kind === "jammer") {
      const jammer = scenario.jammers[patch.target_id]
      if (jammer === undefined) {
        continue
      }
      const wasOn = jammerIsEmittingAt({ ...draft, scenario, timeline }, patch.target_id, atS)
      timeline = [
        ...timeline,
        { action_id: `edit-${editId}-${patch.target_id}`, kind: "interference", at_s: atS, target_id: jammer.node_id, params: { jammer_id: patch.target_id, on: patch.value === true } },
      ]
      opposite(patch, wasOn)
    } else if (patch.target_kind === "obstacle") {
      const obstacles = venue.obstacles
      const current = obstacles.find((item) => item.obstacle_id === patch.target_id)
      if (patch.op === "add" && isRecord(patch.value)) {
        const added = patch.value as unknown as VenueObstacleJson
        venue = { ...venue, obstacles: [...obstacles, added] }
        inverses.push({ target_kind: "obstacle", target_id: added.obstacle_id, field: "", op: "remove", value: null })
      } else if (current === undefined) {
        continue
      } else if (patch.op === "remove") {
        venue = { ...venue, obstacles: obstacles.filter((item) => item.obstacle_id !== patch.target_id) }
        inverses.push({ target_kind: "obstacle", target_id: patch.target_id, field: "", op: "add", value: current })
      } else if (patch.field === "height_m") {
        venue = replaceObstacle(venue, patch.target_id, { size_m: [current.size_m[0], current.size_m[1], Number(patch.value)] })
        opposite(patch, current.size_m[2])
      } else if (patch.field === "position_m") {
        venue = replaceObstacle(venue, patch.target_id, { position_m: patch.value as Vec3 })
        opposite(patch, current.position_m)
      } else if (patch.field === "size_m") {
        venue = replaceObstacle(venue, patch.target_id, { size_m: patch.value as Vec3 })
        opposite(patch, current.size_m)
      } else {
        venue = replaceObstacle(venue, patch.target_id, { [patch.field]: patch.value })
        opposite(patch, (current as unknown as Record<string, unknown>)[patch.field])
      }
    } else if (patch.target_kind === "route") {
      const routes = venue.routes
      const current = routes.find((item) => item.route_id === patch.target_id)
      if (patch.op === "add" && isRecord(patch.value)) {
        const added = patch.value as unknown as VenueRouteJson
        venue = { ...venue, routes: [...routes, added] }
        inverses.push({ target_kind: "route", target_id: added.route_id, field: "", op: "remove", value: null })
      } else if (current === undefined) {
        continue
      } else if (patch.op === "remove") {
        venue = { ...venue, routes: routes.filter((item) => item.route_id !== patch.target_id) }
        inverses.push({ target_kind: "route", target_id: patch.target_id, field: "", op: "add", value: current })
      } else {
        venue = { ...venue, routes: routes.map((item) => (item.route_id === patch.target_id ? { ...item, [patch.field]: patch.value } : item)) }
        opposite(patch, (current as unknown as Record<string, unknown>)[patch.field])
      }
    }
  }
  return { draft: withParts(draft, { scenario, venue, timeline }), inverses: inverses.reverse() }
}

/** The venue with one body changed. */
function replaceObstacle(venue: TwinVenueJson, obstacleId: string, change: Partial<VenueObstacleJson>): TwinVenueJson {
  return { ...venue, obstacles: venue.obstacles.map((item) => (item.obstacle_id === obstacleId ? { ...item, ...change } : item)) }
}

// -- the edits of a session ----------------------------------------------------------------

/** The schedulers a PRB-scheduled Radio Interface runs, as the engine names them. */
export const PRB_SCHEDULERS = ["rr", "pf", "priority"] as const
export type PrbScheduler = (typeof PRB_SCHEDULERS)[number]

/** A change to the scenario itself, which no live edit can carry: a session is opened on the scene as it then stands. */
export type ScenarioChange =
  /** Schedules the downlink of every station in Physical Resource Blocks, with one scheduler. */
  | { readonly type: "enable_prb"; readonly scheduler: PrbScheduler }
  /** Sets the Event A3 policy's parameters, binding the policy to the scene when it is not. */
  | { readonly type: "a3_params"; readonly params: Readonly<Record<string, number>> }
  /** Makes a node follow a route of the venue, from the route's corners as they are now. */
  | { readonly type: "follow_route"; readonly nodeId: string; readonly routeId: string }

/** One edit of a session, as the workbench keeps it so that it can be undone. */
export type WorkbenchEdit =
  /** Carried to the gateway as live edits: estimated at once, recomputed exactly. */
  | { readonly kind: "live"; readonly id: number; readonly label: string; readonly groups: readonly EditGroup[] }
  /** A timed action added to the scene's script. */
  | { readonly kind: "timeline"; readonly id: number; readonly label: string; readonly action: TimelineActionJson }
  /** A change to the scenario itself. */
  | { readonly kind: "scenario"; readonly id: number; readonly label: string; readonly change: ScenarioChange }

/** The plugin id of the Event A3 handover policy, as the platform registers it. */
export const A3_PLUGIN_ID = "plugins_examples.handover_a3"
const A3_INSTANCE_ID = "handover-a3"

/** What the Event A3 policy takes: a binding of the policy over every node, asked every 200 ms. */
const A3_BINDING: PluginBindingDocument = {
  instance_id: A3_INSTANCE_ID,
  plugin_id: A3_PLUGIN_ID,
  plugin_version: "1.0.0",
  scope: { node_ids: [], interface_refs: [], subnet_ids: [], roles: [], all_nodes: true },
  trigger: { kind: "periodic", interval_ms: 200, event_kind: null, min_cooldown_ms: null },
  params: { hysteresis_db: 3, time_to_trigger_s: 1, min_time_of_stay_s: 1 },
}

/**
 * The scenario with a change written into it that no live edit can carry. A station the venue's
 * Live Site owns is left exactly as it is: giving the others a scheduler gives each of them a
 * profile of its own, so that a profile a locked station shares is not changed under it.
 */
export function applyScenarioChange(
  scenario: ScenarioDocument,
  change: Exclude<ScenarioChange, { readonly type: "follow_route" }>,
  lockedNodeIds: readonly string[] = [],
): ScenarioDocument {
  if (change.type === "enable_prb") {
    let next = scenario
    for (const nodeId of Object.keys(scenario.nodes).sort()) {
      if (lockedNodeIds.includes(nodeId) || !STATION_ROLES.includes(roleOfNode(next, nodeId))) {
        continue
      }
      const own = ownProfile(next, nodeId)
      const profile: NodeProfileDocument = {
        ...own.profile,
        interfaces: own.profile.interfaces.map((item) =>
          item.protocol_stack.type === "mac.tdma.v1"
            ? { ...item, protocol_stack: { type: "mac.prb_ofdma.v1", version: "1.0.0", params: { scheduler: change.scheduler } } }
            : item,
        ),
      }
      next = withProfile(own.scenario, profile, nodeId)
    }
    return next
  }
  if (change.type === "a3_params") {
    const bindings = Object.entries(scenario.plugin_bindings)
    const existing = bindings.find(([, binding]) => binding.plugin_id === A3_PLUGIN_ID)
    const next: Record<string, PluginBindingDocument> = { ...scenario.plugin_bindings }
    if (existing === undefined) {
      next[A3_INSTANCE_ID] = { ...A3_BINDING, params: { ...A3_BINDING.params, ...change.params } }
    } else {
      next[existing[0]] = { ...existing[1], params: { ...existing[1].params, ...change.params } }
    }
    return { ...scenario, plugin_bindings: next }
  }
  // A node made to follow a route is written by `followRoute`, which reads the venue's route.
  return scenario
}

/** The scenario with a node made to follow a route, from the route's corners as they are now. */
export function followRoute(scenario: ScenarioDocument, nodeId: string, route: VenueRouteJson): ScenarioDocument {
  const own = ownProfile(scenario, nodeId)
  const origin = own.scenario.nodes[nodeId]?.position_m ?? [0, 0, 0]
  const profile: NodeProfileDocument = {
    ...own.profile,
    mobility: { type: "mob.waypoints.v1", version: "1.0.0", params: waypointsOf(route, origin) },
  }
  return withProfile(own.scenario, profile, nodeId)
}

/** A route of the venue by its id; one the venue has lost is an empty route, which leaves the node where it is. */
function routeById(routes: readonly VenueRouteJson[], routeId: string): VenueRouteJson {
  return routes.find((route) => route.route_id === routeId) ?? { route_id: routeId, name: "", waypoints_m: [[0, 0, 0], [0, 0, 0]], closed_loop: false, default_speed_mps: 1 }
}

/** What an action of a scene's script carries, when it carries anything: a document that reached the page without its parameters says nothing. */
function paramsOf(action: TimelineActionJson): Readonly<Record<string, unknown>> {
  return action.params ?? {}
}

/** The Event A3 policy's parameters as the scene binds them, or null when the scene binds the policy to nothing. */
export function a3ParamsOf(draft: WorkbenchDraft): Record<string, unknown> | null {
  const binding = Object.values(draft.scenario.plugin_bindings).find((item) => item.plugin_id === A3_PLUGIN_ID)
  return binding === undefined ? null : binding.params
}

/** Every Radio Interface the scene schedules in Physical Resource Blocks, with the scheduler it runs. */
export function prbInterfacesOf(draft: WorkbenchDraft): { readonly nodeId: string; readonly interfaceId: string; readonly scheduler: string }[] {
  return draft.stationIds.flatMap((nodeId) =>
    (profileOf(draft, nodeId)?.interfaces ?? []).flatMap((item) =>
      item.protocol_stack.type === "mac.prb_ofdma.v1"
        ? [{ nodeId, interfaceId: item.interface_id, scheduler: String(item.protocol_stack.params["scheduler"] ?? "pf") }]
        : [],
    ),
  )
}

/** The jammers of the scenario, in id order. */
export function jammerIdsOf(draft: WorkbenchDraft): string[] {
  return Object.keys(draft.scenario.jammers).sort()
}

export interface FoldStep {
  readonly edit: WorkbenchEdit
  readonly before: WorkbenchDraft
  readonly after: WorkbenchDraft
  /** What undoes this edit, at the moments its patches were made. Empty for an edit only a new scene undoes. */
  readonly inverses: readonly EditGroup[]
}

export interface FoldedDraft {
  readonly draft: WorkbenchDraft
  readonly steps: readonly FoldStep[]
}

/** The draft with every edit written into it in order, and what undoes each of them. */
export function foldEdits(initial: WorkbenchDraft, edits: readonly WorkbenchEdit[]): FoldedDraft {
  const steps: FoldStep[] = []
  let draft = initial
  for (const edit of edits) {
    const before = draft
    if (edit.kind === "live") {
      const inverses: EditGroup[] = []
      for (const group of edit.groups) {
        const applied = applyPatches(draft, group.patches, group.atS, edit.id)
        draft = applied.draft
        inverses.unshift({ atS: group.atS, patches: applied.inverses })
      }
      steps.push({ edit, before, after: draft, inverses })
    } else if (edit.kind === "timeline") {
      const kept = draft.timeline.filter((action) => action.action_id !== edit.action.action_id)
      draft = withParts(draft, { timeline: [...kept, edit.action] })
      const params = paramsOf(edit.action)
      if (edit.action.kind === "interference" && params["on"] !== false) {
        draft = withParts(draft, { scenario: jammerEmitsAt(draft.scenario, String(params["jammer_id"] ?? ""), edit.action.at_s) })
      }
      steps.push({ edit, before, after: draft, inverses: [] })
    } else {
      const change = edit.change
      const scenario =
        change.type === "follow_route"
          ? followRoute(draft.scenario, change.nodeId, routeById(draft.venue.routes, change.routeId))
          : applyScenarioChange(draft.scenario, change, draft.lockedNodeIds)
      draft = withParts(draft, { scenario })
      steps.push({ edit, before, after: draft, inverses: [] })
    }
  }
  return { draft, steps }
}

/**
 * The edits that undo `steps`, taken in the order they were made. Each patch is sent back at the
 * moment it was made, and those made at one moment are one edit with the last of them kept — so
 * that a station is switched once in an edit, as the gateway requires.
 */
export function undoGroups(steps: readonly FoldStep[]): EditGroup[] {
  const groups: EditGroup[] = []
  for (const step of [...steps].reverse()) {
    for (const inverse of [...step.inverses].reverse()) {
      const last = groups.at(-1)
      if (last !== undefined && last.atS === inverse.atS) {
        groups[groups.length - 1] = { atS: last.atS, patches: coalescePatches([...last.patches, ...inverse.patches]) }
      } else {
        groups.push({ atS: inverse.atS, patches: coalescePatches(inverse.patches) })
      }
    }
  }
  return groups
}

// -- the scene handed back, and what is asked of one -------------------------------------------

/** The scene of a draft as the gateway takes a scene: what a session is opened on and what the library saves. */
export function draftBundle(
  draft: WorkbenchDraft,
  base: { readonly bundleId: string; readonly name: string; readonly description: string },
  venue: TwinVenueRefJson,
): TwinSceneBundleJson {
  return {
    bundle_id: base.bundleId,
    name: base.name,
    description: base.description,
    venue,
    scenario: draft.scenario as unknown as TwinSceneBundleJson["scenario"],
    timeline_actions: [...draft.timeline],
    binding_map: draft.bindingMap,
  }
}

/** The most points one coverage grid of the workbench holds: each is drawn as one cell of the plan. */
export const MAX_COVERAGE_CELLS = 4096

/** The steps a grid may be laid at, in metres. */
const GRID_STEPS: readonly number[] = [0.25, 0.5, 1, 2, 2.5, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000]

/** How many points a grid of `step` metres holds over a place. */
export function coverageCellCount(bounds: readonly [number, number, number, number], step: number): number {
  const [minX, maxX, minY, maxY] = bounds
  return (Math.floor((maxX - minX) / step) + 1) * (Math.floor((maxY - minY) / step) + 1)
}

/**
 * The grid a coverage field is computed over: the venue's own ground, at the finest step that
 * keeps the grid small. The tracer is named only where a person chose one: a grid that names none
 * is traced by the best one the host has, Sionna RT where it is installed, and the gateway fills
 * the method in.
 */
export function coverageGridFor(
  venue: TwinVenueJson,
  options: { readonly heightM?: number; readonly method?: "builtin_ray_caster" | "sionna_rt" | null; readonly stepM?: number } = {},
): CoverageGridRequestJson {
  const [minX, maxX, minY, maxY] = venue.bounds_m
  const bounds_m: [number, number, number, number] = [minX, maxX, minY, maxY]
  const step_m =
    options.stepM ?? GRID_STEPS.find((step) => coverageCellCount(bounds_m, step) <= MAX_COVERAGE_CELLS) ?? GRID_STEPS[GRID_STEPS.length - 1] ?? 1000
  const method = options.method ?? null
  return method === null ? { bounds_m, step_m, height_m: options.heightM ?? 1.5 } : { bounds_m, step_m, height_m: options.heightM ?? 1.5, method }
}

/**
 * An edit that changes nothing: the first station of the scene, switched to the state it is in.
 * The gateway's estimate of an edit is asked with it when the scene as a whole has changed — the
 * estimate stores nothing, so an edit that changes nothing is a true reading of the scene.
 */
export function estimateProbePatch(draft: WorkbenchDraft, atS: number): LiveEditPatchJson | null {
  // A station the Live Site owns is never named by an edit, not even one that changes nothing.
  const stationId = draft.stationIds.find((nodeId) => !draft.lockedNodeIds.includes(nodeId))
  if (stationId === undefined) {
    return null
  }
  return { target_kind: "node", target_id: stationId, field: "enabled", op: "set", value: stationInService(draft, stationId, atS) }
}
