/**
 * The 场景 page's editor model: a ScenarioSpec document held as data, the pure
 * operations the editor performs on it, and the mappings between the document
 * and the topology canvas.
 *
 * The frozen contract is `wsim/contracts/models.py`'s `ScenarioSpec` and
 * `schemas/scenario_spec.schema.json`; no field is invented here. The editor
 * edits the common part of the specification — the environment, nodes, links,
 * traffic flows, jammers and the preset references — and carries every other
 * field (faults, the interference pruning policy, data and plugin bindings,
 * `remove_ids`, the output level, and anything else) untouched in `rest`, so
 * what the user writes in the text view survives every canvas edit.
 *
 * Every operation is a pure function returning a new document, and nothing in
 * this module imports the canvas library: the topology canvas is a thin layer
 * that maps `documentToCanvas`'s output onto React Flow and calls the
 * operations back. That is what the tests drive.
 */

import { dump, load } from "js-yaml"

// ---------------------------------------------------------------------------
// The document: the edited fields plus everything the editor passes through
// ---------------------------------------------------------------------------

/** An Engine Primitive or Materialized Plugin reference, as the contract defines it. */
export interface ModelSpecRef {
  readonly type: string
  readonly version: string
  readonly params?: Record<string, unknown>
}

/** One Radio Interface of a node profile. */
export interface RadioInterfaceSpec {
  readonly interface_id: string
  readonly band_center_hz: number
  readonly bandwidth_hz: number
  readonly tx_power_dbm: number
  readonly antenna: ModelSpecRef
  readonly protocol_stack: ModelSpecRef
  readonly channel_mode?: string
}

/** One node profile: the role, the mobility model and the radio interfaces. */
export interface NodeProfileSpec {
  readonly profile_id: string
  readonly role: string
  readonly mobility: ModelSpecRef
  readonly interfaces: readonly RadioInterfaceSpec[]
}

/** One node of the topology: which profile it uses and where it sits. */
export interface NodeSpec {
  readonly node_id: string
  readonly profile_id: string
  readonly subnet_ids?: readonly string[]
  readonly position_m?: readonly number[]
  readonly metadata?: Readonly<Record<string, string>>
}

/** One logical link between two interfaces of two nodes. */
export interface LinkSpec {
  readonly link_id: string
  readonly src_node_id: string
  readonly src_interface_id: string
  readonly dst_node_id: string
  readonly dst_interface_id: string
  readonly link_role?: string
}

/** One traffic flow from one node to another. */
export interface FlowSpec {
  readonly flow_id: string
  readonly src_node_id: string
  readonly dst_node_id: string
  readonly model: ModelSpecRef
  readonly start_s: number
  readonly stop_s: number
  readonly packet_size_bytes?: number
  readonly mcs?: number
}

/** One jammer attached to a node's interface. */
export interface JammerSpec {
  readonly jammer_id: string
  readonly node_id: string
  readonly interface_id: string
  readonly waveform: ModelSpecRef
  readonly start_s?: number
  readonly stop_s?: number | null
}

/** One reference to a registered Scenario Preset version. */
export interface PresetRefSpec {
  readonly preset_id: string
  readonly version: string
}

/** The scenario's environment: the propagation model, noise and ambient PSD. */
export interface EnvironmentSpec {
  readonly propagation: ModelSpecRef
  readonly noise_figure_db?: number
  readonly ambient_psd_dbm_hz?: number
}

/**
 * The part of the ScenarioSpec the editor edits. Optional maps start empty;
 * the compiler decides what the document requires beyond this module's checks.
 */
export interface ScenarioCommon {
  scenario_id: string
  version?: string
  duration_s: number
  preset_refs?: PresetRefSpec[]
  environment: EnvironmentSpec
  node_profiles?: Record<string, NodeProfileSpec>
  nodes?: Record<string, NodeSpec>
  logical_links?: Record<string, LinkSpec>
  traffic_flows?: Record<string, FlowSpec>
  jammers?: Record<string, JammerSpec>
}

/**
 * A whole scenario document: the fields the editor edits, and the rest —
 * faults, interference pruning, data and plugin bindings, `remove_ids`, the
 * output level, the seed, and any field this editor does not know — passed
 * through untouched.
 */
export interface ScenarioDocument {
  readonly common: ScenarioCommon
  readonly rest: Readonly<Record<string, unknown>>
}

const EDITED_FIELDS: readonly string[] = [
  "scenario_id",
  "version",
  "duration_s",
  "preset_refs",
  "environment",
  "node_profiles",
  "nodes",
  "logical_links",
  "traffic_flows",
  "jammers",
]

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
}

/** Splits a plain specification object into the edited fields and the rest. */
export function fromPlainObject(obj: Record<string, unknown>): ScenarioDocument {
  const common: Record<string, unknown> = {}
  const rest: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(obj)) {
    if (EDITED_FIELDS.includes(key)) {
      common[key] = value
    } else {
      rest[key] = value
    }
  }
  return { common: common as unknown as ScenarioCommon, rest }
}

