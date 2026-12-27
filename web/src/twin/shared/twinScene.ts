/**
 * The scene the two viewports draw: one reading of a venue, a run's cast and the window being
 * shown, in the venue's own metres. The 3D viewport and the 2D floorplan are drawn from the same
 * scene, so an object stands at the same place in both, is picked by the same id in both, and is
 * highlighted for the same reason in both.
 *
 * Nothing here knows how to draw. {@link buildTwinScene} says what is where and what is true of
 * it — which station serves a terminal, which buildings block a selected terminal's way, where a
 * handover has just happened — and a viewport says how to show that.
 */

import type {
  LinkDirection,
  PlaybackFrameJson,
  PlaybackMetaJson,
  PlaybackNodeInfoJson,
  TerminalWindowSampleJson,
  TwinVenueJson,
  Vec3,
} from "../api/types"

/**
 * How a node of the scenario is shown. A station is a `Base Station` a terminal is linked to; a
 * `core` is a station no terminal is linked to — the core gateway of the park, to which its five
 * stations hand what they receive over their backhauls — drawn and named apart from them.
 */
export type SceneNodeKind = "station" | "terminal" | "monitor" | "jammer" | "core"

/**
 * The type the park's scenario gives its core gateway, which a run's cast carries for each of its
 * nodes (`terminal_type`): the scenario's own word for the station no terminal is linked to.
 */
const CORE_GATEWAY_TYPE = "core_gateway"

/** One of a scenario's `Logical Link`s, as the scene reads it: its two ends. */
export interface SceneLink {
  readonly from: string
  readonly to: string
}

/**
 * A scenario's table of `Logical Links`, as the scene reads it: the two ends of each. A link
 * that does not name both its ends is passed over, as a page shows nothing of it.
 */
export function linksOf(table: unknown): readonly SceneLink[] {
  const entries: readonly unknown[] = Array.isArray(table) ? table : table !== null && typeof table === "object" ? Object.values(table as Record<string, unknown>) : []
  const links: SceneLink[] = []
  for (const entry of entries) {
    if (entry === null || typeof entry !== "object") {
      continue
    }
    const link = entry as Record<string, unknown>
    if (typeof link["src_node_id"] === "string" && typeof link["dst_node_id"] === "string") {
      links.push({ from: link["src_node_id"], to: link["dst_node_id"] })
    }
  }
  return links
}

/** A node of the scenario as the viewports show it. */
export interface SceneNode {
  readonly id: string
  readonly kind: SceneNodeKind
  /** A terminal's type in its own words, as `pedestrian` or `agv`; empty for anything else. */
  readonly terminalType: string
  readonly position: Vec3
  /** The station serving this node, for a terminal; null while it is served by none. */
  readonly servingId: string | null
  /** Whether the node is on in the window being shown. */
  readonly online: boolean
  /** The node belongs to a Live Site: it is looked at and never changed. */
  readonly siteLocked: boolean
  /** A building stands between the node and the station serving it. */
  readonly occluded: boolean
  readonly occludingObstacleIds: readonly string[]
  readonly rsrpDbm: number | null
  readonly sinrDb: number | null
  /** A terminal's Effective Throughput over the window, in Mbit/s. */
  readonly throughputMbps: number
  /** A station's share of its Physical Resource Blocks in use over the window; null for a terminal. */
  readonly prbUtilization: number | null
  /** How many terminals a station serves over the window; null for a terminal. */
  readonly attachedTerminals: number | null
}

/** A body a radio wave may have to pass through. */
export interface SceneObstacle {
  readonly id: string
  readonly name: string
  readonly shape: "box" | "polygon" | "cylinder"
  readonly position: Vec3
  readonly size: Vec3
  /** The body's turn about the vertical axis, in degrees. */
  readonly yawDeg: number
  readonly footprint: ReadonlyArray<readonly [number, number]> | null
  readonly siteLocked: boolean
  /** What the body is made of, as the venue names it: `concrete`, `metal`, `wood`, `glass`. */
  readonly material: string
}

/** Something drawn in a venue that a radio wave ignores. */
export interface SceneScenery {
  readonly id: string
  readonly kind: "road" | "river" | "green" | "tree" | "label"
  readonly name: string
  readonly position: Vec3
  readonly size: Vec3
  /** The item's turn, in degrees about the venue's x, y and z axes. */
  readonly rotationDeg: Vec3
  readonly points: ReadonlyArray<readonly [number, number]>
  /** What the venue says of the item in its own words, such as a road's `lanes`. */
  readonly attributes: Readonly<Record<string, string>>
}

