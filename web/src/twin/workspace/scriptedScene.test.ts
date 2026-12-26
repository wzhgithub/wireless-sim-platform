import { describe, expect, it } from "vitest"
import type { TwinSceneBundleJson } from "../api/types"
import { venueFixture } from "../api/twinFixtures"
import { workbenchBundleFixture } from "../workbench/workbenchFixtures"
import { scriptedSceneOf } from "./scriptedScene"

/** The scene a place opens on, as its script sets it out: what each node is, before any run is made of it. */

describe("the cast of a scene's script", () => {
  it("gives each node the role its profile gives it: a relay is a relay, drawn as the station it stands in for and not counted as a base station", () => {
    const bundle = workbenchBundleFixture()
    const profiles = bundle.scenario["node_profiles"] as Record<string, Record<string, unknown>>
    const nodes = bundle.scenario["nodes"] as Record<string, Record<string, unknown>>
    // One more node in the scene, a relay with two radio interfaces, as the corridor's relays are written.
    const withRelay: TwinSceneBundleJson = {
      ...bundle,
      scenario: {
        ...bundle.scenario,
        node_profiles: { ...profiles, "relay-profile": { ...profiles[Object.keys(profiles)[0] ?? ""], role: "relay" } },
        nodes: { ...nodes, "relay-1": { ...nodes[Object.keys(nodes)[0] ?? ""], node_id: "relay-1", profile_id: "relay-profile" } },
      },
    }

    const cast = scriptedSceneOf(withRelay, venueFixture()).cast

    expect(cast.find((node) => node.node_id === "relay-1")?.role).toBe("relay")
    expect(cast.filter((node) => node.role === "gateway").map((node) => node.node_id)).not.toContain("relay-1")
    // Every node of the scene is in the cast, once, at the place the scene gives it.
    expect(cast.map((node) => node.node_id).sort()).toEqual(Object.keys(withRelay.scenario.nodes as Record<string, unknown>).sort())
  })
})