/** Puts the document back together as one plain specification object. */
export function toPlainObject(doc: ScenarioDocument): Record<string, unknown> {
  const plain: Record<string, unknown> = {}
  for (const key of EDITED_FIELDS) {
    const value = (doc.common as unknown as Record<string, unknown>)[key]
    if (value !== undefined) {
      plain[key] = value
    }
  }
  return { ...plain, ...doc.rest }
}

// ---------------------------------------------------------------------------
// Parsing and serializing: the text view and the upload
// ---------------------------------------------------------------------------

export type ParseResult = { ok: true; document: ScenarioDocument } | { ok: false; error: string }

/**
 * Reads a scenario document written as YAML or JSON (YAML covers JSON). Only a
 * document the editor can hold — one with a `scenario_id`, a positive
 * `duration_s` and an `environment.propagation` — is accepted; anything else is
 * refused with a sentence that names what is missing, so the editor never shows
 * a document its forms cannot edit.
 */
export function parseScenarioDocument(text: string): ParseResult {
  let obj: unknown
  try {
    obj = load(text)
  } catch (error) {
    return { ok: false, error: `无法解析文档：${error instanceof Error ? error.message : String(error)}` }
  }
  if (!isPlainObject(obj)) {
    return { ok: false, error: "文档的顶层必须是一个键值映射（mapping），而不是列表或标量。" }
  }
  const missing: string[] = []
  if (typeof obj.scenario_id !== "string" || obj.scenario_id.trim() === "") {
    missing.push("scenario_id（场景编号）")
  }
  if (typeof obj.duration_s !== "number" || !Number.isFinite(obj.duration_s) || obj.duration_s <= 0) {
    missing.push("duration_s（仿真时长，秒）")
  }
  const propagation = isPlainObject(obj.environment) ? obj.environment.propagation : undefined
  if (!isPlainObject(propagation) || typeof propagation.type !== "string" || typeof propagation.version !== "string") {
    missing.push("environment.propagation（传播模型及其版本）")
  }
  if (missing.length > 0) {
    return { ok: false, error: `文档缺少场景规格必需的字段：${missing.join("、")}。` }
  }
  return { ok: true, document: fromPlainObject(obj) }
}

/** Writes the document out as YAML — the text view's content. */
export function serializeScenarioDocument(doc: ScenarioDocument): string {
  return dump(toPlainObject(doc), { lineWidth: 200, noRefs: true })
}

// ---------------------------------------------------------------------------
// The enumeration vocabularies the forms offer
// ---------------------------------------------------------------------------

export const NODE_ROLES = ["terminal", "relay", "gateway", "passive_monitor", "jammer"] as const
export const LINK_ROLES = ["access", "relay", "backup", "backbone"] as const
export const CHANNEL_MODES = ["physical_model", "measured_loss_trace", "measured_sinr_trace"] as const

export const ROLE_LABELS: Readonly<Record<string, string>> = {
  terminal: "终端",
  relay: "中继",
  gateway: "网关",
  passive_monitor: "被动监视",
  jammer: "干扰机",
}

export const LINK_ROLE_LABELS: Readonly<Record<string, string>> = {
  access: "接入",
  relay: "中继",
  backup: "备份",
  backbone: "骨干",
}

export const CHANNEL_MODE_LABELS: Readonly<Record<string, string>> = {
  physical_model: "物理模型",
  measured_loss_trace: "实测损耗回放",
  measured_sinr_trace: "实测信噪比回放",
}

/** The confidence levels a successful compilation can answer with. */
export const CONFIDENCE_LABELS: Readonly<Record<string, string>> = {
  measured_replay: "实测回放",
  hybrid_calibrated: "混合校准",
  model_assumption: "模型假定",
  extrapolated_or_fallback: "外推或回退",
}

// ---------------------------------------------------------------------------
// The canvas mapping: horizontal position on the canvas, height in the form
// ---------------------------------------------------------------------------

/** One node as the canvas draws it. */
export interface CanvasNode {
  readonly nodeId: string
  readonly label: string
  readonly role: string
  readonly profileId: string
  readonly x: number
  readonly y: number
  readonly z: number
}

/** One link as the canvas draws it; `label` is the distance between its ends. */
export interface CanvasEdge {
  readonly id: string
  readonly source: string
  readonly target: string
  readonly label: string
  readonly role: string
  readonly srcInterfaceId: string
  readonly dstInterfaceId: string
}

function nodePosition(node: NodeSpec | undefined): readonly [number, number, number] {
  const position = node?.position_m
  return [position?.[0] ?? 0, position?.[1] ?? 0, position?.[2] ?? 0]
}

/** A node's position as `[x, y, height]`, with the contract's defaults filled in. */
export function nodePositionOf(node: NodeSpec | undefined): readonly [number, number, number] {
  return nodePosition(node)
}

/** The three-dimensional distance between two nodes' positions, in meters. */
export function distanceBetweenNodes(a: NodeSpec | undefined, b: NodeSpec | undefined): number {
  const [ax, ay, az] = nodePosition(a)
  const [bx, by, bz] = nodePosition(b)
  return Math.sqrt((ax - bx) ** 2 + (ay - by) ** 2 + (az - bz) ** 2)
}

