/**
 * What the High-Speed Heterogeneous Network preset holds, read from the preset itself (feature
 * 71's peer, the workbench of the corridor): how many nodes of each kind stand in it, what each is,
 * and where — the breakdown a person reads first, and the cast the viewports draw.
 *
 * The preset is a scene like any other: its nodes say which Node Profile they take after, and the
 * profile says what role a node has. A terminal's own kind — pedestrian, vehicle, UAV or camera —
 * is in the node's metadata, as the preset writes it. Nothing is counted here that the preset does
 * not hold; a preset of another shape gives another breakdown.
 */

import type { PlaybackMetaJson, PlaybackNodeInfoJson, TwinSceneBundleJson } from "../api/types"
import type { TwinScene } from "../shared/twinScene"
import type { Vec3 } from "../api/types"
import { terminalTypeWord } from "../shared/twinScene"
import type { LiveEntity } from "../realtime/liveBinding"

/** One kind of node in the preset, and how many of it there are. */
export interface MixRow {
  /** What the kind is called on the page. */
  readonly label: string
  readonly count: number
  /** What the kind does in the corridor. */
  readonly note: string
  /** Whether the kind is one of the preset's terminals. */
  readonly terminal: boolean
}

/** The count of each kind of node, in the order the breakdown lists them. */
export interface NodeMix {
  readonly rows: readonly MixRow[]
  readonly stations: number
  readonly terminals: number
  /** Relays, monitors and jammers: the nodes in support of the terminals. */
  readonly support: number
  readonly total: number
  readonly durationS: number
}

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value)

/** The role a node has, read from the Node Profile it takes after. */
export function roleOf(bundle: TwinSceneBundleJson, node: Record<string, unknown>): string {
  const profileId = typeof node["profile_id"] === "string" ? node["profile_id"] : ""
  const profiles = isRecord(bundle.scenario["node_profiles"]) ? bundle.scenario["node_profiles"] : {}
  const profile = isRecord(profiles[profileId]) ? profiles[profileId] : {}
  return typeof profile["role"] === "string" ? profile["role"] : "terminal"
}

/** The kind of terminal a node is, as its metadata names it; empty for a node that is not a terminal kind. */
export function terminalTypeOf(node: Record<string, unknown>): string {
  const metadata = isRecord(node["metadata"]) ? node["metadata"] : {}
  return typeof metadata["terminal_type"] === "string" ? metadata["terminal_type"] : ""
}

/** What a vehicle's metadata says it is aboard: a train or a car. */
function onBoardOf(node: Record<string, unknown>): string {
  const metadata = isRecord(node["metadata"]) ? node["metadata"] : {}
  return typeof metadata["on_board"] === "string" ? metadata["on_board"] : ""
}

/** Every node of the preset, in the order its scenario lists them. */
export function nodesOfBundle(bundle: TwinSceneBundleJson): readonly Record<string, unknown>[] {
  const nodes = bundle.scenario["nodes"]
  if (!isRecord(nodes)) {
    return []
  }
  return Object.values(nodes).filter(isRecord)
}

/** Where a node stands in the preset. */
export function positionOf(node: Record<string, unknown>): Vec3 {
  const position = node["position_m"]
  return Array.isArray(position) && position.length === 3 ? ([position[0], position[1], position[2]] as Vec3) : [0, 0, 0]
}

