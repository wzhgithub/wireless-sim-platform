/**
 * Tests for the 场景 page's editor model: the pure functions that hold a
 * ScenarioSpec document, map it onto the topology canvas and back, and parse
 * documents. No React and no canvas library take part — the canvas itself is a
 * thin layer over these functions.
 */

import { describe, expect, it } from "vitest"
import {
  type NodeProfileSpec,
  addFlow,
  addJammer,
  addLink,
  addNode,
  addPresetRef,
  addProfile,
  addProfileInterface,
  copyProfile,
  copyPresetProfileIntoDocument,
  documentToCanvas,
  emptyScenario,
  formatDistance,
  interfaceIdsOf,
  moveNode,
  parseBundleDocument,
  parseScenarioDocument,
  profileChoices,
  profileOf,
  removeFlow,
  removeJammer,
  removeLink,
  removeNode,
  removePresetRef,
  removeProfile,
  removeProfileInterface,
  renameNode,
  serializeScenarioDocument,
  setNodePositionZ,
  setNodeProfile,
  setNodeSubnets,
  toPlainObject,
  updateBasics,
  updateEnvironment,
  updateFlow,
  updateJammer,
  updateLink,
  updateProfileInterface,
  updateProfileMobility,
} from "./model"
import { EXAMPLE_SCENARIOS, SHIPPED_BUNDLES } from "./shipped"

/** Parses one of the shipped examples by its label. */
function exampleDocument(label: string) {
  const example = EXAMPLE_SCENARIOS.find((candidate) => candidate.label === label)
  if (example === undefined) {
    throw new Error(`no shipped example named ${label}`)
  }
  const parsed = parseScenarioDocument(example.text)
  if (!parsed.ok) {
    throw new Error(`shipped example ${label} does not parse: ${parsed.error}`)
  }
  return parsed.document
}

describe("the empty scenario", () => {
  it("has a name, a duration, an environment and empty topology maps", () => {
    const doc = emptyScenario()
    expect(doc.common.scenario_id).toBe("new-scenario")
    expect(doc.common.duration_s).toBeGreaterThan(0)
    expect(doc.common.environment.propagation.type).toBe("prop.log_distance.v1")
    expect(doc.common.nodes).toEqual({})
    expect(doc.common.node_profiles).toEqual({})
    expect(doc.common.logical_links).toEqual({})
    expect(doc.common.traffic_flows).toEqual({})
    expect(doc.common.jammers).toEqual({})
  })
})

describe("parsing and serializing scenario documents", () => {
  it("round-trips a document through text without change", () => {
    const first = parseScenarioDocument(EXAMPLE_SCENARIOS[0]!.text)
    if (!first.ok) {
      throw new Error(first.error)
    }
    const second = parseScenarioDocument(serializeScenarioDocument(first.document))
    expect(second).toEqual(first)
  })

  it("accepts JSON text as well as YAML", () => {
    const parsed = parseScenarioDocument(
      JSON.stringify({
        scenario_id: "json-scenario",
        duration_s: 2,
        environment: { propagation: { type: "prop.log_distance.v1", version: "1.0.0" } },
      }),
    )
    expect(parsed.ok).toBe(true)
    if (parsed.ok) {
      expect(parsed.document.common.scenario_id).toBe("json-scenario")
    }
  })

  it("reports a broken document with a message", () => {
    const parsed = parseScenarioDocument("scenario_id: [unclosed")
    expect(parsed.ok).toBe(false)
    if (!parsed.ok) {
      expect(parsed.error.length).toBeGreaterThan(0)
    }
  })

  it("rejects a document that is not a ScenarioSpec", () => {
    for (const text of [
      "just some text",
      "scenario_id: ''\nduration_s: 1\nenvironment: {propagation: {type: t, version: '1'}}",
      "scenario_id: x\nduration_s: 0\nenvironment: {propagation: {type: t, version: '1'}}",
      "scenario_id: x\nduration_s: 1\nenvironment: {}",
    ]) {
      expect(parseScenarioDocument(text).ok).toBe(false)
    }
  })

  it("keeps the fields the editor does not edit untouched", () => {
    const parsed = parseScenarioDocument(
      [
        "scenario_id: kept",
        "duration_s: 1",
        "environment: {propagation: {type: prop.log_distance.v1, version: '1.0.0'}}",
        "base_seed: 7",
        "output_level: diagnostic_full",
        "faults: {f1: {fault_id: f1, target_scope: {all_nodes: true}, rule: {type: fault.v1, version: '1.0.0'}}}",
        "plugin_bindings: {}",
        "remove_ids: {}",
      ].join("\n"),
    )
    expect(parsed.ok).toBe(true)
    if (!parsed.ok) {
      return
    }
    // A round-trip through the text view leaves the unedited fields as they were.
    const round = parseScenarioDocument(serializeScenarioDocument(parsed.document))
    expect(round.ok).toBe(true)
    if (round.ok) {
      expect(round.document.rest.base_seed).toBe(7)
      expect(round.document.rest.output_level).toBe("diagnostic_full")
      expect(round.document.rest.faults).toEqual(parsed.document.rest.faults)
    }
  })
})