/** `60 m`, `60.3 m`: one decimal at most, never a trailing `.0`. */
export function formatDistance(meters: number): string {
  const rounded = Math.round(meters * 10) / 10
  return `${Number.isInteger(rounded) ? rounded.toFixed(0) : rounded.toFixed(1)} m`
}

/** Maps the document onto what the canvas draws: nodes, and links with their distances. */
export function documentToCanvas(doc: ScenarioDocument): { nodes: CanvasNode[]; edges: CanvasEdge[] } {
  const nodes = doc.common.nodes ?? {}
  const links = doc.common.logical_links ?? {}
  const profiles = doc.common.node_profiles ?? {}
  const canvasNodes: CanvasNode[] = Object.values(nodes).map((node) => {
    const [x, y, z] = nodePosition(node)
    const role = profiles[node.profile_id]?.role ?? ""
    return { nodeId: node.node_id, label: node.node_id, role, profileId: node.profile_id, x, y, z }
  })
  const canvasEdges: CanvasEdge[] = Object.values(links).map((link) => ({
    id: link.link_id,
    source: link.src_node_id,
    target: link.dst_node_id,
    label: formatDistance(distanceBetweenNodes(nodes[link.src_node_id], nodes[link.dst_node_id])),
    role: link.link_role ?? "access",
    srcInterfaceId: link.src_interface_id,
    dstInterfaceId: link.dst_interface_id,
  }))
  return { nodes: canvasNodes, edges: canvasEdges }
}

// ---------------------------------------------------------------------------
// Identifiers
// ---------------------------------------------------------------------------

/** The first free `<prefix><n>` id, counting from 1. */
export function uniqueId(existing: readonly string[], prefix: string): string {
  const taken = new Set(existing)
  let n = 1
  while (taken.has(`${prefix}${n}`)) {
    n += 1
  }
  return `${prefix}${n}`
}

// ---------------------------------------------------------------------------
// Starting points
// ---------------------------------------------------------------------------

/** The empty scenario one of the three ways starts from. */
export function emptyScenario(): ScenarioDocument {
  return fromPlainObject({
    scenario_id: "new-scenario",
    version: "1.0.0",
    duration_s: 1.0,
    environment: {
      propagation: { type: "prop.log_distance.v1", version: "1.0.0", params: { exponent: 3.0 } },
      noise_figure_db: 5.0,
      ambient_psd_dbm_hz: -174.0,
    },
    node_profiles: {},
    nodes: {},
    logical_links: {},
    traffic_flows: {},
    jammers: {},
  })
}

/** Renames the scenario or changes its duration — the basic fields' form. */
export function updateBasics(
  doc: ScenarioDocument,
  changes: { scenarioId?: string; durationS?: number },
): ScenarioDocument {
  const common = { ...doc.common }
  if (changes.scenarioId !== undefined && changes.scenarioId.trim() !== "") {
    common.scenario_id = changes.scenarioId.trim()
  }
  if (changes.durationS !== undefined && Number.isFinite(changes.durationS) && changes.durationS > 0) {
    common.duration_s = changes.durationS
  }
  return withCommon(doc, common)
}

// ---------------------------------------------------------------------------
// Node operations
// ---------------------------------------------------------------------------

function withCommon(doc: ScenarioDocument, common: ScenarioCommon): ScenarioDocument {
  return { common, rest: doc.rest }
}

function cloneMap<T>(map: Record<string, T> | undefined): Record<string, T> {
  return { ...(map ?? {}) }
}

/** A default interface the profile forms start from. */
export function defaultInterface(interfaceId: string): RadioInterfaceSpec {
  return {
    interface_id: interfaceId,
    band_center_hz: 2400000000,
    bandwidth_hz: 20000000,
    tx_power_dbm: 20,
    antenna: { type: "ant.isotropic.v1", version: "1.0.0" },
    protocol_stack: { type: "mac.tdma.v1", version: "1.0.0" },
    channel_mode: "physical_model",
  }
}

/** A default profile the 新增画像 button starts from. */
export function defaultProfile(profileId: string): NodeProfileSpec {
  return {
    profile_id: profileId,
    role: "terminal",
    mobility: { type: "mob.static.v1", version: "1.0.0" },
    interfaces: [defaultInterface("rf0")],
  }
}

/**
 * Adds a node that uses `profileId`, placed at `position` (or at the origin).
 * Returns the new document and the fresh node id (`node-1`, `node-2`, …).
 */
export function addNode(
  doc: ScenarioDocument,
  options: { profileId: string; position?: { x: number; y: number } },
): { document: ScenarioDocument; nodeId: string } {
  const nodes = cloneMap(doc.common.nodes)
  const nodeId = uniqueId(Object.keys(nodes), "node-")
  const { x = 0, y = 0 } = options.position ?? {}
  nodes[nodeId] = { node_id: nodeId, profile_id: options.profileId, position_m: [x, y, 0] }
  return { document: withCommon(doc, { ...doc.common, nodes }), nodeId }
}

/**
 * Renames a node: the map key, the node's `node_id`, and every link, flow and
 * jammer that names it. Refuses (returns the document unchanged) when the new
 * id is blank, already taken, or the node is unknown.
 */
