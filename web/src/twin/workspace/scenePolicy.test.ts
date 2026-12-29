import { describe, expect, it } from "vitest"
import type { TwinSceneBundleJson } from "../api/types"
import { LIVE_STATION, OTHER_STATION, VIRTUAL_STATION, workbenchBundleFixture } from "../workbench/workbenchFixtures"
import { schedulerWord } from "./scenePolicy"
import { scenePolicyOf } from "./scenePolicy"
import { sceneUnderScheduler } from "./scenePolicy"
import type { ScenePolicy } from "./scenePolicy"
import { UL_GRANT_MAC, WALK_FIXED, WALK_PEDESTRIAN, WALK_STATION, walkBundleFixture } from "./workspaceFixtures"

/** The scenario document of a scene, as the console reads and changes it. */
type Scenario = Record<string, Record<string, Record<string, unknown>>>

const scenarioOf = (bundle: TwinSceneBundleJson): Scenario => bundle.scenario as unknown as Scenario

/** The scheduler a node's first Radio Interface runs, read from the node's profile; undefined where it mounts no order. */
function schedulerOf(bundle: TwinSceneBundleJson, nodeId: string): unknown {
  const scenario = scenarioOf(bundle)
  const profileId = scenario["nodes"]?.[nodeId]?.["profile_id"]
  const profile = typeof profileId === "string" ? scenario["node_profiles"]?.[profileId] : undefined
  const interfaces = profile?.["interfaces"]
  const first: unknown = Array.isArray(interfaces) ? interfaces[0] : undefined
  return (first as { readonly protocol_stack?: { readonly params?: { readonly scheduler?: unknown } } } | undefined)?.protocol_stack?.params?.scheduler
}

/** The laboratory's scene with its stations scheduled in Physical Resource Blocks, as the workbench enables that: all three share one profile. */
function scheduledLaboratory(scheduler: string): TwinSceneBundleJson {
  const bundle = workbenchBundleFixture()
  const scenario = scenarioOf(bundle)
  const branch = scenario["node_profiles"]!["branch"]!
  return {
    ...bundle,
    scenario: {
      ...bundle.scenario,
      node_profiles: {
        ...scenario["node_profiles"],
        branch: {
          ...branch,
          interfaces: [Object.assign({}, (branch["interfaces"] as unknown[])[0], { protocol_stack: { type: "mac.prb_ofdma.v1", version: "1.0.0", params: { scheduler } } })],
        },
      },
    } as unknown as TwinSceneBundleJson["scenario"],
  }
}

describe("the scheduling policy a scene advertises", () => {
  it("is the order the station grants its uplink by, and the two orders that uplink is granted in, where the scene mounts the granted uplink", () => {
    expect(scenePolicyOf(walkBundleFixture({ scheduler: "rr" }))).toEqual({ mac: UL_GRANT_MAC, current: "rr", choices: ["rr", "pf"], lockedNodeIds: [] })
    expect(scenePolicyOf(walkBundleFixture({ scheduler: "pf" }))).toMatchObject({ current: "pf", choices: ["rr", "pf"] })
  })

  it("is one of the three orders a station scheduled in resource blocks runs, where the scene mounts that scheduling", () => {
    const policy = scenePolicyOf(scheduledLaboratory("pf"))
    expect(policy).toEqual({ mac: "mac.prb_ofdma.v1", current: "pf", choices: ["rr", "pf", "priority"], lockedNodeIds: [] })
  })

  it("is none where the scene's stations take fixed turns: there is no order to choose", () => {
    expect(scenePolicyOf(walkBundleFixture({ scheduler: null }))).toBeNull()
    expect(scenePolicyOf(workbenchBundleFixture())).toBeNull()
  })

  it("is none where only a profile that no station mounts schedules by an order", () => {
    const bundle = walkBundleFixture({ scheduler: null })
    const scenario = scenarioOf(bundle)
    const mounted = scenario["node_profiles"]![WALK_STATION]!
    const granted = { type: UL_GRANT_MAC, version: "1.0.0", params: { scheduler: "rr" } }
    const spare = { ...mounted, profile_id: "spare", role: "gateway", interfaces: [Object.assign({}, (mounted["interfaces"] as unknown[])[0], { protocol_stack: granted })] }
    const unmounted = { ...bundle, scenario: { ...bundle.scenario, node_profiles: { ...scenario["node_profiles"], spare } } as unknown as TwinSceneBundleJson["scenario"] }
    expect(scenePolicyOf(unmounted)).toBeNull()
  })

  it("is not read of a terminal that schedules by an order: the policy is the stations'", () => {
    // The pedestrian's interface names an order, but no station does.
    const bundle = walkBundleFixture({ scheduler: null })
    const scenario = scenarioOf(bundle)
    const walker = scenario["node_profiles"]![WALK_PEDESTRIAN]!
    const granted = { type: UL_GRANT_MAC, version: "1.0.0", params: { scheduler: "pf" } }
    const scheduled = { ...walker, interfaces: [Object.assign({}, (walker["interfaces"] as unknown[])[0], { protocol_stack: granted })] }
    const withScheduledWalker = { ...bundle, scenario: { ...bundle.scenario, node_profiles: { ...scenario["node_profiles"], [WALK_PEDESTRIAN]: scheduled } } as unknown as TwinSceneBundleJson["scenario"] }
    expect(scenePolicyOf(withScheduledWalker)).toBeNull()
  })

  it("counts the stations a Live Site owns, which keep their order", () => {
    const bundle = scheduledLaboratory("rr")
    expect(scenePolicyOf(bundle, [LIVE_STATION])).toMatchObject({ current: "rr", lockedNodeIds: [LIVE_STATION] })
    const allLocked = scenePolicyOf(bundle, [LIVE_STATION, OTHER_STATION, VIRTUAL_STATION])
    expect(allLocked?.lockedNodeIds).toEqual([OTHER_STATION, VIRTUAL_STATION, LIVE_STATION])
  })

  it("is named for a person in the console's own words", () => {
    expect(schedulerWord("rr")).toBe("RR 等权轮询")
    expect(schedulerWord("pf")).toBe("PF 比例公平")
    expect(schedulerWord("priority")).toBe("优先级优先")
    // An order the console has no words for is named as the engine names it.
    expect(schedulerWord("maxci")).toBe("maxci")
  })
})