describe("mapping a document onto the canvas", () => {
  it("gives each node its horizontal position and keeps the height separate", () => {
    const doc = exampleDocument("点对点链路")
    const { nodes } = documentToCanvas(doc)
    const a = nodes.find((node) => node.nodeId === "a")
    const b = nodes.find((node) => node.nodeId === "b")
    expect(a).toMatchObject({ x: 0, y: 0, z: 1.5, profileId: "node-a", role: "terminal" })
    expect(b).toMatchObject({ x: 60, y: 0, z: 1.5 })
  })

  it("writes the distance between the two ends on every link", () => {
    const doc = exampleDocument("点对点链路")
    const { edges } = documentToCanvas(doc)
    expect(edges).toHaveLength(1)
    expect(edges[0]).toMatchObject({
      id: "a>b",
      source: "a",
      target: "b",
      label: "60 m",
      role: "access",
      srcInterfaceId: "rf0",
      dstInterfaceId: "rf0",
    })
  })

  it("measures the height into the distance", () => {
    const doc = exampleDocument("单中继骨干网")
    const { edges } = documentToCanvas(doc)
    // r0 sits at [60, 0, 10] and t0 at [0, 0, 1.5]: the distance is not the flat 60 m.
    const link = edges.find((edge) => edge.id === "t0>r0")
    expect(link?.label).not.toBe("60 m")
    expect(link?.label).toMatch(/^60\.\d m$/)
  })

  it("formats distances without a trailing decimal zero", () => {
    expect(formatDistance(60)).toBe("60 m")
    expect(formatDistance(60.25)).toBe("60.3 m")
  })
})