export function renameNode(doc: ScenarioDocument, from: string, to: string): ScenarioDocument {
  const id = to.trim()
  const nodes = doc.common.nodes ?? {}
  if (id === "" || id === from || nodes[from] === undefined || nodes[id] !== undefined) {
    return doc
  }
  const renamed = { ...nodes[from]!, node_id: id }
  const nextNodes = cloneMap(nodes)
  delete nextNodes[from]
  nextNodes[id] = renamed
  const nextLinks = cloneMap(doc.common.logical_links)
  for (const [linkId, link] of Object.entries(nextLinks)) {
    if (link.src_node_id === from || link.dst_node_id === from) {
      nextLinks[linkId] = {
        ...link,
        src_node_id: link.src_node_id === from ? id : link.src_node_id,
        dst_node_id: link.dst_node_id === from ? id : link.dst_node_id,
      }
    }
  }
  const nextFlows = cloneMap(doc.common.traffic_flows)
  for (const [flowId, flow] of Object.entries(nextFlows)) {
    if (flow.src_node_id === from || flow.dst_node_id === from) {
      nextFlows[flowId] = {
        ...flow,
        src_node_id: flow.src_node_id === from ? id : flow.src_node_id,
        dst_node_id: flow.dst_node_id === from ? id : flow.dst_node_id,
      }
    }
  }
  const nextJammers = cloneMap(doc.common.jammers)
  for (const [jammerId, jammer] of Object.entries(nextJammers)) {
    if (jammer.node_id === from) {
      nextJammers[jammerId] = { ...jammer, node_id: id }
    }
  }
  return withCommon(doc, {
    ...doc.common,
    nodes: nextNodes,
    logical_links: nextLinks,
    traffic_flows: nextFlows,
    jammers: nextJammers,
  })
}

/** Moves a node on the canvas: its horizontal position changes, its height stays. */
export function moveNode(doc: ScenarioDocument, nodeId: string, x: number, y: number): ScenarioDocument {
  const node = doc.common.nodes?.[nodeId]
  if (node === undefined) {
    return doc
  }
  const [, , z] = nodePosition(node)
  const nextNodes = cloneMap(doc.common.nodes)
  nextNodes[nodeId] = { ...node, position_m: [x, y, z] }
  return withCommon(doc, { ...doc.common, nodes: nextNodes })
}

/** Sets a node's height, leaving its horizontal position alone. */
export function setNodePositionZ(doc: ScenarioDocument, nodeId: string, z: number): ScenarioDocument {
  const node = doc.common.nodes?.[nodeId]
  if (node === undefined) {
    return doc
  }
  const [x, y] = nodePosition(node)
  const nextNodes = cloneMap(doc.common.nodes)
  nextNodes[nodeId] = { ...node, position_m: [x, y, z] }
  return withCommon(doc, { ...doc.common, nodes: nextNodes })
}

/** Points a node at another profile. */
export function setNodeProfile(doc: ScenarioDocument, nodeId: string, profileId: string): ScenarioDocument {
  const node = doc.common.nodes?.[nodeId]
  if (node === undefined) {
    return doc
  }
  const nextNodes = cloneMap(doc.common.nodes)
  nextNodes[nodeId] = { ...node, profile_id: profileId }
  return withCommon(doc, { ...doc.common, nodes: nextNodes })
}

/** Sets the subnets a node belongs to; an empty list leaves the node with none. */
export function setNodeSubnets(doc: ScenarioDocument, nodeId: string, subnets: readonly string[]): ScenarioDocument {
  const node = doc.common.nodes?.[nodeId]
  if (node === undefined) {
    return doc
  }
  const trimmed = subnets.map((subnet) => subnet.trim()).filter((subnet) => subnet !== "")
  const updated = { ...node }
  if (trimmed.length === 0) {
    delete updated.subnet_ids
  } else {
    updated.subnet_ids = trimmed
  }
  const nextNodes = cloneMap(doc.common.nodes)
  nextNodes[nodeId] = updated
  return withCommon(doc, { ...doc.common, nodes: nextNodes })
}

/**
 * Removes a node, and with it every link that touches it, every flow that
 * starts or ends there, and every jammer attached to it. The node's profile
 * stays: profiles are shared.
 */
export function removeNode(doc: ScenarioDocument, nodeId: string): ScenarioDocument {
  const nodes = doc.common.nodes ?? {}
  if (nodes[nodeId] === undefined) {
    return doc
  }
  const nextNodes = cloneMap(nodes)
  delete nextNodes[nodeId]
  const nextLinks = cloneMap(doc.common.logical_links)
  for (const [linkId, link] of Object.entries(nextLinks)) {
    if (link.src_node_id === nodeId || link.dst_node_id === nodeId) {
      delete nextLinks[linkId]
    }
  }
  const nextFlows = cloneMap(doc.common.traffic_flows)
  for (const [flowId, flow] of Object.entries(nextFlows)) {
    if (flow.src_node_id === nodeId || flow.dst_node_id === nodeId) {
      delete nextFlows[flowId]
    }
  }
  const nextJammers = cloneMap(doc.common.jammers)
  for (const [jammerId, jammer] of Object.entries(nextJammers)) {
    if (jammer.node_id === nodeId) {
      delete nextJammers[jammerId]
    }
  }
  return withCommon(doc, {
    ...doc.common,
    nodes: nextNodes,
    logical_links: nextLinks,
    traffic_flows: nextFlows,
    jammers: nextJammers,
  })
}