describe("the scene under another scheduler", () => {
  const bundle = walkBundleFixture({ scheduler: "rr" })
  const policy: ScenePolicy = scenePolicyOf(bundle) ?? (() => { throw new Error("the walking campus advertises no policy") })()

  it("differs from the scene only in the order its station schedules by", () => {
    const under = sceneUnderScheduler(bundle, policy, "pf")
    expect(under).not.toBe(bundle)
    expect(schedulerOf(under, WALK_STATION)).toBe("pf")
    // The order is changed where it lives: beside the other parameters of the same MAC.
    const station = scenarioOf(under)["node_profiles"]![WALK_STATION]!["interfaces"] as unknown as { readonly protocol_stack: { readonly type: string; readonly params: Record<string, unknown> } }[]
    expect(station[0]?.protocol_stack).toEqual({ type: UL_GRANT_MAC, version: "1.0.0", params: { scheduler: "pf", total_prbs: 50, slot_duration_s: 0.001 } })
    // Nothing else of the scene is touched: not its terminals, its name, its place, its script or its id.
    expect(scenarioOf(under)["node_profiles"]![WALK_PEDESTRIAN]).toEqual(scenarioOf(bundle)["node_profiles"]![WALK_PEDESTRIAN])
    expect(scenarioOf(under)["node_profiles"]![WALK_FIXED]).toEqual(scenarioOf(bundle)["node_profiles"]![WALK_FIXED])
    expect(scenarioOf(under)["nodes"]).toEqual(scenarioOf(bundle)["nodes"])
    expect(under.scenario.scenario_id).toBe(bundle.scenario.scenario_id)
    expect(under.timeline_actions).toEqual(bundle.timeline_actions)
    expect(under.venue).toEqual(bundle.venue)
    expect(under.bundle_id).toBe(bundle.bundle_id)
    expect(under.name).toBe(bundle.name)
    expect(under.binding_map).toEqual(bundle.binding_map)
    // The scene asked of is not changed.
    expect(schedulerOf(bundle, WALK_STATION)).toBe("rr")
  })

  it("answers the scene itself where the scheduler is the one it already runs, or is not one its MAC runs", () => {
    expect(sceneUnderScheduler(bundle, policy, "rr")).toBe(bundle)
    expect(sceneUnderScheduler(bundle, policy, "priority")).toBe(bundle)
    expect(sceneUnderScheduler(bundle, policy, "")).toBe(bundle)
  })

  it("gives the stations that may change a profile of their own where they share one with a station of the Live Site, and leaves that station as it was", () => {
    const laboratory = scheduledLaboratory("pf")
    const laboratoryPolicy = scenePolicyOf(laboratory, [LIVE_STATION])
    if (laboratoryPolicy === null) {
      throw new Error("the laboratory advertises no policy")
    }
    const under = sceneUnderScheduler(laboratory, laboratoryPolicy, "rr")

    // The two stations that are the twin's to change now mount a profile of their own, by the new order...
    const own = scenarioOf(under)["nodes"]![OTHER_STATION]!["profile_id"]
    expect(own).not.toBe("branch")
    expect(scenarioOf(under)["nodes"]![VIRTUAL_STATION]!["profile_id"]).toBe(own)
    expect(schedulerOf(under, OTHER_STATION)).toBe("rr")
    expect(schedulerOf(under, VIRTUAL_STATION)).toBe("rr")
    // ...and every other part of their profile is the one they shared.
    expect(scenarioOf(under)["node_profiles"]![own as string]).toEqual({ ...scenarioOf(under)["node_profiles"]!["branch"], profile_id: own, interfaces: expect.any(Array) })
    // The Live Site's station keeps the profile and the order it had.
    expect(scenarioOf(under)["nodes"]![LIVE_STATION]!["profile_id"]).toBe("branch")
    expect(schedulerOf(under, LIVE_STATION)).toBe("pf")
    expect(scenarioOf(under)["node_profiles"]!["branch"]).toEqual(scenarioOf(laboratory)["node_profiles"]!["branch"])
    // A terminal that shares no station profile is not moved to another.
    expect(scenarioOf(under)["nodes"]!["dog-01"]!["profile_id"]).toBe("dog")
  })

  it("leaves every station as it was where the Live Site owns them all", () => {
    const laboratory = scheduledLaboratory("pf")
    const allLocked = scenePolicyOf(laboratory, [LIVE_STATION, OTHER_STATION, VIRTUAL_STATION])
    if (allLocked === null) {
      throw new Error("the laboratory advertises no policy")
    }
    expect(sceneUnderScheduler(laboratory, allLocked, "rr")).toBe(laboratory)
  })
})