/** How many nodes of each kind the preset holds. */
export function nodeMixOf(bundle: TwinSceneBundleJson): NodeMix {
  const counts = new Map<string, number>()
  let stations = 0
  let terminals = 0
  let relays = 0
  let monitors = 0
  let jammers = 0
  let trains = 0
  let cars = 0
  for (const node of nodesOfBundle(bundle)) {
    const role = roleOf(bundle, node)
    const type = terminalTypeOf(node)
    if (role === "gateway") {
      stations += 1
      counts.set("base_station", (counts.get("base_station") ?? 0) + 1)
    } else if (role === "relay") {
      relays += 1
      counts.set("relay", (counts.get("relay") ?? 0) + 1)
    } else if (role === "passive_monitor") {
      monitors += 1
      counts.set("passive_monitor", (counts.get("passive_monitor") ?? 0) + 1)
    } else if (role === "jammer") {
      jammers += 1
      counts.set("jammer", (counts.get("jammer") ?? 0) + 1)
    } else {
      terminals += 1
      const kind = type === "" ? "terminal" : type
      counts.set(kind, (counts.get(kind) ?? 0) + 1)
      if (kind === "vehicle") {
        if (onBoardOf(node) === "train") {
          trains += 1
        } else {
          cars += 1
        }
      }
    }
  }
  const words: Readonly<Record<string, string>> = {
    base_station: "基站",
    pedestrian: "步行终端",
    vehicle: "车载终端",
    uav: "无人机",
    fixed_camera: "固定摄像头",
    terminal: "终端",
    relay: "双接口中继",
    passive_monitor: "被动监测节点",
    jammer: "干扰机",
  }
  const notes: Readonly<Record<string, string>> = {
    base_station: "沿走廊每 600 m 一座，为终端承载小区。",
    pedestrian: "在基站前广场绕行，速度约 1.2 m/s。",
    vehicle: "列车与汽车沿走廊高速行驶。",
    uav: "沿走廊或横穿走廊巡航，高度 100 m。",
    fixed_camera: "每座基站周围五台，固定不动。",
    terminal: "",
    relay: "在基站覆盖不到的地方转发，各装两个射频接口。",
    passive_monitor: "只听不发，测量现场的无线环境。",
    jammer: "在小区边缘发射，干扰相邻小区的终端。",
  }
  const order = ["base_station", "pedestrian", "vehicle", "uav", "fixed_camera", "terminal", "relay", "passive_monitor", "jammer"]
  const rows = order.flatMap((kind) => {
    const count = counts.get(kind)
    if (count === undefined) {
      return []
    }
    let note = notes[kind] ?? ""
    if (kind === "vehicle" && trains + cars > 0) {
      note = `${note}（列车 ${trains.toLocaleString("en-US")}、汽车 ${cars.toLocaleString("en-US")}）`
    }
    return [{ label: words[kind] ?? terminalTypeWord(kind), count, note, terminal: !["base_station", "relay", "passive_monitor", "jammer"].includes(kind) }]
  })
  return {
    rows,
    stations,
    terminals,
    support: relays + monitors + jammers,
    total: stations + terminals + relays + monitors + jammers,
    durationS: bundle.scenario.duration_s,
  }
}

/** Whether a role is one a station has: a Base Station carries a cell. */
const isStationRole = (role: string): boolean => role === "gateway" || role === "relay"

/** The preset's nodes as the playback lists a run's cast before its first frame: what each is and where it starts. */
export function castOfBundle(bundle: TwinSceneBundleJson): readonly PlaybackNodeInfoJson[] {
  const nodes = nodesOfBundle(bundle)
  const roleById = new Map(nodes.map((node) => [node["node_id"], roleOf(bundle, node)]))
  // An access link joins a terminal to the station that serves it; the two ends' roles say which is which.
  const serving = new Map<unknown, string>()
  const links = bundle.scenario["logical_links"]
  if (isRecord(links)) {
    for (const link of Object.values(links)) {
      if (!isRecord(link)) {
        continue
      }
      const source = link["src_node_id"]
      const target = link["dst_node_id"]
      const station = isStationRole(roleById.get(source) ?? "") ? source : isStationRole(roleById.get(target) ?? "") ? target : undefined
      const terminal = station === source ? target : source
      if (typeof station === "string" && typeof terminal === "string") {
        serving.set(terminal, station)
      }
    }
  }
  return nodes.flatMap((node) => {
    const id = node["node_id"]
    if (typeof id !== "string") {
      return []
    }
    const declared = roleById.get(id) ?? "terminal"
    const role: PlaybackNodeInfoJson["role"] =
      declared === "gateway" || declared === "relay" || declared === "jammer" || declared === "passive_monitor" ? declared : "terminal"
    return [
      {
        node_id: id,
        role,
        terminal_type: terminalTypeOf(node),
        position_m: positionOf(node),
        serving_node_id: serving.get(id) ?? null,
      } satisfies PlaybackNodeInfoJson,
    ]
  })
}

/** The cast of the preset in the shape of the playback's first tier, so that the viewports draw it before any run. */
export function castMetaOf(bundle: TwinSceneBundleJson): PlaybackMetaJson {
  return {
    run_id: "",
    scenario_id: bundle.scenario.scenario_id,
    duration_s: bundle.scenario.duration_s,
    window_ms: 100,
    frame_count: 0,
    engine_backend: "python_ref",
    confidence_level: "model_assumption",
    nodes: castOfBundle(bundle),
    events: [],
  }
}

/** A scene with each node that a stream reported on standing where its newest report put it; every other node where it was. */
export function withLivePositions(scene: TwinScene, entities: readonly LiveEntity[]): TwinScene {
  const reported = new Map(entities.flatMap((entity) => (entity.positionM === null ? [] : [[entity.nodeId, entity.positionM] as const])))
  if (reported.size === 0) {
    return scene
  }
  return { ...scene, nodes: scene.nodes.map((node) => (reported.has(node.id) ? { ...node, position: reported.get(node.id) ?? node.position } : node)) }
}