// ---------------------------------------------------------------------------
// Link operations
// ---------------------------------------------------------------------------

/** The first free link id between two nodes: `a>b`, then `a>b-2`, … */
function freeLinkId(existing: readonly string[], src: string, dst: string): string {
  const taken = new Set(existing)
  const base = `${src}>${dst}`
  if (!taken.has(base)) {
    return base
  }
  let n = 2
  while (taken.has(`${base}-${n}`)) {
    n += 1
  }
  return `${base}-${n}`
}

/**
 * Adds a link from one node's interface to another node's interface — the way
 * a drag across the canvas connects two nodes, or the side panel's form does.
 */
export function addLink(
  doc: ScenarioDocument,
  options: { srcNodeId: string; srcInterfaceId: string; dstNodeId: string; dstInterfaceId: string; linkRole: string },
): { document: ScenarioDocument; linkId: string } {
  const links = cloneMap(doc.common.logical_links)
  const linkId = freeLinkId(Object.keys(links), options.srcNodeId, options.dstNodeId)
  links[linkId] = {
    link_id: linkId,
    src_node_id: options.srcNodeId,
    src_interface_id: options.srcInterfaceId,
    dst_node_id: options.dstNodeId,
    dst_interface_id: options.dstInterfaceId,
    link_role: options.linkRole,
  }
  return { document: withCommon(doc, { ...doc.common, logical_links: links }), linkId }
}

/** Edits a link's role and its two interfaces. */
export function updateLink(
  doc: ScenarioDocument,
  linkId: string,
  changes: { linkRole?: string; srcInterfaceId?: string; dstInterfaceId?: string },
): ScenarioDocument {
  const links = doc.common.logical_links ?? {}
  const link = links[linkId]
  if (link === undefined) {
    return doc
  }
  const nextLinks = cloneMap(links)
  nextLinks[linkId] = {
    ...link,
    link_role: changes.linkRole ?? link.link_role,
    src_interface_id: changes.srcInterfaceId ?? link.src_interface_id,
    dst_interface_id: changes.dstInterfaceId ?? link.dst_interface_id,
  }
  return withCommon(doc, { ...doc.common, logical_links: nextLinks })
}

/** Removes a link. */
export function removeLink(doc: ScenarioDocument, linkId: string): ScenarioDocument {
  const links = cloneMap(doc.common.logical_links)
  delete links[linkId]
  return withCommon(doc, { ...doc.common, logical_links: links })
}

// ---------------------------------------------------------------------------
// Traffic flow operations
// ---------------------------------------------------------------------------

/**
 * Adds a constant-bit-rate flow between two nodes. The rate, the times and the
 * MCS are the fields the side panel edits.
 */
export function addFlow(
  doc: ScenarioDocument,
  options: {
    srcNodeId: string
    dstNodeId: string
    ratePps: number
    startS: number
    stopS: number
    mcs: number
    packetSizeBytes: number
  },
): { document: ScenarioDocument; flowId: string } {
  const flows = cloneMap(doc.common.traffic_flows)
  const flowId = uniqueId(Object.keys(flows), "flow-")
  flows[flowId] = {
    flow_id: flowId,
    src_node_id: options.srcNodeId,
    dst_node_id: options.dstNodeId,
    model: { type: "traffic.cbr.v1", version: "1.0.0", params: { rate_pps: options.ratePps } },
    start_s: options.startS,
    stop_s: options.stopS,
    packet_size_bytes: options.packetSizeBytes,
    mcs: options.mcs,
  }
  return { document: withCommon(doc, { ...doc.common, traffic_flows: flows }), flowId }
}

/** Edits a flow's endpoints, rate, times, packet size or MCS. */
export function updateFlow(
  doc: ScenarioDocument,
  flowId: string,
  changes: Partial<{
    srcNodeId: string
    dstNodeId: string
    ratePps: number
    startS: number
    stopS: number
    mcs: number
    packetSizeBytes: number
  }>,
): ScenarioDocument {
  const flows = doc.common.traffic_flows ?? {}
  const flow = flows[flowId]
  if (flow === undefined) {
    return doc
  }
  const nextFlows = cloneMap(flows)
  const params = { ...(flow.model.params ?? {}) }
  if (changes.ratePps !== undefined) {
    params["rate_pps"] = changes.ratePps
  }
  nextFlows[flowId] = {
    ...flow,
    src_node_id: changes.srcNodeId ?? flow.src_node_id,
    dst_node_id: changes.dstNodeId ?? flow.dst_node_id,
    model: { ...flow.model, params },
    start_s: changes.startS ?? flow.start_s,
    stop_s: changes.stopS ?? flow.stop_s,
    packet_size_bytes: changes.packetSizeBytes ?? flow.packet_size_bytes,
    mcs: changes.mcs ?? flow.mcs,
  }
  return withCommon(doc, { ...doc.common, traffic_flows: nextFlows })
}

/** Removes a flow. */
export function removeFlow(doc: ScenarioDocument, flowId: string): ScenarioDocument {
  const flows = cloneMap(doc.common.traffic_flows)
  delete flows[flowId]
  return withCommon(doc, { ...doc.common, traffic_flows: flows })
}