describe("node operations", () => {
  it("adds a node with a fresh id, a profile and a position", () => {
    let doc = emptyScenario()
    doc = addProfile(doc, {
      profile_id: "p1",
      role: "terminal",
      mobility: { type: "mob.static.v1", version: "1.0.0" },
      interfaces: [
        {
          interface_id: "rf0",
          band_center_hz: 2400000000,
          bandwidth_hz: 20000000,
          tx_power_dbm: 20,
          antenna: { type: "ant.isotropic.v1", version: "1.0.0" },
          protocol_stack: { type: "mac.tdma.v1", version: "1.0.0" },
        },
      ],
    })
    const added = addNode(doc, { profileId: "p1", position: { x: 40, y: 30 } })
    expect(added.nodeId).toBe("node-1")
    expect(added.document.common.nodes?.["node-1"]).toEqual({
      node_id: "node-1",
      profile_id: "p1",
      position_m: [40, 30, 0],
    })
    // A second node never reuses the first node's id.
    const second = addNode(added.document, { profileId: "p1" })
    expect(second.nodeId).toBe("node-2")
  })

  it("moves a node on the canvas: the document's horizontal position follows, the height stays", () => {
    const doc = exampleDocument("点对点链路")
    const moved = moveNode(doc, "a", 15, 25)
    expect(moved.common.nodes?.a?.position_m).toEqual([15, 25, 1.5])
    expect(documentToCanvas(moved).nodes.find((node) => node.nodeId === "a")).toMatchObject({ x: 15, y: 25, z: 1.5 })
  })

  it("changes a node's height without moving it horizontally", () => {
    const doc = exampleDocument("点对点链路")
    const raised = setNodePositionZ(doc, "b", 12)
    expect(raised.common.nodes?.b?.position_m).toEqual([60, 0, 12])
  })

  it("renames a node and every link, flow and jammer that references it", () => {
    let doc = exampleDocument("点对点链路")
    doc = addJammer(doc, {
      nodeId: "b",
      interfaceId: "rf0",
      waveformType: "jammer.pulsed.v1",
      waveformVersion: "1.0.0",
    }).document
    const renamed = renameNode(doc, "b", "blue")
    expect(renamed.common.nodes?.blue).toBeDefined()
    expect(renamed.common.nodes?.b).toBeUndefined()
    expect(renamed.common.logical_links?.["a>b"]?.dst_node_id).toBe("blue")
    expect(renamed.common.traffic_flows?.victim?.dst_node_id).toBe("blue")
    expect(Object.values(renamed.common.jammers ?? {})[0]?.node_id).toBe("blue")
  })

  it("refuses to rename a node to an empty or already-taken id", () => {
    const doc = exampleDocument("点对点链路")
    expect(renameNode(doc, "a", "")).toBe(doc)
    expect(renameNode(doc, "a", "   ")).toBe(doc)
    expect(renameNode(doc, "a", "b")).toBe(doc)
    expect(renameNode(doc, "missing", "c")).toBe(doc)
  })

  it("removes a node together with its links, flows and jammers", () => {
    let doc = exampleDocument("点对点链路")
    doc = addJammer(doc, {
      nodeId: "b",
      interfaceId: "rf0",
      waveformType: "jammer.pulsed.v1",
      waveformVersion: "1.0.0",
    }).document
    const removed = removeNode(doc, "b")
    expect(removed.common.nodes?.b).toBeUndefined()
    expect(removed.common.logical_links).toEqual({})
    expect(removed.common.traffic_flows).toEqual({})
    expect(removed.common.jammers).toEqual({})
    // The profile stays: other nodes may still use it.
    expect(removed.common.node_profiles?.["node-b"]).toBeDefined()
  })

  it("changes a node's profile and subnets", () => {
    const doc = exampleDocument("点对点链路")
    expect(setNodeProfile(doc, "a", "node-b").common.nodes?.a?.profile_id).toBe("node-b")
    const subnetted = setNodeSubnets(doc, "a", ["alpha", "core"])
    expect(subnetted.common.nodes?.a?.subnet_ids).toEqual(["alpha", "core"])
  })
})

describe("link operations", () => {
  function docWithTwoNodes() {
    let doc = emptyScenario()
    doc = addProfile(doc, {
      profile_id: "p1",
      role: "terminal",
      mobility: { type: "mob.static.v1", version: "1.0.0" },
      interfaces: [
        {
          interface_id: "rf0",
          band_center_hz: 2400000000,
          bandwidth_hz: 20000000,
          tx_power_dbm: 20,
          antenna: { type: "ant.isotropic.v1", version: "1.0.0" },
          protocol_stack: { type: "mac.tdma.v1", version: "1.0.0" },
        },
      ],
    })
    doc = addNode(doc, { profileId: "p1" }).document
    doc = addNode(doc, { profileId: "p1" }).document
    return doc
  }

  it("adds a link with its role and both interfaces", () => {
    const doc = docWithTwoNodes()
    const added = addLink(doc, {
      srcNodeId: "node-1",
      srcInterfaceId: "rf0",
      dstNodeId: "node-2",
      dstInterfaceId: "rf0",
      linkRole: "access",
    })
    expect(added.linkId).toBe("node-1>node-2")
    expect(added.document.common.logical_links?.["node-1>node-2"]).toEqual({
      link_id: "node-1>node-2",
      src_node_id: "node-1",
      src_interface_id: "rf0",
      dst_node_id: "node-2",
      dst_interface_id: "rf0",
      link_role: "access",
    })
  })

  it("gives a second link between the same nodes a free id", () => {
    const doc = docWithTwoNodes()
    const first = addLink(doc, {
      srcNodeId: "node-1",
      srcInterfaceId: "rf0",
      dstNodeId: "node-2",
      dstInterfaceId: "rf0",
      linkRole: "access",
    })
    const second = addLink(first.document, {
      srcNodeId: "node-1",
      srcInterfaceId: "rf0",
      dstNodeId: "node-2",
      dstInterfaceId: "rf0",
      linkRole: "backup",
    })
    expect(second.linkId).toBe("node-1>node-2-2")
  })

  it("edits a link's role and interfaces", () => {
    const doc = docWithTwoNodes()
    const added = addLink(doc, {
      srcNodeId: "node-1",
      srcInterfaceId: "rf0",
      dstNodeId: "node-2",
      dstInterfaceId: "rf0",
      linkRole: "access",
    })
    const updated = updateLink(added.document, "node-1>node-2", {
      linkRole: "backbone",
      dstInterfaceId: "rf1",
    })
    expect(updated.common.logical_links?.["node-1>node-2"]?.link_role).toBe("backbone")
    expect(updated.common.logical_links?.["node-1>node-2"]?.dst_interface_id).toBe("rf1")
    expect(removeLink(updated, "node-1>node-2").common.logical_links).toEqual({})
  })
})