/** A named path in the place that a node can be told to follow. */
export interface SceneRoute {
  readonly id: string
  readonly name: string
  readonly points: ReadonlyArray<Vec3>
  readonly closedLoop: boolean
}

/** How much traffic a terminal carried in the window being shown, each way. */
export interface LinkTraffic {
  readonly uplinkMbps: number
  readonly downlinkMbps: number
}

/** One of a scenario's Traffic Flows as the scene reads it: from which node to which, and how fast. */
export interface SceneTrafficFlow {
  readonly from: string
  readonly to: string
  /** The rate the flow offers, in Mbit/s: its packets a second by their size. */
  readonly mbps: number
}

/** The size of a packet a Traffic Flow does not name, in bytes, as the contract's own default holds. */
const DEFAULT_PACKET_BYTES = 512

/**
 * A scenario's table of Traffic Flows, as the console reads them for the scene: which way each
 * runs and how fast it offers its traffic. A flow that says neither where it runs nor how fast —
 * no endpoints, or a rate that is not a number — is passed over, as a page shows no number for it.
 */
export function trafficFlowsOf(table: unknown): readonly SceneTrafficFlow[] {
  const flows: SceneTrafficFlow[] = []
  const entries: readonly unknown[] = Array.isArray(table) ? table : table !== null && typeof table === "object" ? Object.values(table as Record<string, unknown>) : []
  for (const entry of entries) {
    if (entry === null || typeof entry !== "object") {
      continue
    }
    const flow = entry as Record<string, unknown>
    const model = flow["model"]
    const params = model !== null && typeof model === "object" ? (model as Record<string, unknown>)["params"] : null
    const pps = params !== null && typeof params === "object" ? (params as Record<string, unknown>)["rate_pps"] : undefined
    const size = flow["packet_size_bytes"]
    const packetBytes = typeof size === "number" && size > 0 ? size : DEFAULT_PACKET_BYTES
    if (typeof flow["src_node_id"] !== "string" || typeof flow["dst_node_id"] !== "string" || typeof pps !== "number" || !Number.isFinite(pps) || pps < 0) {
      continue
    }
    flows.push({ from: flow["src_node_id"], to: flow["dst_node_id"], mbps: (pps * packetBytes * 8) / 1e6 })
  }
  return flows
}

/**
 * How much each terminal's traffic ran each way, for {@link buildTwinScene}'s `linkTraffic`.
 *
 * Which way a terminal's traffic runs is the scenario's to say: a flow a terminal sends runs
 * uplink, one it is sent runs downlink. How much ran is the window's to say: where the window
 * being shown gives a terminal a rate, that rate is shared between the two ways as the scenario's
 * flows share it, and a terminal the window says carried nothing carries nothing. Before any
 * window is read, each way carries what the scenario's flows offer. A terminal the scenario gives
 * no readable flow is left out, for the scene to read the window its own way.
 */
export function linkTrafficOf(flows: readonly SceneTrafficFlow[], terminalIds: Iterable<string>, frame: PlaybackFrameJson | null): Record<string, LinkTraffic> {
  const offered = new Map<string, { uplink: number; downlink: number }>()
  const terminals = new Set(terminalIds)
  for (const flow of flows) {
    for (const [id, way] of [
      [flow.from, "uplink"],
      [flow.to, "downlink"],
    ] as const) {
      if (terminals.has(id)) {
        const entry = offered.get(id) ?? { uplink: 0, downlink: 0 }
        entry[way] += flow.mbps
        offered.set(id, entry)
      }
    }
  }
  const carried = new Map<string, number>((frame?.terminals ?? []).map((sample) => [sample.node_id, sample.effective_throughput_mbps]))
  const traffic: Record<string, LinkTraffic> = {}
  for (const [id, rates] of offered) {
    const rate = carried.get(id)
    if (rate === undefined) {
      traffic[id] = { uplinkMbps: rates.uplink, downlinkMbps: rates.downlink }
      continue
    }
    const whole = rates.uplink + rates.downlink
    const uplink = rate <= 0 ? 0 : whole > 0 ? (rate * rates.uplink) / whole : rate
    traffic[id] = { uplinkMbps: uplink, downlinkMbps: rate <= 0 ? 0 : rate - uplink }
  }
  return traffic
}