// ---------------------------------------------------------------------------
// The environment
// ---------------------------------------------------------------------------

/**
 * Edits the environment: the propagation model and its version, the exponent
 * in its parameters, the noise figure and the ambient PSD. Parameters the form
 * does not touch are kept.
 */
export function updateEnvironment(
  doc: ScenarioDocument,
  changes: { propagationType?: string; propagationVersion?: string; exponent?: number; noiseFigureDb?: number; ambientPsdDbmHz?: number },
): ScenarioDocument {
  const propagation = doc.common.environment.propagation
  const params = { ...(propagation.params ?? {}) }
  if (changes.exponent !== undefined) {
    params["exponent"] = changes.exponent
  }
  const environment: EnvironmentSpec = {
    propagation: {
      ...propagation,
      type: changes.propagationType ?? propagation.type,
      version: changes.propagationVersion ?? propagation.version,
      params,
    },
    noise_figure_db: changes.noiseFigureDb ?? doc.common.environment.noise_figure_db,
    ambient_psd_dbm_hz: changes.ambientPsdDbmHz ?? doc.common.environment.ambient_psd_dbm_hz,
  }
  return withCommon(doc, { ...doc.common, environment })
}

// ---------------------------------------------------------------------------
// Jammer operations
// ---------------------------------------------------------------------------

/** Adds a jammer on one node's interface, with its waveform and parameters. */
export function addJammer(
  doc: ScenarioDocument,
  options: {
    nodeId: string
    interfaceId: string
    waveformType: string
    waveformVersion: string
    pulsePeriodS?: number
    dutyCycle?: number
    startS?: number
    stopS?: number | null
  },
): { document: ScenarioDocument; jammerId: string } {
  const jammers = cloneMap(doc.common.jammers)
  const jammerId = uniqueId(Object.keys(jammers), "jammer-")
  const params: Record<string, unknown> = {}
  if (options.pulsePeriodS !== undefined) {
    params["pulse_period_s"] = options.pulsePeriodS
  }
  if (options.dutyCycle !== undefined) {
    params["duty_cycle"] = options.dutyCycle
  }
  jammers[jammerId] = {
    jammer_id: jammerId,
    node_id: options.nodeId,
    interface_id: options.interfaceId,
    waveform: { type: options.waveformType, version: options.waveformVersion, params },
    start_s: options.startS ?? 0,
    stop_s: options.stopS === undefined ? null : options.stopS,
  }
  return { document: withCommon(doc, { ...doc.common, jammers }), jammerId }
}

/** Edits a jammer's node, interface, waveform, parameters or times. */
export function updateJammer(
  doc: ScenarioDocument,
  jammerId: string,
  changes: Partial<{
    nodeId: string
    interfaceId: string
    waveformType: string
    waveformVersion: string
    pulsePeriodS: number
    dutyCycle: number
    startS: number
    stopS: number | null
  }>,
): ScenarioDocument {
  const jammers = doc.common.jammers ?? {}
  const jammer = jammers[jammerId]
  if (jammer === undefined) {
    return doc
  }
  const params = { ...(jammer.waveform.params ?? {}) }
  if (changes.pulsePeriodS !== undefined) {
    params["pulse_period_s"] = changes.pulsePeriodS
  }
  if (changes.dutyCycle !== undefined) {
    params["duty_cycle"] = changes.dutyCycle
  }
  const nextJammers = cloneMap(jammers)
  nextJammers[jammerId] = {
    ...jammer,
    node_id: changes.nodeId ?? jammer.node_id,
    interface_id: changes.interfaceId ?? jammer.interface_id,
    waveform: {
      ...jammer.waveform,
      type: changes.waveformType ?? jammer.waveform.type,
      version: changes.waveformVersion ?? jammer.waveform.version,
      params,
    },
    start_s: changes.startS ?? jammer.start_s,
    stop_s: changes.stopS !== undefined ? changes.stopS : jammer.stop_s,
  }
  return withCommon(doc, { ...doc.common, jammers: nextJammers })
}

/** Removes a jammer. */
export function removeJammer(doc: ScenarioDocument, jammerId: string): ScenarioDocument {
  const jammers = cloneMap(doc.common.jammers)
  delete jammers[jammerId]
  return withCommon(doc, { ...doc.common, jammers })
}

// ---------------------------------------------------------------------------
// Node profiles
// ---------------------------------------------------------------------------

/** Adds (or replaces, by stable id) one of the scenario's own profiles. */
export function addProfile(doc: ScenarioDocument, profile: NodeProfileSpec): ScenarioDocument {
  const profiles = cloneMap(doc.common.node_profiles)
  profiles[profile.profile_id] = profile
  return withCommon(doc, { ...doc.common, node_profiles: profiles })
}

/**
 * Copies a profile deeply under a fresh id: `<id>-copy`, then `<id>-copy-2`, …
 * This is how a preset bundle's read-only profile becomes the user's own.
 */