describe("traffic flow operations", () => {
  function docWithTwoNodes() {
    let doc = emptyScenario()
    doc = addProfile(doc, {
      profile_id: "p1",
      role: "terminal",
      mobility: { type: "mob.static.v1", version: "1.0.0" },
      interfaces: [
        {
          interface_id: "rf0",
          band_center_hz: 2400000000,
          bandwidth_hz: 20000000,
          tx_power_dbm: 20,
          antenna: { type: "ant.isotropic.v1", version: "1.0.0" },
          protocol_stack: { type: "mac.tdma.v1", version: "1.0.0" },
        },
      ],
    })
    doc = addNode(doc, { profileId: "p1" }).document
    doc = addNode(doc, { profileId: "p1" }).document
    return doc
  }

  it("adds a CBR flow with its rate, times and MCS", () => {
    const doc = docWithTwoNodes()
    const added = addFlow(doc, {
      srcNodeId: "node-1",
      dstNodeId: "node-2",
      ratePps: 10,
      startS: 0,
      stopS: 0.5,
      mcs: 2,
      packetSizeBytes: 512,
    })
    expect(added.flowId).toBe("flow-1")
    expect(added.document.common.traffic_flows?.["flow-1"]).toEqual({
      flow_id: "flow-1",
      src_node_id: "node-1",
      dst_node_id: "node-2",
      model: { type: "traffic.cbr.v1", version: "1.0.0", params: { rate_pps: 10 } },
      start_s: 0,
      stop_s: 0.5,
      packet_size_bytes: 512,
      mcs: 2,
    })
  })

  it("edits and removes a flow", () => {
    const doc = docWithTwoNodes()
    const added = addFlow(doc, {
      srcNodeId: "node-1",
      dstNodeId: "node-2",
      ratePps: 10,
      startS: 0,
      stopS: 0.5,
      mcs: 2,
      packetSizeBytes: 512,
    })
    const updated = updateFlow(added.document, "flow-1", { ratePps: 25, stopS: 0.4 })
    expect(updated.common.traffic_flows?.["flow-1"]?.model.params).toEqual({ rate_pps: 25 })
    expect(updated.common.traffic_flows?.["flow-1"]?.stop_s).toBe(0.4)
    expect(removeFlow(updated, "flow-1").common.traffic_flows).toEqual({})
  })
})

describe("editing the environment", () => {
  it("changes the propagation model, its exponent, the noise figure and the ambient PSD", () => {
    const doc = exampleDocument("点对点链路")
    const edited = updateEnvironment(doc, {
      propagationType: "prop.two_ray.v1",
      propagationVersion: "2.0.0",
      exponent: 2.5,
      noiseFigureDb: 7,
      ambientPsdDbmHz: -170,
    })
    expect(edited.common.environment.propagation.type).toBe("prop.two_ray.v1")
    expect(edited.common.environment.propagation.version).toBe("2.0.0")
    expect(edited.common.environment.propagation.params).toEqual({ exponent: 2.5 })
    expect(edited.common.environment.noise_figure_db).toBe(7)
    expect(edited.common.environment.ambient_psd_dbm_hz).toBe(-170)
  })

  it("keeps propagation parameters it does not touch", () => {
    const doc = exampleDocument("点对点链路")
    const edited = updateEnvironment(doc, { noiseFigureDb: 6 })
    expect(edited.common.environment.propagation.params).toEqual({ exponent: 3.0 })
    expect(edited.common.environment.noise_figure_db).toBe(6)
  })
})