/** The line from a terminal to the station serving it. */
export interface AccessLine {
  readonly terminalId: string
  readonly stationId: string
  /** Data arrived intact over the line in the window being shown. */
  readonly active: boolean
  /** The way most of the line's traffic ran, which the traffic on the line is drawn running. */
  readonly direction: LinkDirection
  readonly uplinkMbps: number
  readonly downlinkMbps: number
}

/** The way a radio wave takes from one node to another, and what stands on it. */
export interface PropagationRay {
  readonly fromId: string
  readonly toId: string
  readonly throughObstacleIds: readonly string[]
}

/** A Cell Handover in the window being shown, at the terminal that handed over. */
export interface HandoverPulse {
  readonly nodeId: string
  readonly fromId: string | null
  readonly toId: string
  readonly simTimeS: number
}

// -- the words a readout uses ----------------------------------------------------------

/** A terminal's type in a word, in Chinese; a type the console has no word for is named as it was given. */
export function terminalTypeWord(terminalType: string): string {
  const words: Readonly<Record<string, string>> = {
    base_station: "基站",
    pedestrian: "行人终端",
    vehicle: "车载终端",
    uav: "无人机",
    fixed_camera: "固定摄像头",
    camera: "摄像头",
    robot_dog: "机器狗",
    agv: "AGV",
    forklift: "叉车",
    fixed: "固定终端",
    relay: "中继",
    passive_monitor: "监测节点",
    jammer: "干扰机",
  }
  if (terminalType === "") {
    return "终端"
  }
  return words[terminalType] ?? terminalType
}

/** A node's kind in a word, when its type does not say more. */
export function nodeKindWord(kind: SceneNodeKind): string {
  const words: Readonly<Record<SceneNodeKind, string>> = {
    station: "基站",
    terminal: "终端",
    monitor: "监测节点",
    jammer: "干扰机",
    core: "核心网关",
  }
  return words[kind]
}

/** What a number of decibels, or of decibel-milliwatts, reads as; nothing measured reads as a dash. */
function readDb(value: number | null): string {
  return value === null ? "—" : value.toFixed(1)
}

/** One line on a node: what it is, who serves it, and what it measured in the window being shown. */
export function describeSceneNode(node: SceneNode): string {
  const parts: string[] = []
  if (node.kind === "core") {
    // A core gateway is named as what it is: no terminal is linked to it, and it serves none.
    parts.push(`核心网关 ${node.id}`)
    parts.push(node.online ? "在线" : "离线")
  } else if (node.kind === "station") {
    parts.push(`基站 ${node.id}`)
    parts.push(node.online ? "在线" : "离线")
    if (node.attachedTerminals !== null) {
      parts.push(`接入 ${node.attachedTerminals} 个终端`)
    }
    if (node.prbUtilization !== null) {
      parts.push(`PRB 负载 ${(node.prbUtilization * 100).toFixed(0)}%`)
    }
  } else {
    const what = node.kind === "terminal" ? terminalTypeWord(node.terminalType) : nodeKindWord(node.kind)
    parts.push(`${what} ${node.id}`)
    if (node.servingId !== null) {
      parts.push(`服务基站 ${node.servingId}`)
    }
    parts.push(`RSRP ${readDb(node.rsrpDbm)} dBm`)
    parts.push(`SINR ${readDb(node.sinrDb)} dB`)
    parts.push(`吞吐 ${node.throughputMbps.toFixed(2)} Mbit/s`)
    if (node.occluded) {
      parts.push("被遮挡")
    }
  }
  if (node.siteLocked) {
    parts.push("现场设备")
  }
  return parts.join(" · ")
}

/** The extent of a place in metres. */
export interface SceneBounds {
  readonly minX: number
  readonly maxX: number
  readonly minY: number
  readonly maxY: number
  readonly minZ: number
  readonly maxZ: number
}

export interface TwinScene {
  readonly bounds: SceneBounds
  readonly obstacles: readonly SceneObstacle[]
  readonly scenery: readonly SceneScenery[]
  readonly nodes: readonly SceneNode[]
  readonly accessLines: readonly AccessLine[]
  /** The rays drawn for the selected node, when buildings stand on its way. */
  readonly propagationRays: readonly PropagationRay[]
  /** The obstacles a drawn ray passes through, which the viewports highlight. */
  readonly highlightedObstacleIds: readonly string[]
  readonly handoverPulses: readonly HandoverPulse[]
  /** The named paths of the venue, for the eye alone; none where a page made a scene of its own without them. */
  readonly routes?: readonly SceneRoute[]
  /** The simulation time the window being shown ends at; null before the first window, and where it is not known. */
  readonly simTimeS?: number | null
}