export function copyProfile(profile: NodeProfileSpec, existingProfileIds: readonly string[]): NodeProfileSpec {
  const taken = new Set(existingProfileIds)
  let candidate = `${profile.profile_id}-copy`
  let n = 2
  while (taken.has(candidate)) {
    candidate = `${profile.profile_id}-copy-${n}`
    n += 1
  }
  const clone = structuredClone(profile) as NodeProfileSpec
  return { ...clone, profile_id: candidate }
}

/** Copies a preset bundle's profile into the scenario as one of the user's own. */
export function copyPresetProfileIntoDocument(
  doc: ScenarioDocument,
  profile: NodeProfileSpec,
): { document: ScenarioDocument; profileId: string } {
  const copy = copyProfile(profile, Object.keys(doc.common.node_profiles ?? {}))
  return { document: addProfile(doc, copy), profileId: copy.profile_id }
}

/** Edits a profile's role. */
export function updateProfile(doc: ScenarioDocument, profileId: string, changes: { role?: string }): ScenarioDocument {
  const profiles = doc.common.node_profiles ?? {}
  const profile = profiles[profileId]
  if (profile === undefined) {
    return doc
  }
  const nextProfiles = cloneMap(profiles)
  nextProfiles[profileId] = { ...profile, role: changes.role ?? profile.role }
  return withCommon(doc, { ...doc.common, node_profiles: nextProfiles })
}

/** Edits a profile's mobility model and its version; the parameters pass through. */
export function updateProfileMobility(
  doc: ScenarioDocument,
  profileId: string,
  changes: { type?: string; version?: string },
): ScenarioDocument {
  const profiles = doc.common.node_profiles ?? {}
  const profile = profiles[profileId]
  if (profile === undefined) {
    return doc
  }
  const nextProfiles = cloneMap(profiles)
  nextProfiles[profileId] = {
    ...profile,
    mobility: {
      ...profile.mobility,
      type: changes.type ?? profile.mobility.type,
      version: changes.version ?? profile.mobility.version,
    },
  }
  return withCommon(doc, { ...doc.common, node_profiles: nextProfiles })
}

/** Edits one interface of a profile. */
export function updateProfileInterface(
  doc: ScenarioDocument,
  profileId: string,
  index: number,
  changes: Partial<RadioInterfaceSpec>,
): ScenarioDocument {
  const profiles = doc.common.node_profiles ?? {}
  const profile = profiles[profileId]
  const iface = profile?.interfaces[index]
  if (profile === undefined || iface === undefined) {
    return doc
  }
  const interfaces = profile.interfaces.map((candidate, i) => (i === index ? { ...candidate, ...changes } : candidate))
  const nextProfiles = cloneMap(profiles)
  nextProfiles[profileId] = { ...profile, interfaces }
  return withCommon(doc, { ...doc.common, node_profiles: nextProfiles })
}

/** Appends one default interface to a profile (`rf1`, `rf2`, …). */
export function addProfileInterface(doc: ScenarioDocument, profileId: string): ScenarioDocument {
  const profiles = doc.common.node_profiles ?? {}
  const profile = profiles[profileId]
  if (profile === undefined) {
    return doc
  }
  const taken = profile.interfaces.map((iface) => iface.interface_id)
  let n = profile.interfaces.length
  let id = `rf${n}`
  while (taken.includes(id)) {
    n += 1
    id = `rf${n}`
  }
  const nextProfiles = cloneMap(profiles)
  nextProfiles[profileId] = { ...profile, interfaces: [...profile.interfaces, defaultInterface(id)] }
  return withCommon(doc, { ...doc.common, node_profiles: nextProfiles })
}

/** Removes one interface of a profile; the last one stays. */
export function removeProfileInterface(doc: ScenarioDocument, profileId: string, index: number): ScenarioDocument {
  const profiles = doc.common.node_profiles ?? {}
  const profile = profiles[profileId]
  if (profile === undefined || profile.interfaces.length <= 1) {
    return doc
  }
  const nextProfiles = cloneMap(profiles)
  nextProfiles[profileId] = { ...profile, interfaces: profile.interfaces.filter((_, i) => i !== index) }
  return withCommon(doc, { ...doc.common, node_profiles: nextProfiles })
}

/** Removes one of the scenario's own profiles; preset bundles' profiles are not here. */
export function removeProfile(doc: ScenarioDocument, profileId: string): ScenarioDocument {
  const profiles = cloneMap(doc.common.node_profiles)
  delete profiles[profileId]
  return withCommon(doc, { ...doc.common, node_profiles: profiles })
}

// ---------------------------------------------------------------------------
// Scenario Preset bundles: references, and the bundles' read-only profiles
// ---------------------------------------------------------------------------

/**
 * Adds a reference to a preset version the console knows; a version already
 * referenced is not added again.
 */
export function addPresetRef(doc: ScenarioDocument, ref: PresetRefSpec): ScenarioDocument {
  const refs = doc.common.preset_refs ?? []
  const exists = refs.some((candidate) => candidate.preset_id === ref.preset_id && candidate.version === ref.version)
  if (exists) {
    return doc
  }
  return withCommon(doc, { ...doc.common, preset_refs: [...refs, ref] })
}