describe("jammer operations", () => {
  it("adds a jammer with its waveform and parameters", () => {
    const doc = exampleDocument("点对点链路")
    const added = addJammer(doc, {
      nodeId: "b",
      interfaceId: "rf0",
      waveformType: "jammer.pulsed.v1",
      waveformVersion: "1.0.0",
      pulsePeriodS: 0.05,
      dutyCycle: 0.2,
      startS: 0,
      stopS: null,
    })
    expect(added.jammerId).toBe("jammer-1")
    expect(added.document.common.jammers?.["jammer-1"]).toEqual({
      jammer_id: "jammer-1",
      node_id: "b",
      interface_id: "rf0",
      waveform: {
        type: "jammer.pulsed.v1",
        version: "1.0.0",
        params: { pulse_period_s: 0.05, duty_cycle: 0.2 },
      },
      start_s: 0,
      stop_s: null,
    })
  })

  it("edits and removes a jammer", () => {
    const doc = exampleDocument("点对点链路")
    const added = addJammer(doc, {
      nodeId: "b",
      interfaceId: "rf0",
      waveformType: "jammer.pulsed.v1",
      waveformVersion: "1.0.0",
      pulsePeriodS: 0.05,
    })
    const updated = updateJammer(added.document, "jammer-1", { dutyCycle: 0.5, stopS: 0.3 })
    expect(updated.common.jammers?.["jammer-1"]?.waveform.params).toEqual({
      pulse_period_s: 0.05,
      duty_cycle: 0.5,
    })
    expect(updated.common.jammers?.["jammer-1"]?.stop_s).toBe(0.3)
    expect(removeJammer(updated, "jammer-1").common.jammers).toEqual({})
  })
})

describe("node profiles", () => {
  const baseProfile: NodeProfileSpec = {
    profile_id: "p1",
    role: "terminal",
    mobility: { type: "mob.static.v1", version: "1.0.0" },
    interfaces: [
      {
        interface_id: "rf0",
        band_center_hz: 2400000000,
        bandwidth_hz: 20000000,
        tx_power_dbm: 20,
        antenna: { type: "ant.isotropic.v1", version: "1.0.0" },
        protocol_stack: { type: "mac.tdma.v1", version: "1.0.0" },
        channel_mode: "physical_model",
      },
    ],
  }

  it("adds a profile and edits one of its interfaces", () => {
    const doc = addProfile(emptyScenario(), baseProfile)
    const edited = updateProfileInterface(doc, "p1", 0, {
      tx_power_dbm: 23,
      channel_mode: "measured_loss_trace",
    })
    expect(edited.common.node_profiles?.p1?.interfaces[0]?.tx_power_dbm).toBe(23)
    expect(edited.common.node_profiles?.p1?.interfaces[0]?.channel_mode).toBe("measured_loss_trace")
    expect(edited.common.node_profiles?.p1?.interfaces[0]?.band_center_hz).toBe(2400000000)
  })

  it("adds and removes interfaces of a profile", () => {
    const doc = addProfile(emptyScenario(), baseProfile)
    const two = addProfileInterface(doc, "p1")
    expect(two.common.node_profiles?.p1?.interfaces).toHaveLength(2)
    expect(two.common.node_profiles?.p1?.interfaces[1]?.interface_id).toBe("rf1")
    expect(removeProfileInterface(two, "p1", 0).common.node_profiles?.p1?.interfaces).toHaveLength(1)
    expect(removeProfileInterface(two, "p1", 1).common.node_profiles?.p1?.interfaces).toHaveLength(1)
  })

  it("edits a profile's mobility model and version", () => {
    const doc = addProfile(emptyScenario(), baseProfile)
    const edited = updateProfileMobility(doc, "p1", { type: "mob.waypoint.v1", version: "2.0.0" })
    expect(edited.common.node_profiles?.p1?.mobility.type).toBe("mob.waypoint.v1")
    expect(edited.common.node_profiles?.p1?.mobility.version).toBe("2.0.0")
  })

  it("copies a profile deep, under a fresh id", () => {
    const copy = copyProfile(baseProfile, ["p1", "p1-copy"])
    expect(copy.profile_id).toBe("p1-copy-2")
    expect(copy).toEqual({ ...baseProfile, profile_id: "p1-copy-2" })
    // The copy is independent: a fresh, deep object, not the original's parts.
    expect(copy.interfaces).not.toBe(baseProfile.interfaces)
    expect(copy.interfaces[0]).not.toBe(baseProfile.interfaces[0])
  })

  it("removes a profile", () => {
    const doc = addProfile(emptyScenario(), baseProfile)
    expect(removeProfile(doc, "p1").common.node_profiles).toEqual({})
  })
})