export interface TwinSceneInput {
  readonly venue: TwinVenueJson | null
  readonly meta: PlaybackMetaJson | null
  readonly frame: PlaybackFrameJson | null
  readonly selectedNodeId: string | null
  /**
   * How much each terminal's traffic ran each way over the window, by the terminal's id, as a
   * page that knows the scenario's Traffic Flows can say. A terminal not named here is taken to
   * have sent what the window says it carried, towards its station.
   */
  readonly linkTraffic?: Readonly<Record<string, LinkTraffic>>
  /**
   * The scenario's `Logical Links` (`linksOf` of its table), for a page that knows the scenario.
   * They tell a station no terminal is linked to — a core gateway — from the stations, as the
   * type the cast gives a node does; where neither is given, every station is drawn as a station.
   */
  readonly links?: readonly SceneLink[]
}

/** How a node of the scenario is shown: a Base Station carries a cell; the rest are told apart by their role. */
function kindOf(role: PlaybackNodeInfoJson["role"], isCore: boolean): SceneNodeKind {
  if (role === "gateway" || role === "relay") {
    return isCore ? "core" : "station"
  }
  return role === "jammer" ? "jammer" : role === "passive_monitor" ? "monitor" : "terminal"
}

/**
 * The stations of a cast that are core gateways, by id, read off the cast and off the scenario's
 * links.
 *
 * A node of a station's role — gateway or relay — that the cast types as a core gateway is one
 * whatever the links say: a run's cast carries each node's type, so the playback of a run, which
 * knows no links, tells the park's core by it. Where links are given they are read as well: a link
 * with one terminal end names the station at its other end as one a terminal may reach, and a link
 * between two stations, a backhaul, says nothing of access. Where no link joins a terminal to any
 * station — the links were not given, or the scenario has no access — nothing can be told from
 * them, and a core is told by its type alone or not at all.
 */
function coresOf(cast: readonly PlaybackNodeInfoJson[], links: readonly SceneLink[] | undefined): ReadonlySet<string> {
  const cores = new Set(
    cast
      .filter((node) => (node.role === "gateway" || node.role === "relay") && node.terminal_type === CORE_GATEWAY_TYPE)
      .map((node) => node.node_id),
  )
  if (links === undefined) {
    return cores
  }
  const terminals = new Set(cast.filter((node) => node.role === "terminal").map((node) => node.node_id))
  const linked = new Set<string>()
  for (const link of links) {
    if (terminals.has(link.from) !== terminals.has(link.to)) {
      linked.add(terminals.has(link.from) ? link.to : link.from)
    }
  }
  if (linked.size === 0) {
    return cores
  }
  for (const node of cast) {
    if ((node.role === "gateway" || node.role === "relay") && !linked.has(node.node_id)) {
      cores.add(node.node_id)
    }
  }
  return cores
}

/** The cast of the run as it is listed before the first frame, or as the first frame names it. */
function castOf(meta: PlaybackMetaJson | null, frame: PlaybackFrameJson | null): readonly PlaybackNodeInfoJson[] {
  if (meta !== null && meta.nodes.length > 0) {
    return meta.nodes
  }
  const fromSamples = (sample: { readonly node_id: string }, role: PlaybackNodeInfoJson["role"]): PlaybackNodeInfoJson => ({
    node_id: sample.node_id,
    role,
    terminal_type: "",
    position_m: [0, 0, 0],
    serving_node_id: null,
  })
  return [
    ...(frame?.stations ?? []).map((station) => fromSamples(station, "gateway")),
    ...(frame?.terminals ?? []).map((terminal) => fromSamples(terminal, "terminal")),
  ]
}

/**
 * The scene of one window of a run in a venue. Before the first frame the nodes stand where
 * the run's cast lists them; in a window they stand where that window shows them.
 */