/** Removes one preset reference. */
export function removePresetRef(doc: ScenarioDocument, ref: PresetRefSpec): ScenarioDocument {
  const refs = doc.common.preset_refs ?? []
  return withCommon(doc, {
    ...doc.common,
    preset_refs: refs.filter((candidate) => !(candidate.preset_id === ref.preset_id && candidate.version === ref.version)),
  })
}

/**
 * One profile the palette offers: one of the scenario's own, or one a
 * referenced Scenario Preset bundle brings (read-only). `key` distinguishes
 * the two in a select; `profileId` is the id the document records.
 */
export interface ProfileChoice {
  readonly key: string
  readonly profileId: string
  readonly label: string
  readonly fromPreset: boolean
}

/** The bundles the document's `preset_refs` name, among the known ones. */
export function referencedBundles(doc: ScenarioDocument, bundles: readonly KnownBundle[]): KnownBundle[] {
  const found: KnownBundle[] = []
  for (const ref of doc.common.preset_refs ?? []) {
    const bundle = bundles.find((candidate) => candidate.presetId === ref.preset_id && candidate.version === ref.version)
    if (bundle !== undefined && !found.includes(bundle)) {
      found.push(bundle)
    }
  }
  return found
}

/** The palette's choices: the scenario's own profiles, then its bundles' (read-only). */
export function profileChoices(doc: ScenarioDocument, bundles: readonly KnownBundle[]): ProfileChoice[] {
  const own: ProfileChoice[] = Object.keys(doc.common.node_profiles ?? {}).map((id) => ({
    key: id,
    profileId: id,
    label: id,
    fromPreset: false,
  }))
  const preset: ProfileChoice[] = []
  for (const bundle of referencedBundles(doc, bundles)) {
    for (const id of Object.keys(bundle.profiles)) {
      preset.push({
        key: `preset|${bundle.presetId}@${bundle.version}|${id}`,
        profileId: id,
        label: `${id}（预设包）`,
        fromPreset: true,
      })
    }
  }
  return [...own, ...preset]
}

/** The profile a node references: the scenario's own map first, then the bundles'. */
export function profileOf(
  doc: ScenarioDocument,
  bundles: readonly KnownBundle[],
  profileId: string,
): NodeProfileSpec | undefined {
  return (
    doc.common.node_profiles?.[profileId] ??
    referencedBundles(doc, bundles)
      .map((bundle) => bundle.profiles[profileId])
      .find((profile) => profile !== undefined)
  )
}

/** The interface ids the node's profile offers, for the interface selects. */
export function interfaceIdsOf(doc: ScenarioDocument, bundles: readonly KnownBundle[], nodeId: string): string[] {
  const node = doc.common.nodes?.[nodeId]
  if (node === undefined) {
    return []
  }
  const profile = profileOf(doc, bundles, node.profile_id)
  return (profile?.interfaces ?? []).map((iface) => iface.interface_id)
}

/** One Scenario Preset bundle the console knows the contents of. */
export interface KnownBundle {
  readonly presetId: string
  readonly version: string
  /** The node profiles the bundle brings; they are read-only in the editor. */
  readonly profiles: Record<string, NodeProfileSpec>
  /** The whole bundle document, sent as-is when the user registers it. */
  readonly document: Record<string, unknown>
  /** The name the panel shows the user. */
  readonly label: string
}

/**
 * Accepts a parsed object as a bundle when it carries a `preset_id`, a
 * `version` and `node_profiles`; answers null otherwise. The bundles' own
 * `plugin_bindings`, `default_analyzers` and `remove_ids` pass through inside
 * `document`.
 */
export function bundleFromDocument(obj: unknown, label: string): KnownBundle | null {
  if (!isPlainObject(obj)) {
    return null
  }
  const presetId = typeof obj.preset_id === "string" ? obj.preset_id.trim() : ""
  const version = typeof obj.version === "string" ? obj.version : typeof obj.version === "number" ? String(obj.version) : ""
  if (presetId === "" || version === "" || !isPlainObject(obj.node_profiles)) {
    return null
  }
  const profiles: Record<string, NodeProfileSpec> = {}
  for (const [id, profile] of Object.entries(obj.node_profiles)) {
    if (isPlainObject(profile) && Array.isArray(profile.interfaces)) {
      profiles[id] = profile as unknown as NodeProfileSpec
    }
  }
  return { presetId, version, profiles, document: obj, label }
}

export type BundleParseResult = { ok: true; bundle: KnownBundle } | { ok: false; error: string }

/** Reads a bundle document written as YAML or JSON, pasted or uploaded. */
export function parseBundleDocument(text: string, label: string): BundleParseResult {
  let obj: unknown
  try {
    obj = load(text)
  } catch (error) {
    return { ok: false, error: `无法解析预设包文档：${error instanceof Error ? error.message : String(error)}` }
  }
  const bundle = bundleFromDocument(obj, label)
  if (bundle === null) {
    return { ok: false, error: "这不是场景预设包文档：需要 preset_id、version 和 node_profiles 字段。" }
  }
  return { ok: true, bundle }
}

// ---------------------------------------------------------------------------
// The editor's model ends here. Generating a network from parameters is the
// platform's scenario generator's work (the design's Q37): the gateway serves
// no route that runs it, so the page says so instead of standing in for it.
// ---------------------------------------------------------------------------