describe("Scenario Preset bundles", () => {
  it("parses the shipped red-blue bundle with its read-only profiles", () => {
    const bundle = SHIPPED_BUNDLES.find((candidate) => candidate.label.includes("red-blue-jamming"))
    expect(bundle).toBeDefined()
    const parsed = parseBundleDocument(bundle!.text, bundle!.label)
    expect(parsed.ok).toBe(true)
    if (parsed.ok) {
      expect(parsed.bundle.presetId).toBe("wsim.red-blue-jamming")
      expect(Object.keys(parsed.bundle.profiles)).toEqual(["blue-terminal", "red-jammer"])
    }
  })

  it("refuses text that is not a preset bundle", () => {
    expect(parseBundleDocument("hello: world", "x").ok).toBe(false)
    expect(parseBundleDocument("preset_id: ''\nversion: '1'\nnode_profiles: {}", "x").ok).toBe(false)
    expect(parseBundleDocument("preset_id: p\nversion: '1'", "x").ok).toBe(false)
  })

  it("copies a preset's profile into the scenario as an editable profile", () => {
    const bundle = SHIPPED_BUNDLES.find((candidate) => candidate.label.includes("tdma-backbone"))
    const parsed = parseBundleDocument(bundle!.text, bundle!.label)
    if (!parsed.ok) {
      throw new Error(parsed.error)
    }
    const profile = parsed.bundle.profiles["terminal"]!
    const copied = copyPresetProfileIntoDocument(emptyScenario(), profile)
    expect(copied.profileId).not.toBe("terminal")
    expect(copied.document.common.node_profiles?.[copied.profileId]?.interfaces).toEqual(profile.interfaces)
    // The copy is editable: it is not the bundle's frozen object any more.
    const edited = updateProfileInterface(copied.document, copied.profileId, 0, { tx_power_dbm: 30 })
    expect(edited.common.node_profiles?.[copied.profileId]?.interfaces[0]?.tx_power_dbm).toBe(30)
  })
})

describe("the shipped examples", () => {
  it("offers the repository's five example scenarios", () => {
    expect(EXAMPLE_SCENARIOS.map((example) => example.label)).toEqual([
      "点对点链路",
      "单中继骨干网",
      "红蓝对抗",
      "步行园区：行人被楼遮挡",
      "步行园区：行人优先",
    ])
    const backbone = exampleDocument("单中继骨干网")
    expect(backbone.common.scenario_id).toBe("tdma-backbone")
    expect(backbone.common.preset_refs).toEqual([{ preset_id: "wsim.tdma-backbone", version: "1.0.0" }])
    const jamming = exampleDocument("红蓝对抗")
    expect(jamming.common.scenario_id).toBe("red-blue-jamming")
    expect(jamming.common.preset_refs).toEqual([{ preset_id: "wsim.red-blue-jamming", version: "1.0.0" }])
  })

  it("ships the four official preset bundles", () => {
    const parsed = SHIPPED_BUNDLES.map((bundle) => parseBundleDocument(bundle.text, bundle.label))
    expect(parsed.every((result) => result.ok)).toBe(true)
    const ids = SHIPPED_BUNDLES.map((bundle) => bundle.label)
    expect(ids.some((label) => label.includes("tdma-backbone"))).toBe(true)
    expect(ids.some((label) => label.includes("red-blue-jamming"))).toBe(true)
    expect(ids.some((label) => label.includes("measured-link-replay"))).toBe(true)
    expect(ids.some((label) => label.includes("campus-walk"))).toBe(true)
  })

  it("carries the walking campus's two turns on the same bundle, each with the ray caster bound and every interface traced", () => {
    for (const label of ["步行园区：行人被楼遮挡", "步行园区：行人优先"]) {
      const document = exampleDocument(label)
      expect(document.common.preset_refs).toEqual([{ preset_id: "wsim.campus-walk", version: "1.0.0" }])
      expect(document.common.environment?.propagation?.type).toBe("prop.passthrough.v1")
      // The binding of the ray caster is not a field the editor draws: it passes through untouched.
      const bindings = document.rest.plugin_bindings as Record<string, { plugin_id: string; params: { links: unknown[]; obstacles: unknown[] } }>
      expect(Object.keys(bindings)).toEqual(["geometry"])
      expect(bindings.geometry?.plugin_id).toBe("plugins_examples.geometry_propagation")
      expect(bindings.geometry?.params.links).toHaveLength(4)
      expect(bindings.geometry?.params.obstacles).toHaveLength(44)
      for (const profile of Object.values(document.common.node_profiles ?? {})) {
        for (const iface of profile?.interfaces ?? []) {
          expect(iface.channel_mode).toBe("measured_loss_trace")
        }
      }
    }
    const again = toPlainObject(exampleDocument("步行园区：行人被楼遮挡"))
    expect(again.plugin_bindings).toEqual(exampleDocument("步行园区：行人被楼遮挡").rest.plugin_bindings)
  })
})