export function buildTwinScene({ venue, meta, frame, selectedNodeId, linkTraffic, links }: TwinSceneInput): TwinScene {
  const terminalSamples = new Map<string, TerminalWindowSampleJson>(
    (frame?.terminals ?? []).map((sample) => [sample.node_id, sample]),
  )
  const stationSamples = new Map((frame?.stations ?? []).map((sample) => [sample.node_id, sample]))
  const trafficOf = linkTraffic ?? {}
  const lockedNodes = new Set(venue?.site_boundary.locked_node_ids ?? [])
  const lockedObstacles = new Set(venue?.site_boundary.locked_obstacle_ids ?? [])

  const cast = castOf(meta, frame)
  const cores = coresOf(cast, links)
  const nodes: SceneNode[] = cast.map((info) => {
    const kind = kindOf(info.role, cores.has(info.node_id))
    const terminal = terminalSamples.get(info.node_id)
    const station = stationSamples.get(info.node_id)
    const shown = terminal?.position_m ?? info.position_m
    return {
      id: info.node_id,
      kind,
      terminalType: kind === "terminal" ? info.terminal_type : "",
      position: shown,
      servingId: terminal?.serving_node_id ?? info.serving_node_id,
      online: station?.online ?? true,
      siteLocked: lockedNodes.has(info.node_id),
      occluded: terminal?.occluded ?? false,
      occludingObstacleIds: terminal?.occluding_obstacle_ids ?? [],
      rsrpDbm: terminal?.rsrp_dbm ?? null,
      sinrDb: terminal?.sinr_db ?? null,
      throughputMbps: terminal?.effective_throughput_mbps ?? 0,
      prbUtilization: station?.prb_utilization ?? null,
      attachedTerminals: station?.attached_terminals ?? null,
    }
  })

  const selected = nodes.find((node) => node.id === selectedNodeId) ?? null
  const propagationRays: PropagationRay[] =
    selected !== null && selected.occluded && selected.servingId !== null
      ? [{ fromId: selected.id, toId: selected.servingId, throughObstacleIds: selected.occludingObstacleIds }]
      : []

  return {
    bounds: boundsOf(venue, nodes),
    obstacles: (venue?.obstacles ?? []).map((obstacle) => ({
      id: obstacle.obstacle_id,
      name: obstacle.name,
      shape: obstacle.shape,
      position: obstacle.position_m,
      size: obstacle.size_m,
      yawDeg: obstacle.rotation_deg[2],
      footprint: obstacle.footprint_m,
      siteLocked: lockedObstacles.has(obstacle.obstacle_id),
      material: obstacle.material,
    })),
    scenery: (venue?.scenery ?? []).map((item) => ({
      id: item.scenery_id,
      kind: item.kind,
      name: item.name,
      position: item.position_m,
      size: item.size_m,
      rotationDeg: item.rotation_deg,
      points: item.points_m,
      attributes: item.attributes,
    })),
    nodes,
    accessLines: nodes.flatMap((node) => {
      if (node.kind !== "terminal" || node.servingId === null) {
        return []
      }
      const carried = trafficOf[node.id]
      const uplinkMbps = carried?.uplinkMbps ?? (node.throughputMbps > 0 ? node.throughputMbps : 0)
      const downlinkMbps = carried?.downlinkMbps ?? 0
      return [
        {
          terminalId: node.id,
          stationId: node.servingId,
          active: uplinkMbps + downlinkMbps > 0,
          direction: downlinkMbps > uplinkMbps ? "downlink" : "uplink",
          uplinkMbps,
          downlinkMbps,
        },
      ]
    }),
    propagationRays,
    highlightedObstacleIds: propagationRays.flatMap((ray) => ray.throughObstacleIds),
    handoverPulses: (frame?.handovers ?? []).map((handover) => ({
      nodeId: handover.node_id,
      fromId: handover.previous_station_id,
      toId: handover.target_station_id,
      simTimeS: handover.sim_time_s,
    })),
    routes: (venue?.routes ?? []).map((route) => ({
      id: route.route_id,
      name: route.name,
      points: route.waypoints_m,
      closedLoop: route.closed_loop,
    })),
    simTimeS: frame?.stop_s ?? null,
  }
}

/** Where the place is: the venue's own bounds, or as much of the plane as the nodes occupy when the run had no venue. */
function boundsOf(venue: TwinVenueJson | null, nodes: readonly SceneNode[]): SceneBounds {
  if (venue !== null) {
    const [minX, maxX, minY, maxY, minZ, maxZ] = venue.bounds_m
    return { minX, maxX, minY, maxY, minZ, maxZ }
  }
  const xs = nodes.map((node) => node.position[0])
  const ys = nodes.map((node) => node.position[1])
  const zs = nodes.map((node) => node.position[2])
  const room = (values: readonly number[], fallback: number): readonly [number, number] =>
    values.length === 0 ? [-fallback, fallback] : [Math.min(...values) - fallback, Math.max(...values) + fallback]
  const [minX, maxX] = room(xs, 5)
  const [minY, maxY] = room(ys, 5)
  const [minZ, maxZ] = room(zs, 1)
  return { minX, maxX, minY, maxY, minZ, maxZ }
}