describe("the basic fields", () => {
  it("changes the scenario's name and duration", () => {
    const doc = updateBasics(exampleDocument("点对点链路"), { scenarioId: "renamed", durationS: 2.5 })
    expect(doc.common.scenario_id).toBe("renamed")
    expect(doc.common.duration_s).toBe(2.5)
  })

  it("keeps the previous values when the new ones are invalid", () => {
    const doc = exampleDocument("点对点链路")
    expect(updateBasics(doc, { scenarioId: "   " }).common.scenario_id).toBe("plain-link")
    expect(updateBasics(doc, { durationS: 0 }).common.duration_s).toBe(0.5)
  })
})

describe("preset references and the profiles they bring", () => {
  function knownBackboneBundle() {
    const bundle = SHIPPED_BUNDLES.find((candidate) => candidate.label.includes("tdma-backbone"))!
    const parsed = parseBundleDocument(bundle.text, bundle.label)
    if (!parsed.ok) {
      throw new Error(parsed.error)
    }
    return parsed.bundle
  }

  it("adds and removes a preset reference, without duplicates", () => {
    let doc = emptyScenario()
    doc = addPresetRef(doc, { preset_id: "wsim.tdma-backbone", version: "1.0.0" })
    expect(doc.common.preset_refs).toEqual([{ preset_id: "wsim.tdma-backbone", version: "1.0.0" }])
    doc = addPresetRef(doc, { preset_id: "wsim.tdma-backbone", version: "1.0.0" })
    expect(doc.common.preset_refs).toHaveLength(1)
    doc = removePresetRef(doc, { preset_id: "wsim.tdma-backbone", version: "1.0.0" })
    expect(doc.common.preset_refs).toEqual([])
  })

  it("offers the referenced bundle's profiles marked as preset profiles, and the scenario's own first", () => {
    let doc = emptyScenario()
    doc = addProfile(doc, {
      profile_id: "own",
      role: "terminal",
      mobility: { type: "mob.static.v1", version: "1.0.0" },
      interfaces: [
        {
          interface_id: "rf0",
          band_center_hz: 2400000000,
          bandwidth_hz: 20000000,
          tx_power_dbm: 20,
          antenna: { type: "ant.isotropic.v1", version: "1.0.0" },
          protocol_stack: { type: "mac.tdma.v1", version: "1.0.0" },
        },
      ],
    })
    doc = addPresetRef(doc, { preset_id: "wsim.tdma-backbone", version: "1.0.0" })
    const choices = profileChoices(doc, [knownBackboneBundle()])
    expect(choices[0]).toMatchObject({ profileId: "own", fromPreset: false })
    const presetChoices = choices.filter((choice) => choice.fromPreset)
    expect(presetChoices.map((choice) => choice.profileId)).toEqual(["terminal", "relay", "gateway"])
    expect(presetChoices[0]?.label).toBe("terminal（预设包）")
    expect(presetChoices[0]?.key).toContain("wsim.tdma-backbone")
  })

  it("finds a node's profile and its interfaces across the referenced bundles", () => {
    // The backbone example carries no node_profiles of its own: a bundle's
    // profile is found through the scenario's preset references.
    let doc = exampleDocument("单中继骨干网")
    expect(profileOf(doc, [], "terminal")).toBeUndefined()
    expect(profileOf(doc, [knownBackboneBundle()], "relay")?.role).toBe("relay")
    // A node switched to the bundle's relay profile offers both of its interfaces.
    doc = setNodeProfile(doc, "g0", "relay")
    expect(interfaceIdsOf(doc, [knownBackboneBundle()], "g0")).toEqual(["rf0", "rf1"])
    expect(interfaceIdsOf(doc, [], "missing")).toEqual([])
  })
})
